import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { MenuIcon } from "./icons";
import {
  createProject,
  deleteProject,
  deleteProjectFile,
  getProject,
  listProjects,
  updateProject,
  uploadProjectFile,
  type ChatProject,
  type ProjectFile,
} from "@/lib/projects";

export interface ProjectsPageProps {
  activeProjectId: string | null;
  onSelectProject: (project: ChatProject | null) => void;
  onStartChatInProject?: (project: ChatProject) => void;
  onBack: () => void;
  onOpenSidebar?: () => void;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function formatShortDate(iso: string): string {
  const dt = new Date(iso.includes("T") ? iso : `${iso.replace(" ", "T")}Z`);
  if (Number.isNaN(dt.getTime())) return "";
  return `${dt.getDate()} ${MONTHS[dt.getMonth()]}`;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function ProjectBoxIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
      <path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.93a2 2 0 0 1-1.66-.9l-.82-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13c0 1.1.9 2 2 2Z" />
    </svg>
  );
}

/** Claude-style full-page Projects workspace: 2-column card grid + clean detail editor. */
export function ProjectsPage({
  activeProjectId,
  onSelectProject,
  onStartChatInProject,
  onBack,
  onOpenSidebar,
}: ProjectsPageProps) {
  const [projects, setProjects] = useState<ChatProject[]>([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [view, setView] = useState<"list" | "detail" | "create">("list");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [files, setFiles] = useState<ProjectFile[]>([]);
  const [name, setName] = useState("");
  const [instructions, setInstructions] = useState("");
  const [busy, setBusy] = useState(false);
  const [savedMsg, setSavedMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const openReqRef = useRef(0);

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const list = await listProjects();
      setProjects(list);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load projects.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  const openProject = async (proj: ChatProject) => {
    const reqId = ++openReqRef.current;
    setSelectedId(proj.id);
    setName(proj.name);
    setInstructions(proj.instructions);
    setFiles(proj.files ?? []);
    setError(null);
    setSavedMsg(null);
    setConfirmDelete(false);
    setView("detail");
    try {
      const full = await getProject(proj.id);
      if (openReqRef.current !== reqId) return;
      setName(full.name);
      setInstructions(full.instructions);
      setFiles(full.files ?? []);
      setProjects((prev) => prev.map((p) => (p.id === full.id ? full : p)));
    } catch (e) {
      if (openReqRef.current !== reqId) return;
      setError(e instanceof Error ? e.message : "Could not load project details.");
    }
  };

  const openCreate = () => {
    openReqRef.current += 1;
    setSelectedId(null);
    setName("");
    setInstructions("");
    setFiles([]);
    setError(null);
    setSavedMsg(null);
    setConfirmDelete(false);
    setView("create");
  };

  const backToList = () => {
    if (busy) return;
    openReqRef.current += 1;
    setError(null);
    setSavedMsg(null);
    setConfirmDelete(false);
    setView("list");
  };

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return projects;
    return projects.filter(
      (p) => p.name.toLowerCase().includes(q) || p.instructions.toLowerCase().includes(q),
    );
  }, [projects, search]);

  const currentProject = projects.find((p) => p.id === selectedId) ?? null;

  const handleSave = async () => {
    const trimmed = name.trim();
    if (!trimmed) {
      setError("Project name is required.");
      return;
    }
    setBusy(true);
    setError(null);
    setSavedMsg(null);
    try {
      if (view === "create") {
        const created = await createProject(trimmed, instructions);
        setProjects((prev) => [created, ...prev]);
        setSelectedId(created.id);
        setFiles(created.files ?? []);
        setView("detail");
        setSavedMsg("Project created");
      } else if (selectedId) {
        const updated = await updateProject(selectedId, { name: trimmed, instructions });
        setProjects((prev) => prev.map((p) => (p.id === updated.id ? updated : p)));
        if (activeProjectId === updated.id) onSelectProject(updated);
        setSavedMsg("Saved");
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save project.");
    } finally {
      setBusy(false);
    }
  };

  const handleUpload = async (fileList: FileList | null) => {
    if (!fileList || !selectedId) return;
    const targetId = selectedId;
    setBusy(true);
    setError(null);
    let currentFile = "";
    try {
      for (const file of Array.from(fileList)) {
        currentFile = file.name;
        await uploadProjectFile(targetId, file);
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : "Upload failed.";
      setError(currentFile ? `Failed to upload ${currentFile}: ${msg}` : msg);
    } finally {
      try {
        const full = await getProject(targetId);
        if (selectedId === targetId) setFiles(full.files ?? []);
        setProjects((prev) => prev.map((p) => (p.id === full.id ? full : p)));
        if (activeProjectId === full.id) onSelectProject(full);
      } catch {
        // ignore secondary refresh failure
      }
      setBusy(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const handleDeleteFile = async (filename: string) => {
    if (!selectedId) return;
    const targetId = selectedId;
    setBusy(true);
    setError(null);
    try {
      await deleteProjectFile(targetId, filename);
      setFiles((prev) => prev.filter((f) => f.name !== filename));
      const existing = projects.find((p) => p.id === targetId);
      const updatedProj = existing
        ? { ...existing, files: (existing.files ?? []).filter((f) => f.name !== filename) }
        : null;
      setProjects((prev) =>
        prev.map((p) =>
          p.id === targetId ? { ...p, files: (p.files ?? []).filter((f) => f.name !== filename) } : p,
        ),
      );
      if (activeProjectId === targetId && updatedProj) onSelectProject(updatedProj);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not remove file.");
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteProject = async () => {
    if (!selectedId) return;
    setBusy(true);
    setError(null);
    try {
      await deleteProject(selectedId);
      if (activeProjectId === selectedId) onSelectProject(null);
      setProjects((prev) => prev.filter((p) => p.id !== selectedId));
      setSelectedId(null);
      setView("list");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not delete project.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto bg-bg text-text">
      <div className="mx-auto w-full max-w-[860px] px-6 py-8">
        {view === "list" ? (
          <>
            <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-2.5">
                {onOpenSidebar && (
                  <button
                    type="button"
                    onClick={onOpenSidebar}
                    aria-label="Open sidebar"
                    className="rounded-lg border border-border p-1.5 text-text-muted hover:text-text min-[901px]:hidden"
                  >
                    <MenuIcon className="h-4 w-4" />
                  </button>
                )}
                <h1 className="m-0 text-[22px] font-semibold tracking-tight text-text">Projects</h1>
                <button
                  type="button"
                  onClick={onBack}
                  className="rounded-full border border-border px-2.5 py-0.5 text-[12px] text-text-muted hover:text-text"
                >
                  Back to chat
                </button>
                {activeProjectId && (
                  <button
                    type="button"
                    onClick={() => {
                      onSelectProject(null);
                      onBack();
                    }}
                    className="rounded-full border border-border px-2.5 py-0.5 text-[12px] text-text-muted hover:text-text"
                  >
                    Clear active
                  </button>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="search"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Search projects…"
                  className="min-w-0 flex-1 rounded-lg border border-border bg-surface-sunken px-3 py-1.5 text-[13px] text-text outline-none placeholder:text-text-faint focus:border-text-muted sm:w-[200px] sm:flex-none"
                />
                <button
                  type="button"
                  onClick={openCreate}
                  className="rounded-lg bg-text px-3.5 py-1.5 text-[13px] font-medium text-bg transition-opacity hover:opacity-90"
                >
                  New project
                </button>
              </div>
            </div>

            {error && (
              <div className="mb-4 rounded-lg border border-danger/40 bg-surface-sunken px-3.5 py-2 text-[13px] text-danger">
                {error}
              </div>
            )}

            {loading ? (
              <div className="py-12 text-center text-[13px] text-text-faint">Loading projects…</div>
            ) : filtered.length === 0 ? (
              <div className="rounded-xl border border-dashed border-border bg-surface-sunken/50 px-6 py-12 text-center">
                <div className="text-[14px] font-medium text-text">
                  {search ? "No matching projects" : "No projects yet"}
                </div>
                <p className="m-0 mt-1 text-[13px] text-text-faint">
                  Group chats with shared custom instructions and reference files.
                </p>
                {!search && (
                  <button
                    type="button"
                    onClick={openCreate}
                    className="mt-4 rounded-lg bg-text px-3.5 py-1.5 text-[13px] font-medium text-bg hover:opacity-90"
                  >
                    New project
                  </button>
                )}
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {filtered.map((p) => {
                  const isActive = p.id === activeProjectId;
                  const fileCount = p.files?.length ?? 0;
                  return (
                    <button
                      key={p.id}
                      type="button"
                      onClick={() => void openProject(p)}
                      className={`group flex items-start gap-3.5 rounded-xl border px-4 py-3.5 text-left transition-colors ${
                        isActive
                          ? "border-accent/60 bg-surface-sunken"
                          : "border-border bg-surface-sunken/70 hover:border-text-muted/50 hover:bg-surface-sunken"
                      }`}
                    >
                      <span className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-border bg-bg text-text-muted">
                        <ProjectBoxIcon />
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate text-[14px] font-medium text-text">{p.name}</span>
                          {isActive && (
                            <span className="shrink-0 rounded-full bg-accent/15 px-2 py-0.5 text-[10.5px] font-medium text-accent">
                              Active
                            </span>
                          )}
                        </div>
                        <div className="mt-0.5 flex items-center gap-2 text-[12px] text-text-faint">
                          <span>{formatShortDate(p.updated_at || p.created_at)}</span>
                          {fileCount > 0 && (
                            <>
                              <span>·</span>
                              <span>
                                {fileCount} {fileCount === 1 ? "file" : "files"}
                              </span>
                            </>
                          )}
                        </div>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </>
        ) : (
          <div className="grid gap-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <button
                type="button"
                disabled={busy}
                onClick={backToList}
                className="text-[13px] text-text-muted hover:text-text disabled:opacity-40"
              >
                ← All projects
              </button>
              <div className="flex items-center gap-2">
                {view === "detail" && currentProject && (
                  <>
                    <button
                      type="button"
                      onClick={() => {
                        onSelectProject(currentProject);
                        onBack();
                      }}
                      className="rounded-lg border border-border px-3 py-1.5 text-[12.5px] font-medium text-text hover:bg-surface-sunken"
                    >
                      {activeProjectId === currentProject.id ? "Back to chat" : "Use in current chat"}
                    </button>
                    {onStartChatInProject && (
                      <button
                        type="button"
                        onClick={() => onStartChatInProject(currentProject)}
                        className="rounded-lg bg-text px-3 py-1.5 text-[12.5px] font-medium text-bg hover:opacity-90"
                      >
                        New chat in project
                      </button>
                    )}
                  </>
                )}
              </div>
            </div>

            {error && (
              <div className="rounded-lg border border-danger/40 bg-surface-sunken px-3.5 py-2 text-[13px] text-danger">
                {error}
              </div>
            )}

            <div className="grid gap-4 rounded-xl border border-border bg-surface-sunken/60 p-5">
              <label className="grid gap-1.5">
                <span className="text-[12.5px] font-medium text-text-muted">Project name</span>
                <input
                  value={name}
                  onChange={(e) => {
                    setName(e.target.value);
                    setSavedMsg(null);
                  }}
                  placeholder="e.g., Product Strategy, Research Notes"
                  className="w-full rounded-lg border border-border bg-bg px-3 py-2 text-[14px] text-text outline-none placeholder:text-text-faint focus:border-accent"
                />
              </label>

              <label className="grid gap-1.5">
                <span className="text-[12.5px] font-medium text-text-muted">Custom instructions</span>
                <textarea
                  rows={5}
                  value={instructions}
                  onChange={(e) => {
                    setInstructions(e.target.value);
                    setSavedMsg(null);
                  }}
                  placeholder="Describe tone, formatting rules, background context, or goals for chats in this project…"
                  className="w-full resize-y rounded-lg border border-border bg-bg px-3 py-2 text-[13.5px] leading-relaxed text-text outline-none placeholder:text-text-faint focus:border-accent"
                />
              </label>

              {view === "detail" && selectedId && (
                <div className="grid gap-2">
                  <div className="flex items-center justify-between">
                    <span className="text-[12.5px] font-medium text-text-muted">Project knowledge files</span>
                    <input
                      ref={fileInputRef}
                      type="file"
                      multiple
                      className="hidden"
                      onChange={(e) => void handleUpload(e.target.files)}
                    />
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => fileInputRef.current?.click()}
                      className="rounded-lg border border-border bg-bg px-2.5 py-1 text-[12px] font-medium text-text hover:border-text-muted disabled:opacity-50"
                    >
                      + Add files
                    </button>
                  </div>
                  {files.length === 0 ? (
                    <div className="rounded-lg border border-dashed border-border bg-bg/60 px-3 py-4 text-center text-[12px] text-text-faint">
                      No reference files attached yet (up to 2 MB per file).
                    </div>
                  ) : (
                    <ul className="m-0 list-none divide-y divide-border overflow-hidden rounded-lg border border-border bg-bg p-0">
                      {files.map((f) => (
                        <li key={f.name} className="flex items-center justify-between gap-3 px-3 py-2 text-[12.5px]">
                          <span className="truncate font-mono text-text">{f.name}</span>
                          <div className="flex shrink-0 items-center gap-3">
                            <span className="text-[11.5px] text-text-faint">{formatBytes(f.size)}</span>
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => void handleDeleteFile(f.name)}
                              className="text-text-faint hover:text-danger disabled:opacity-40"
                            >
                              Remove
                            </button>
                          </div>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}

              <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                <div>
                  {view === "detail" &&
                    (confirmDelete ? (
                      <div className="flex items-center gap-2 text-[12.5px]">
                        <span className="text-danger">Delete this project?</span>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void handleDeleteProject()}
                          className="rounded-md bg-danger px-2.5 py-1 text-[12px] font-medium text-white"
                        >
                          Delete
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDelete(false)}
                          className="text-text-muted hover:text-text"
                        >
                          Cancel
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDelete(true)}
                        className="text-[12.5px] text-text-faint hover:text-danger"
                      >
                        Delete project
                      </button>
                    ))}
                </div>
                <div className="flex items-center gap-3">
                  {savedMsg && <span className="text-[12px] text-accent">{savedMsg}</span>}
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleSave()}
                    className="rounded-lg bg-text px-4 py-1.5 text-[13px] font-medium text-bg hover:opacity-90 disabled:opacity-50"
                  >
                    {view === "create" ? "Create project" : "Save changes"}
                  </button>
                </div>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

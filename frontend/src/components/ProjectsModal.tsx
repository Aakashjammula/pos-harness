import { useCallback, useEffect, useRef, useState } from "react";
import {
  createProject,
  deleteProject,
  deleteProjectFile,
  listProjects,
  updateProject,
  uploadProjectFile,
  type ChatProject,
} from "@/lib/projects";
import { AttachIcon, CheckIcon, FolderIcon, TrashIcon } from "./icons";

export interface ProjectsModalProps {
  open: boolean;
  activeProjectId: string | null;
  onSelectProject: (project: ChatProject | null) => void;
  onClose: () => void;
  onProjectsChanged?: (projects: ChatProject[]) => void;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function ProjectsModal({
  open,
  activeProjectId,
  onSelectProject,
  onClose,
  onProjectsChanged,
}: ProjectsModalProps) {
  const [projects, setProjects] = useState<ChatProject[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // `selectedId === "__new__"` means creating a brand new project.
  const [selectedId, setSelectedId] = useState<string | "__new__" | null>(null);
  const [draftName, setDraftName] = useState("");
  const [draftInstructions, setDraftInstructions] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const fileInputRef = useRef<HTMLInputElement>(null);

  const selectedProject =
    selectedId && selectedId !== "__new__"
      ? projects.find((p) => p.id === selectedId) ?? null
      : null;

  const syncSelection = useCallback((items: ChatProject[], preferredId: string | null) => {
    const match = preferredId ? items.find((p) => p.id === preferredId) : null;
    if (match) {
      setSelectedId(match.id);
      setDraftName(match.name);
      setDraftInstructions(match.instructions);
      return;
    }
    if (items.length > 0) {
      setSelectedId(items[0].id);
      setDraftName(items[0].name);
      setDraftInstructions(items[0].instructions);
      return;
    }
    setSelectedId("__new__");
    setDraftName("");
    setDraftInstructions("");
  }, []);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    (async () => {
      setLoading(true);
      setError(null);
      setConfirmDeleteId(null);
      try {
        const items = await listProjects();
        if (cancelled) return;
        setProjects(items);
        onProjectsChanged?.(items);
        syncSelection(items, activeProjectId);
      } catch (e) {
        if (!cancelled) {
          setError(e instanceof Error ? e.message : "Failed to load projects.");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open, activeProjectId, onProjectsChanged, syncSelection]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const selectExisting = (project: ChatProject) => {
    setSelectedId(project.id);
    setDraftName(project.name);
    setDraftInstructions(project.instructions);
    setConfirmDeleteId(null);
    setError(null);
  };

  const startNew = () => {
    setSelectedId("__new__");
    setDraftName("");
    setDraftInstructions("");
    setConfirmDeleteId(null);
    setError(null);
  };

  const handleSave = async () => {
    const trimmed = draftName.trim();
    if (!trimmed) {
      setError("Project name is required.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      if (selectedId === "__new__" || !selectedProject) {
        const created = await createProject(trimmed, draftInstructions);
        const next = [created, ...projects];
        setProjects(next);
        onProjectsChanged?.(next);
        setSelectedId(created.id);
        setDraftName(created.name);
        setDraftInstructions(created.instructions);
      } else {
        const updated = await updateProject(selectedProject.id, {
          name: trimmed,
          instructions: draftInstructions,
        });
        const next = projects.map((p) => (p.id === updated.id ? updated : p));
        setProjects(next);
        onProjectsChanged?.(next);
        setDraftName(updated.name);
        setDraftInstructions(updated.instructions);
        if (activeProjectId === updated.id) {
          onSelectProject(updated);
        }
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save project.");
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (project: ChatProject) => {
    setBusy(true);
    setError(null);
    try {
      await deleteProject(project.id);
      const next = projects.filter((p) => p.id !== project.id);
      setProjects(next);
      onProjectsChanged?.(next);
      setConfirmDeleteId(null);
      if (activeProjectId === project.id) {
        onSelectProject(null);
      }
      syncSelection(next, null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not delete project.");
    } finally {
      setBusy(false);
    }
  };

  const handleUploadFiles = async (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0 || !selectedProject) return;
    setBusy(true);
    setError(null);
    try {
      let latestFiles = selectedProject.files;
      for (const file of Array.from(fileList)) {
        const res = await uploadProjectFile(selectedProject.id, file);
        latestFiles = res.files;
      }
      const next = projects.map((p) =>
        p.id === selectedProject.id ? { ...p, files: latestFiles } : p,
      );
      setProjects(next);
      onProjectsChanged?.(next);
      const updated = next.find((p) => p.id === selectedProject.id);
      if (updated && activeProjectId === updated.id) {
        onSelectProject(updated);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not upload file.");
    } finally {
      setBusy(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const handleRemoveFile = async (filename: string) => {
    if (!selectedProject) return;
    setBusy(true);
    setError(null);
    try {
      const res = await deleteProjectFile(selectedProject.id, filename);
      const next = projects.map((p) =>
        p.id === selectedProject.id ? { ...p, files: res.files } : p,
      );
      setProjects(next);
      onProjectsChanged?.(next);
      const updated = next.find((p) => p.id === selectedProject.id);
      if (updated && activeProjectId === updated.id) {
        onSelectProject(updated);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not remove file.");
    } finally {
      setBusy(false);
    }
  };

  const isCreating = selectedId === "__new__" || !selectedProject;
  const isDirty = isCreating
    ? draftName.trim().length > 0 || draftInstructions.trim().length > 0
    : draftName.trim() !== selectedProject.name || draftInstructions.trim() !== selectedProject.instructions;
  const isActiveSelected = !!selectedProject && activeProjectId === selectedProject.id;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Chat Mode Projects"
        className="flex max-h-[85vh] w-full max-w-[780px] flex-col overflow-hidden rounded-xl border border-border bg-surface shadow-[var(--shadow)]"
      >
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <div>
            <h2 className="m-0 text-[15px] font-semibold text-text">Projects</h2>
            <p className="mt-0.5 mb-0 text-[12px] text-text-muted">
              Organize Chat Mode with custom instructions and reusable reference files.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close projects modal"
            className="rounded-lg border border-border px-2.5 py-1 text-[12px] text-text-muted hover:bg-surface-sunken hover:text-text"
          >
            Close
          </button>
        </div>

        {error && (
          <div className="border-b border-border bg-surface-sunken px-4 py-2 text-[12.5px] text-danger">
            {error}
          </div>
        )}

        <div className="grid min-h-0 flex-1 grid-cols-1 md:grid-cols-[240px_1fr]">
          {/* Left sidebar: project list */}
          <div className="flex min-h-0 flex-col border-b border-border bg-surface-sunken md:border-r md:border-b-0">
            <div className="flex items-center justify-between border-b border-border px-3 py-2">
              <span className="text-[11.5px] font-medium tracking-wide text-text-faint uppercase">
                Your Projects
              </span>
              <button
                type="button"
                onClick={startNew}
                className="rounded-md bg-accent px-2 py-1 text-[11.5px] font-medium text-white hover:opacity-90"
              >
                + New
              </button>
            </div>

            <div className="min-h-0 flex-1 overflow-y-auto p-2">
              <button
                type="button"
                onClick={() => {
                  onSelectProject(null);
                  onClose();
                }}
                className={`mb-1 flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left text-[12.5px] transition-colors ${
                  activeProjectId === null
                    ? "bg-surface font-medium text-text ring-1 ring-border"
                    : "text-text-muted hover:bg-surface hover:text-text"
                }`}
              >
                <span>No project (general chat)</span>
                {activeProjectId === null && <CheckIcon className="h-3.5 w-3.5 text-accent" />}
              </button>

              {loading && projects.length === 0 ? (
                <div className="px-2.5 py-4 text-[12px] text-text-faint">Loading projects…</div>
              ) : projects.length === 0 ? (
                <div className="px-2.5 py-4 text-[12px] text-text-faint">
                  No projects yet. Create one to reuse instructions and reference files.
                </div>
              ) : (
                <ul className="m-0 list-none space-y-1 p-0">
                  {projects.map((project) => {
                    const isSelected = selectedId === project.id;
                    const isActive = activeProjectId === project.id;
                    return (
                      <li key={project.id}>
                        <button
                          type="button"
                          onClick={() => selectExisting(project)}
                          className={`flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-[12.5px] transition-colors ${
                            isSelected
                              ? "bg-surface font-medium text-text ring-1 ring-border"
                              : "text-text-muted hover:bg-surface hover:text-text"
                          }`}
                        >
                          <span className="flex min-w-0 items-center gap-2">
                            <FolderIcon className="h-3.5 w-3.5 shrink-0 text-text-faint" />
                            <span className="truncate">{project.name}</span>
                          </span>
                          <span className="flex shrink-0 items-center gap-1.5">
                            {project.files.length > 0 && (
                              <span className="rounded bg-surface-sunken px-1.5 py-0.5 text-[10.5px] text-text-faint">
                                {project.files.length}
                              </span>
                            )}
                            {isActive && <CheckIcon className="h-3.5 w-3.5 text-accent" />}
                          </span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          </div>

          {/* Right pane: create / edit project */}
          <div className="flex min-h-0 flex-col overflow-y-auto p-4">
            <div className="space-y-4">
              <div>
                <label
                  htmlFor="project-name-input"
                  className="mb-1 block text-[12px] font-medium text-text-muted"
                >
                  Project Name
                </label>
                <input
                  id="project-name-input"
                  type="text"
                  value={draftName}
                  onChange={(e) => setDraftName(e.target.value)}
                  placeholder="e.g., Product Strategy, Research Notes"
                  maxLength={120}
                  className="w-full rounded-lg border border-border bg-surface-sunken px-3 py-2 text-[13px] text-text placeholder:text-text-faint focus:border-accent focus:outline-none"
                />
              </div>

              <div>
                <label
                  htmlFor="project-instructions-input"
                  className="mb-1 block text-[12px] font-medium text-text-muted"
                >
                  Custom Instructions
                </label>
                <textarea
                  id="project-instructions-input"
                  rows={5}
                  value={draftInstructions}
                  onChange={(e) => setDraftInstructions(e.target.value)}
                  placeholder="Describe tone, formatting rules, background context, or goals for chats in this project…"
                  className="w-full resize-y rounded-lg border border-border bg-surface-sunken px-3 py-2 text-[13px] leading-relaxed text-text placeholder:text-text-faint focus:border-accent focus:outline-none"
                />
              </div>

              {/* Knowledge files */}
              {!isCreating && selectedProject && (
                <div>
                  <div className="mb-1.5 flex items-center justify-between">
                    <span className="text-[12px] font-medium text-text-muted">
                      Knowledge Files
                      <span className="ml-1.5 font-normal text-text-faint">(max 2 MB each)</span>
                    </span>
                    <div>
                      <input
                        ref={fileInputRef}
                        type="file"
                        multiple
                        className="hidden"
                        onChange={(e) => handleUploadFiles(e.target.files)}
                      />
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => fileInputRef.current?.click()}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-surface-sunken px-2.5 py-1 text-[12px] font-medium text-text hover:bg-surface disabled:opacity-50"
                      >
                        <AttachIcon className="h-3.5 w-3.5" />
                        <span>Upload files</span>
                      </button>
                    </div>
                  </div>

                  {selectedProject.files.length === 0 ? (
                    <div className="rounded-lg border border-dashed border-border bg-surface-sunken px-3 py-4 text-center text-[12px] text-text-faint">
                      No reference files uploaded yet. Text, Markdown, JSON, and code files are automatically included as context.
                    </div>
                  ) : (
                    <ul className="m-0 list-none divide-y divide-border overflow-hidden rounded-lg border border-border bg-surface-sunken p-0">
                      {selectedProject.files.map((file) => (
                        <li
                          key={file.name}
                          className="flex items-center justify-between gap-2 px-3 py-2 text-[12.5px]"
                        >
                          <div className="min-w-0">
                            <div className="truncate font-medium text-text">{file.name}</div>
                            <div className="text-[11px] text-text-faint">{formatBytes(file.size)}</div>
                          </div>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => handleRemoveFile(file.name)}
                            aria-label={`Remove ${file.name}`}
                            title={`Remove ${file.name}`}
                            className="rounded-md p-1 text-text-faint hover:bg-surface hover:text-danger disabled:opacity-50"
                          >
                            <TrashIcon className="h-3.5 w-3.5" />
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}

              {isCreating && (
                <p className="m-0 text-[12px] text-text-faint">
                  Save this project first to attach reference files.
                </p>
              )}
            </div>

            {/* Footer actions */}
            <div className="mt-6 flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3">
              <div>
                {!isCreating && selectedProject && (
                  confirmDeleteId === selectedProject.id ? (
                    <div className="flex items-center gap-2">
                      <span className="text-[12px] text-danger">Delete this project?</span>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => handleDelete(selectedProject)}
                        className="rounded-lg bg-danger px-2.5 py-1 text-[12px] font-medium text-white hover:opacity-90 disabled:opacity-50"
                      >
                        Confirm delete
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => setConfirmDeleteId(null)}
                        className="rounded-lg border border-border px-2.5 py-1 text-[12px] text-text-muted hover:bg-surface-sunken"
                      >
                        Cancel
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => setConfirmDeleteId(selectedProject.id)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1.5 text-[12px] text-text-muted hover:border-danger hover:text-danger disabled:opacity-50"
                    >
                      <TrashIcon className="h-3.5 w-3.5" />
                      <span>Delete</span>
                    </button>
                  )
                )}
              </div>

              <div className="flex items-center gap-2">
                {!isCreating && selectedProject && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      onSelectProject(isActiveSelected ? null : selectedProject);
                      onClose();
                    }}
                    className={`rounded-lg border px-3 py-1.5 text-[12.5px] font-medium transition-colors ${
                      isActiveSelected
                        ? "border-border bg-surface-sunken text-text hover:bg-surface"
                        : "border-accent text-accent hover:bg-accent hover:text-white"
                    }`}
                  >
                    {isActiveSelected ? "Detach from chat" : "Use in this chat"}
                  </button>
                )}

                <button
                  type="button"
                  disabled={busy || !draftName.trim() || (!isCreating && !isDirty)}
                  onClick={handleSave}
                  className="rounded-lg bg-accent px-3.5 py-1.5 text-[12.5px] font-medium text-white hover:opacity-90 disabled:opacity-45"
                >
                  {isCreating ? "Create project" : "Save changes"}
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

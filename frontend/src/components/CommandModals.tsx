import { useCallback, useEffect, useRef, useState } from "react";
import { useClickOutside } from "@/hooks/useClickOutside";
import { normalizeSandbox } from "@/lib/modes";
import {
  getMemory,
  runDoctor,
  saveMemory,
  type DoctorReport,
  type MemoryPayload,
  type MemoryScope,
} from "@/lib/commands";

interface MemoryEditorModalProps {
  folder?: string | null;
  onClose: () => void;
}

export function MemoryEditorModal({ folder, onClose }: MemoryEditorModalProps) {
  const cardRef = useRef<HTMLDivElement>(null);
  useClickOutside(cardRef, onClose, true);

  const [scope, setScope] = useState<MemoryScope>(folder ? "project" : "global");
  const [data, setData] = useState<MemoryPayload | null>(null);
  const [globalDraft, setGlobalDraft] = useState("");
  const [projectDraft, setProjectDraft] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setStatus(null);
    getMemory(folder)
      .then((res) => {
        if (!active) return;
        setData(res);
        setGlobalDraft(res.global_content);
        setProjectDraft(res.project_content);
        if (!res.project_allowed) {
          setScope("global");
        }
      })
      .catch((err) => {
        if (!active) return;
        setStatus({ kind: "error", text: err instanceof Error ? err.message : "Failed to load memory." });
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [folder]);

  const currentContent = scope === "global" ? globalDraft : projectDraft;
  const setCurrentContent = (val: string) => {
    setStatus(null);
    if (scope === "global") setGlobalDraft(val);
    else setProjectDraft(val);
  };

  const currentPath = scope === "global" ? data?.global_path : data?.project_path;
  const projectAllowed = Boolean(data?.project_allowed);
  const canSave = !loading && !saving && (scope === "global" || projectAllowed);

  const handleSave = async () => {
    if (!canSave) return;
    setSaving(true);
    setStatus(null);
    try {
      const res = await saveMemory(scope, currentContent, folder);
      setData((prev) =>
        prev
          ? {
              ...prev,
              global_content: scope === "global" ? currentContent : prev.global_content,
              project_content: scope === "project" ? currentContent : prev.project_content,
            }
          : prev,
      );
      setStatus({ kind: "ok", text: `Saved ${res.bytes.toLocaleString()} bytes.` });
    } catch (err) {
      setStatus({ kind: "error", text: err instanceof Error ? err.message : "Failed to save memory." });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4">
      <div
        ref={cardRef}
        role="dialog"
        aria-modal="true"
        aria-label="Edit AGENTS.md memory"
        className="flex w-full max-w-[680px] flex-col rounded-xl border border-border bg-bg shadow-[var(--shadow)]"
      >
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <div>
            <h2 className="m-0 text-[15px] font-semibold text-text">Memory (AGENTS.md)</h2>
            <p className="m-0 mt-0.5 text-[12px] text-text-muted">
              Standing instructions loaded into every chat prompt.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-border px-2.5 py-1 text-[12px] text-text-muted hover:bg-surface-sunken hover:text-text"
          >
            Close
          </button>
        </div>

        <div className="flex items-center justify-between gap-2 border-b border-border bg-surface-sunken px-4 py-2">
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => {
                setScope("global");
                setStatus(null);
              }}
              className={`rounded-lg px-3 py-1 text-[12.5px] font-medium transition-colors ${
                scope === "global"
                  ? "bg-accent text-white"
                  : "text-text-muted hover:bg-bg hover:text-text"
              }`}
            >
              Global
            </button>
            <button
              type="button"
              disabled={!projectAllowed}
              onClick={() => {
                if (!projectAllowed) return;
                setScope("project");
                setStatus(null);
              }}
              title={projectAllowed ? "Project AGENTS.md" : "Open a folder to edit project memory"}
              className={`rounded-lg px-3 py-1 text-[12.5px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${
                scope === "project"
                  ? "bg-accent text-white"
                  : "text-text-muted hover:bg-bg hover:text-text"
              }`}
            >
              Project
            </button>
          </div>
          <span className="truncate font-mono text-[11px] text-text-faint" title={currentPath ?? ""}>
            {currentPath ?? (scope === "project" ? "No opened folder" : "")}
          </span>
        </div>

        <div className="p-4">
          {loading ? (
            <div className="flex h-[300px] items-center justify-center rounded-lg border border-border bg-surface-sunken text-[13px] text-text-muted">
              Loading memory…
            </div>
          ) : (
            <textarea
              value={currentContent}
              onChange={(e) => setCurrentContent(e.target.value)}
              spellCheck={false}
              placeholder={
                scope === "global"
                  ? "# Global AGENTS.md\nPreferences and rules that apply to every workspace…"
                  : "# Project AGENTS.md\nArchitecture notes, conventions, and commands for this repository…"
              }
              className="h-[320px] w-full resize-y rounded-lg border border-border bg-surface-sunken p-3 font-mono text-[12.5px] leading-relaxed text-text placeholder:text-text-faint focus:border-accent focus:outline-none"
            />
          )}
        </div>

        <div className="flex items-center justify-between gap-3 border-t border-border px-4 py-3">
          <div className="min-h-[18px] text-[12px]">
            {status && (
              <span className={status.kind === "error" ? "text-red-500" : "text-emerald-500"}>
                {status.text}
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-border px-3 py-1.5 text-[12.5px] font-medium text-text-muted hover:bg-surface-sunken hover:text-text"
            >
              Close
            </button>
            <button
              type="button"
              disabled={!canSave}
              onClick={handleSave}
              className="rounded-lg bg-accent px-3.5 py-1.5 text-[12.5px] font-medium text-white hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {saving ? "Saving…" : "Save"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

type BadgeTone = "green" | "amber" | "red";

function StatusBadge({ tone, label }: { tone: BadgeTone; label: string }) {
  const styles: Record<BadgeTone, string> = {
    green: "border-emerald-500/30 bg-emerald-500/15 text-emerald-500",
    amber: "border-amber-500/30 bg-amber-500/15 text-amber-500",
    red: "border-red-500/30 bg-red-500/15 text-red-500",
  };
  return (
    <span className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium ${styles[tone]}`}>
      {label}
    </span>
  );
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

interface DoctorModalProps {
  folder?: string | null;
  model?: string | null;
  onClose: () => void;
}

export function DoctorModal({ folder, model, onClose }: DoctorModalProps) {
  const cardRef = useRef<HTMLDivElement>(null);
  useClickOutside(cardRef, onClose, true);

  const [report, setReport] = useState<DoctorReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    runDoctor(folder, model)
      .then((res) => setReport(res))
      .catch((err) => setError(err instanceof Error ? err.message : "Failed to run diagnostics."))
      .finally(() => setLoading(false));
  }, [folder, model]);

  useEffect(() => {
    load();
  }, [load]);

  const configuredProviders = report ? report.providers.filter((p) => p.configured) : [];
  const providerTone: BadgeTone = !report
    ? "amber"
    : configuredProviders.length > 0
      ? "green"
      : "red";

  const folderTone: BadgeTone = !report?.folder
    ? "amber"
    : !report.folder.exists
      ? "red"
      : report.folder.trusted
        ? "green"
        : "amber";

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4">
      <div
        ref={cardRef}
        role="dialog"
        aria-modal="true"
        aria-label="Diagnostics (/doctor)"
        className="flex w-full max-w-[600px] flex-col rounded-xl border border-border bg-bg shadow-[var(--shadow)]"
      >
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <div>
            <h2 className="m-0 text-[15px] font-semibold text-text">System Diagnostics</h2>
            <p className="m-0 mt-0.5 text-[12px] text-text-muted">
              Environment check for model, sandbox, folder trust, providers, MCP, skills, and database.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-border px-2.5 py-1 text-[12px] text-text-muted hover:bg-surface-sunken hover:text-text"
          >
            Close
          </button>
        </div>

        <div className="max-h-[70vh] space-y-2.5 overflow-y-auto p-4">
          {loading && !report && (
            <div className="rounded-lg border border-border bg-surface-sunken p-6 text-center text-[13px] text-text-muted">
              Running diagnostics…
            </div>
          )}

          {error && (
            <div className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-[12.5px] text-red-500">
              {error}
            </div>
          )}

          {report && (
            <>
              {/* Model */}
              <div className="rounded-lg border border-border bg-surface-sunken px-3.5 py-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13px] font-medium text-text">Model</span>
                  <StatusBadge
                    tone={report.model ? "green" : "red"}
                    label={report.model ? "Active" : "Not configured"}
                  />
                </div>
                <p className="m-0 mt-1 truncate font-mono text-[12px] text-text-muted">
                  {report.model || "No default model configured"}
                </p>
              </div>

              {/* Sandbox */}
              <div className="rounded-lg border border-border bg-surface-sunken px-3.5 py-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13px] font-medium text-text">Sandbox</span>
                  <StatusBadge
                    tone={report.sandbox.available ? "green" : "amber"}
                    label={report.sandbox.available ? "Available" : "Unavailable"}
                  />
                </div>
                <p className="m-0 mt-1 text-[12px] text-text-muted">
                  {report.sandbox.available
                    ? `New chats: sandbox ${normalizeSandbox(report.sandbox.level) ?? "off"} (network when on: ${report.sandbox.network ?? "none"})`
                    : report.sandbox.reason || "Shell commands run without sandbox isolation."}
                </p>
              </div>

              {/* Folder Trust */}
              <div className="rounded-lg border border-border bg-surface-sunken px-3.5 py-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13px] font-medium text-text">Folder Trust</span>
                  <StatusBadge
                    tone={folderTone}
                    label={
                      !report.folder
                        ? "No folder"
                        : !report.folder.exists
                          ? "Missing"
                          : report.folder.trusted
                            ? "Trusted"
                            : "Untrusted"
                    }
                  />
                </div>
                {report.folder ? (
                  <>
                    <p className="m-0 mt-1 truncate font-mono text-[11.5px] text-text-muted" title={report.folder.path}>
                      {report.folder.path}
                    </p>
                    {report.folder.risks.length > 0 && (
                      <p className="m-0 mt-1 text-[11.5px] text-amber-500">
                        Detected: <span className="font-mono">{report.folder.risks.join(", ")}</span>
                      </p>
                    )}
                  </>
                ) : (
                  <p className="m-0 mt-1 text-[12px] text-text-faint">No project folder selected.</p>
                )}
              </div>

              {/* Providers */}
              <div className="rounded-lg border border-border bg-surface-sunken px-3.5 py-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13px] font-medium text-text">Providers</span>
                  <StatusBadge
                    tone={providerTone}
                    label={`${configuredProviders.length}/${report.providers.length} configured`}
                  />
                </div>
                {report.providers.length > 0 ? (
                  <div className="mt-1.5 flex flex-wrap gap-1.5">
                    {report.providers.map((p) => (
                      <span
                        key={p.id}
                        className="inline-flex items-center gap-1 rounded-md border border-border bg-bg px-2 py-0.5 text-[11.5px] text-text-muted"
                      >
                        <span
                          className={`inline-block h-1.5 w-1.5 rounded-full ${
                            p.configured ? "bg-emerald-500" : "bg-amber-500"
                          }`}
                        />
                        {p.name}
                        {p.local && <span className="text-text-faint">(local)</span>}
                      </span>
                    ))}
                  </div>
                ) : (
                  <p className="m-0 mt-1 text-[12px] text-text-faint">No enabled providers.</p>
                )}
              </div>

              {/* MCP */}
              <div className="rounded-lg border border-border bg-surface-sunken px-3.5 py-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13px] font-medium text-text">MCP Connectors</span>
                  <StatusBadge
                    tone={report.mcp.enabled > 0 ? "green" : "amber"}
                    label={`${report.mcp.enabled} of ${report.mcp.total} enabled`}
                  />
                </div>
              </div>

              {/* Skills */}
              <div className="rounded-lg border border-border bg-surface-sunken px-3.5 py-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13px] font-medium text-text">Skills</span>
                  <StatusBadge
                    tone={report.skills.count > 0 ? "green" : "amber"}
                    label={`${report.skills.count} discovered`}
                  />
                </div>
                {report.skills.dirs.length > 0 && (
                  <p className="m-0 mt-1 truncate font-mono text-[11px] text-text-faint" title={report.skills.dirs.join(", ")}>
                    {report.skills.dirs.join(", ")}
                  </p>
                )}
              </div>

              {/* Database */}
              <div className="rounded-lg border border-border bg-surface-sunken px-3.5 py-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13px] font-medium text-text">Database</span>
                  <StatusBadge
                    tone={report.database.size_bytes > 0 ? "green" : "amber"}
                    label={formatBytes(report.database.size_bytes)}
                  />
                </div>
                <p className="m-0 mt-1 truncate font-mono text-[11px] text-text-faint" title={report.database.path}>
                  {report.database.path}
                </p>
              </div>
            </>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-border px-4 py-3">
          <button
            type="button"
            disabled={loading}
            onClick={load}
            className="rounded-lg border border-border px-3 py-1.5 text-[12.5px] font-medium text-text-muted hover:bg-surface-sunken hover:text-text disabled:opacity-50"
          >
            {loading ? "Refreshing…" : "Refresh"}
          </button>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg bg-accent px-3.5 py-1.5 text-[12.5px] font-medium text-white hover:opacity-90"
          >
            Done
          </button>
        </div>
      </div>
    </div>
  );
}

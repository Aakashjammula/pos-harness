import { useEffect, useMemo, useState } from "react";
import { dateGroup, localTime } from "@/lib/format";
import { searchSessions, type SessionSearchResult, type SessionSummary } from "@/lib/sessions";
import { BrandMark, ChatBubbleIcon, ClockIcon, CodeIcon, DesktopIcon, FolderIcon, GearIcon, PencilIcon, PlusIcon, SearchIcon, SparkIcon, TrashIcon } from "./icons";
import { SystemStatus } from "./SystemStatus";

export type AppMode = "chat" | "code" | "desktop";

const NAV_ROW =
  "flex shrink-0 items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-[13px] font-medium text-text-muted transition-colors hover:bg-surface-sunken hover:text-text";
// Takes no room until the row is hovered or focused on mouse devices, so a title gets the whole width.
// On touch devices (hover: none), keep actions visible and tappable since hover doesn't exist.
const ROW_ACTION =
  "w-0 shrink-0 overflow-hidden rounded py-1 text-text-faint opacity-0 group-hover:w-auto group-hover:px-1 group-hover:opacity-100 group-focus-within:w-auto group-focus-within:px-1 group-focus-within:opacity-100 [@media(hover:none)]:w-auto [@media(hover:none)]:px-1 [@media(hover:none)]:opacity-100";

/** A chat's name being typed, with a button that has a model write one. */
function RenameField({ value, onChange, onDone, onCancel, onNameAgain }: {
  value: string;
  onChange: (value: string) => void;
  onDone: () => void;
  onCancel: () => void;
  onNameAgain: () => void;
}) {
  return (
    <>
      <input
        autoFocus
        value={value}
        maxLength={100}
        aria-label="Chat title"
        onChange={(e) => onChange(e.target.value)}
        onBlur={onDone}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.nativeEvent.isComposing) onDone();
          else if (e.key === "Escape") onCancel();
        }}
        className="min-w-0 flex-1 rounded border border-border bg-bg px-1.5 py-1 text-[13px] text-text outline-none focus:border-accent"
      />
      <button
        type="button"
        // Before the field loses the focus, which would save what is typed.
        onMouseDown={(e) => e.preventDefault()}
        onClick={onNameAgain}
        aria-label="Write a name from the chat"
        title="Write a name from the chat"
        className="shrink-0 rounded p-1 text-text-faint hover:text-text"
      >
        <SparkIcon className="h-3.5 w-3.5" />
      </button>
    </>
  );
}

interface SidebarProps {
  appMode: AppMode;
  onAppModeChange: (mode: AppMode) => void;
  sessions: SessionSummary[] | null; // null = still loading / failed
  activeFolder: string | null;
  activeSessionId: string | null;
  onSelectSession: (session: SessionSummary) => void;
  onNewChat: () => void;
  onNewChatInFolder: (folder: string) => void;
  onDeleteSession: (session: SessionSummary) => void;
  /** Saves a new title; rejects if the server refuses it. */
  onRenameSession: (session: SessionSummary, title: string) => Promise<void>;
  /** Has a model name the chat from what was said in it. */
  onNameSession: (session: SessionSummary) => Promise<void>;
  onOpenFolder: () => void;
  onOpenSettings: () => void;
  onOpenSystemSettings?: () => void;
  onOpenScheduled: () => void;
  /** Highlights the Scheduled entry while its page is open. */
  scheduledOpen?: boolean;
  onOpenProjects?: () => void;
  /** Highlights the Projects entry while its page is open. */
  projectsOpen?: boolean;
  /** Narrow screens: the list is a drawer, shown while this is true. */
  open?: boolean;
  onClose?: () => void;
}

/** Everything after the last path separator -- what to call a folder in a
 * list that's only so wide. */
function basename(path: string): string {
  return path.replace(/[/\\]+$/, "").split(/[/\\]/).pop() || path;
}

/**
 * Every folder you've chatted in, collapsed by default -- expand one to
 * see its chats. The folder you're currently in starts expanded. Chats
 * with no folder are grouped under "Other".
 */
export function Sidebar({
  appMode,
  onAppModeChange,
  sessions,
  activeFolder,
  activeSessionId,
  onSelectSession,
  onNewChat,
  onNewChatInFolder,
  onDeleteSession,
  onRenameSession,
  onNameSession,
  onOpenFolder,
  onOpenSettings,
  onOpenSystemSettings,
  onOpenScheduled,
  scheduledOpen = false,
  onOpenProjects,
  projectsOpen = false,
  open = false,
  onClose,
}: SidebarProps) {
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  // The chat being renamed, and its draft title.
  const [renaming, setRenaming] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  // Search across chats (instant local title filter + 200ms debounced server search).
  const [searchQuery, setSearchQuery] = useState("");
  const [remoteResults, setRemoteResults] = useState<SessionSearchResult[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [naming, setNaming] = useState<string | null>(null); // the chat a model is naming
  const [searchError, setSearchError] = useState<string | null>(null);

  const trimmedQuery = searchQuery.trim();

  const localMatches = useMemo<SessionSearchResult[]>(() => {
    if (!trimmedQuery) return [];
    const needle = trimmedQuery.toLowerCase();
    return (sessions ?? [])
      .filter((s) => (s.title || "Untitled chat").toLowerCase().includes(needle))
      .map((s) => ({
        id: s.id,
        title: s.title,
        folder: s.folder,
        updated_at: s.created_at,
        match_type: "title" as const,
        snippet: (s.title || "Untitled chat").replace(/^⏰\s*/, ""),
      }));
  }, [sessions, trimmedQuery]);

  useEffect(() => {
    if (!trimmedQuery) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- resets search results when query is cleared
      setRemoteResults(null);
      setSearching(false);
      setSearchError(null);
      return;
    }

    const controller = new AbortController();
    setRemoteResults(null);
    setSearching(true);
    setSearchError(null);

    const timer = window.setTimeout(async () => {
      try {
        const results = await searchSessions(trimmedQuery, 20, controller.signal);
        if (!controller.signal.aborted) {
          setRemoteResults(results);
          setSearching(false);
        }
      } catch {
        if (!controller.signal.aborted) {
          setSearchError("Couldn't search full chat history.");
          setSearching(false);
        }
      }
    }, 200);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [trimmedQuery]);

  const searchResults = useMemo<SessionSearchResult[]>(() => {
    if (!trimmedQuery) return [];
    if (remoteResults === null) return localMatches;
    const seen = new Set(remoteResults.map((r) => r.id));
    const merged = [...remoteResults];
    for (const local of localMatches) {
      if (!seen.has(local.id)) merged.push(local);
    }
    return merged;
  }, [trimmedQuery, remoteResults, localMatches]);

  const selectSearchResult = (result: SessionSearchResult) => {
    const existing = (sessions ?? []).find((s) => s.id === result.id);
    const summary: SessionSummary = existing ?? {
      id: result.id,
      folder: result.folder,
      title: result.title,
      created_at: result.updated_at,
      folder_exists: true,
    };
    onSelectSession(summary);
  };

  const nameAgain = async (s: SessionSummary) => {
    setRenaming(null);
    setNaming(s.id);
    await onNameSession(s);
    setNaming((id) => (id === s.id ? null : id));
  };

  const startRename = (s: SessionSummary) => {
    setRenaming(s.id);
    setDraft(s.title || "");
  };
  const finishRename = async (s: SessionSummary) => {
    const title = draft.trim();
    setRenaming(null);
    if (!title || title === s.title) return;
    try {
      await onRenameSession(s, title);
    } catch {
      // keep the old title; the list reloads from the server either way
    }
  };

  // Code mode: folder-grouped chats (only chats that belong to a folder).
  // Chat and Desktop: a Recents list each (chats with no folder), under
  // date headings, as many chats can have the same name.
  const chatSessions = useMemo(
    () => (sessions ?? []).filter((s) => !s.folder && Boolean(s.desktop) === (appMode === "desktop")),
    [sessions, appMode],
  );
  // Looked at again now and then, so "Today" moves to "Yesterday" overnight.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 5 * 60_000);
    return () => clearInterval(timer);
  }, []);
  const chatsByDate = useMemo(() => {
    const byDate = new Map<string, SessionSummary[]>();
    for (const s of chatSessions) {
      const label = dateGroup(s.created_at, now);
      const existing = byDate.get(label);
      if (existing) existing.push(s);
      else byDate.set(label, [s]);
    }
    return [...byDate.entries()];
  }, [chatSessions, now]);
  const groups = useMemo(() => {
    const byFolder = new Map<string, SessionSummary[]>();
    for (const s of sessions ?? []) {
      if (!s.folder) continue;
      const existing = byFolder.get(s.folder);
      if (existing) existing.push(s);
      else byFolder.set(s.folder, [s]);
    }
    return [...byFolder.entries()];
  }, [sessions]);

  // The folder you're working in opens itself, so its chats are one click away.
  useEffect(() => {
    if (!activeFolder) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- expands the active folder when it changes
    setExpanded((prev) => (prev.has(activeFolder) ? prev : new Set(prev).add(activeFolder)));
  }, [activeFolder]);

  const toggle = (folder: string) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(folder)) next.delete(folder);
      else next.add(folder);
      return next;
    });

  // On a narrow screen every action that leaves the list closes it too.
  const close = (fn: () => void) => () => {
    fn();
    onClose?.();
  };

  return (
    <>
    {open && (
      <div
        className="fixed inset-0 z-40 bg-black/40 min-[901px]:hidden"
        onClick={onClose}
        aria-hidden="true"
      />
    )}
    <aside
      className={`flex h-dvh w-[260px] shrink-0 flex-col overflow-hidden bg-sidebar-bg max-[900px]:fixed max-[900px]:inset-y-0 max-[900px]:left-0 max-[900px]:z-50 max-[900px]:w-[min(280px,85vw)] max-[900px]:shadow-2xl max-[900px]:transition-transform max-[900px]:duration-200 ${
        open ? "" : "max-[900px]:-translate-x-full max-[900px]:shadow-none"
      }`}
      aria-label="Chats"
    >
      {/* The top and the bottom stay; only the chats scroll. */}
      <div className="flex shrink-0 flex-col gap-0.5 px-2 pt-2">
      <div className="flex items-center justify-between gap-2 px-2.5 pt-2 pb-3">
        <div className="flex items-center gap-2">
          <BrandMark className="h-5 w-auto shrink-0" />
          <span className="font-mono text-sm font-semibold tracking-tight">pos</span>
        </div>
        <div
          role="tablist"
          aria-label="Workspace mode"
          className="flex items-center rounded-lg border border-border bg-surface-sunken p-0.5"
        >
          <button
            type="button"
            role="tab"
            aria-selected={appMode === "chat"}
            title="Chat (no folder)"
            onClick={() => onAppModeChange("chat")}
            className={`flex items-center justify-center rounded-md px-2 py-1 transition-colors ${
              appMode === "chat" ? "bg-bg text-text shadow-xs" : "text-text-faint hover:text-text"
            }`}
          >
            <ChatBubbleIcon className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={appMode === "code"}
            title="Code (project folder)"
            onClick={() => onAppModeChange("code")}
            className={`flex items-center justify-center rounded-md px-2 py-1 transition-colors ${
              appMode === "code" ? "bg-bg text-text shadow-xs" : "text-text-faint hover:text-text"
            }`}
          >
            <CodeIcon className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={appMode === "desktop"}
            title="Desktop (use the apps on this computer)"
            onClick={() => onAppModeChange("desktop")}
            className={`flex items-center justify-center rounded-md px-2 py-1 transition-colors ${
              appMode === "desktop" ? "bg-bg text-text shadow-xs" : "text-text-faint hover:text-text"
            }`}
          >
            <DesktopIcon className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      <button type="button" onClick={close(onNewChat)} className={`${NAV_ROW} text-text`}>
        <PlusIcon className="h-4 w-4 shrink-0" />
        New chat
      </button>

      <div className={`${NAV_ROW} focus-within:bg-surface-sunken`}>
        <SearchIcon className="h-4 w-4 shrink-0" />
        <input
          type="text"
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") setSearchQuery("");
          }}
          placeholder="Search"
          aria-label="Search chats"
          className="min-w-0 flex-1 bg-transparent text-[13px] text-text placeholder:font-medium placeholder:text-text-muted outline-none"
        />
        {searchQuery && (
          <button
            type="button"
            onClick={() => setSearchQuery("")}
            aria-label="Clear search"
            title="Clear search"
            className="shrink-0 rounded px-1 text-[14px] leading-none text-text-faint hover:text-text"
          >
            ×
          </button>
        )}
      </div>

      {appMode === "code" && (
        <button
          type="button"
          onClick={close(onOpenFolder)}
          className={NAV_ROW}
        >
          <FolderIcon className="h-4 w-4 shrink-0" />
          Open folder
        </button>
      )}

      {appMode !== "code" && onOpenProjects && (
        <button
          type="button"
          onClick={close(onOpenProjects)}
          aria-current={projectsOpen ? "page" : undefined}
          className={`${NAV_ROW} ${projectsOpen ? "bg-surface-sunken text-text" : ""}`}
        >
          <FolderIcon className="h-4 w-4 shrink-0" />
          Projects
        </button>
      )}

      <button
        type="button"
        onClick={close(onOpenScheduled)}
        aria-current={scheduledOpen ? "page" : undefined}
        className={`${NAV_ROW} ${scheduledOpen ? "bg-surface-sunken text-text" : ""}`}
      >
        <ClockIcon className="h-4 w-4 shrink-0" />
        Scheduled
      </button>
      </div>

      <div className="chat-scroll mt-3 flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto px-2 pb-3">
        {trimmedQuery ? (
          <>
            <div className="flex items-center justify-between px-2 pt-1 pb-0.5 text-[11.5px] font-medium text-text-faint">
              <span>Search results</span>
              {searching && <span className="text-[11px] font-normal">Searching…</span>}
            </div>
            {searchError && (
              <div role="alert" className="px-2 py-1 text-[11.5px] text-danger">
                {searchError}
              </div>
            )}
            {searchResults.length === 0 ? (
              !searchError && (
                <div className="px-2 py-1 text-[12.5px] text-text-faint">
                  {searching ? "Searching…" : "No matching chats."}
                </div>
              )
            ) : (
              searchResults.map((r) => {
                const title = (r.title || "Untitled chat").replace(/^⏰\s*/, "");
                return (
                  <button
                    key={r.id}
                    type="button"
                    onClick={close(() => selectSearchResult(r))}
                    aria-current={r.id === activeSessionId ? "true" : undefined}
                    className={`mx-0.5 flex flex-col gap-0.5 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-surface-sunken ${
                      r.id === activeSessionId ? "bg-surface-sunken" : ""
                    }`}
                  >
                    <div className="flex w-full items-center gap-1.5">
                      <span
                        className={`min-w-0 flex-1 truncate text-[13px] ${
                          r.id === activeSessionId ? "font-medium text-text" : "text-text-muted"
                        }`}
                      >
                        {title}
                      </span>
                      {r.folder && (
                        <span className="shrink-0 truncate max-w-[80px] text-[10.5px] text-text-faint">
                          {basename(r.folder)}
                        </span>
                      )}
                    </div>
                    {r.snippet && (
                      <span className="line-clamp-2 text-[11.5px] leading-snug text-text-faint">
                        {r.snippet}
                      </span>
                    )}
                  </button>
                );
              })
            )}
          </>
        ) : sessions === null ? (
          <div className="px-2 py-1 text-[12.5px] text-text-faint">Loading…</div>
        ) : appMode !== "code" ? (
          chatSessions.length === 0 ? (
            <div className="px-2 py-1 text-[12.5px] text-text-faint">No chats yet. Start typing to begin.</div>
          ) : (
            chatsByDate.map(([label, chats], i) => (
              <div key={label} role="group" aria-label={label}>
                <div className={`px-2.5 pb-1 text-[11.5px] font-medium text-text-faint ${i === 0 ? "pt-1" : "pt-3"}`}>{label}</div>
                {chats.map((s) => (
                  <div
                    key={s.id}
                    className={`group flex items-center rounded-lg pr-1 pl-2.5 transition-colors hover:bg-surface-sunken ${
                      s.id === activeSessionId ? "bg-surface-sunken" : ""
                    }`}
                  >
                    {renaming === s.id ? (
                      <RenameField value={draft} onChange={setDraft} onDone={() => finishRename(s)} onCancel={() => setRenaming(null)} onNameAgain={() => nameAgain(s)} />
                    ) : (
                      <button
                        type="button"
                        onClick={close(() => onSelectSession(s))}
                        onDoubleClick={() => startRename(s)}
                        title={`${s.title || "Untitled chat"}\n${localTime(s.created_at)}`}
                        aria-current={s.id === activeSessionId ? "true" : undefined}
                        className={`flex min-w-0 flex-1 items-center gap-1.5 py-1.5 text-left text-[13px] ${
                          s.id === activeSessionId || s.unread ? "text-text" : "text-text-muted"
                        } ${s.unread ? "font-medium" : ""}`}
                      >
                        {s.schedule_id != null && <ClockIcon className="h-3.5 w-3.5 shrink-0 text-text-faint" />}
                        <span className={`truncate ${naming === s.id ? "animate-pulse" : ""}`}>{(s.title || "Untitled chat").replace(/^⏰\s*/, "")}</span>
                        {s.unread && <span className="ml-auto h-2 w-2 shrink-0 rounded-full bg-accent" aria-label="unread" />}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => startRename(s)}
                      aria-label={`Rename ${s.title || "Untitled chat"}`}
                      title="Rename chat"
                      className={`${ROW_ACTION} hover:text-text`}
                    >
                      <PencilIcon className="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={() => onDeleteSession(s)}
                      aria-label={`Delete ${s.title || "Untitled chat"}`}
                      title="Delete chat"
                      className={`${ROW_ACTION} hover:text-danger`}
                    >
                      <TrashIcon className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            ))
          )
        ) : groups.length === 0 ? (
          <div className="px-2 py-1 text-[12.5px] text-text-faint">No chats yet. Open a folder to start one.</div>
        ) : (
          groups.map(([folder, items]) => {
            const key = folder || "__other__";
            const isOpen = expanded.has(folder);
            // Every chat in a group shares its folder, so one answers for all.
            const missing = folder !== "" && items[0]?.folder_exists === false;
            return (
              <div key={key}>
                <div className="flex items-center justify-between gap-1 px-2 py-1">
                  <button
                    type="button"
                    onClick={() => toggle(folder)}
                    aria-expanded={isOpen}
                    title={folder || "Chats with no folder"}
                    className={`flex min-w-0 flex-1 items-center gap-1 text-left text-[12px] transition-colors hover:text-text ${
                      folder === activeFolder ? "font-medium text-text" : "text-text-faint"
                    }`}
                  >
                    <span className="shrink-0 text-[10px] leading-none">{isOpen ? "▾" : "▸"}</span>
                    <span className="truncate">{folder ? basename(folder) : "Other"}</span>
                    <span className="shrink-0 text-text-faint">({items.length})</span>
                    {missing && <span className="shrink-0 text-[11px] italic text-text-faint">folder missing</span>}
                  </button>
                  {folder && !missing && (
                    <button
                      type="button"
                      onClick={close(() => onNewChatInFolder(folder))}
                      aria-label={`New chat in ${basename(folder)}`}
                      title={`New chat in ${basename(folder)}`}
                      className="shrink-0 rounded px-1 text-[15px] leading-none text-text-faint hover:text-text"
                    >
                      +
                    </button>
                  )}
                </div>
                {isOpen &&
                  items.map((s) => (
                    // A row, not a button: the delete control is a button of
                    // its own, and buttons can't be nested.
                    <div
                      key={s.id}
                      className={`group flex items-center rounded-lg pr-1 pl-6 transition-colors hover:bg-surface-sunken ${
                        s.id === activeSessionId ? "bg-surface-sunken" : ""
                      }`}
                    >
                      {renaming === s.id ? (
                        <RenameField value={draft} onChange={setDraft} onDone={() => finishRename(s)} onCancel={() => setRenaming(null)} onNameAgain={() => nameAgain(s)} />
                      ) : (
                        <button
                          type="button"
                          onClick={close(() => onSelectSession(s))}
                          onDoubleClick={() => startRename(s)}
                          aria-current={s.id === activeSessionId ? "true" : undefined}
                          className={`flex min-w-0 flex-1 items-center gap-1.5 py-1.5 text-left text-[13px] ${
                            s.id === activeSessionId || s.unread ? "text-text" : "text-text-muted"
                          } ${s.unread ? "font-medium" : ""}`}
                        >
                          {/* A scheduled run's chat: a clock, and a dot until it is opened. */}
                          {s.schedule_id != null && <ClockIcon className="h-3.5 w-3.5 shrink-0 text-text-faint" />}
                          <span className={`truncate ${naming === s.id ? "animate-pulse" : ""}`}>{(s.title || "Untitled chat").replace(/^⏰\s*/, "")}</span>
                          {s.unread && <span className="ml-auto h-2 w-2 shrink-0 rounded-full bg-accent" aria-label="unread" />}
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => startRename(s)}
                        aria-label={`Rename ${s.title || "Untitled chat"}`}
                        title="Rename chat"
                        className={`${ROW_ACTION} hover:text-text`}
                      >
                        <PencilIcon className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        onClick={() => onDeleteSession(s)}
                        aria-label={`Delete ${s.title || "Untitled chat"}`}
                        title="Delete chat"
                        // Hidden until the row is hovered or the button itself
                        // is focused, so it stays reachable by keyboard.
                        className={`${ROW_ACTION} hover:text-danger`}
                      >
                        <TrashIcon className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ))}
              </div>
            );
          })
        )}
      </div>

      <div className="shrink-0 border-t border-border p-2">
        <SystemStatus onOpenSystemSettings={onOpenSystemSettings ? close(onOpenSystemSettings) : undefined} />
        <button
          type="button"
          onClick={close(onOpenSettings)}
          className={`${NAV_ROW} w-full`}
        >
          <GearIcon className="h-4 w-4 shrink-0" />
          Settings
        </button>
      </div>
    </aside>
    </>
  );
}

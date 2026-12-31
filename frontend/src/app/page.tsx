import { useCallback, useEffect, useRef, useState, useMemo } from "react";
import { costKnown } from "@/lib/format";
import { useChatSession } from "@/hooks/useChatSession";
import { useWorkspaceFolder } from "@/hooks/useWorkspaceFolder";
import {
  deleteSession,
  fetchSession,
  fetchSessions,
  markSessionRead,
  recreateFolder,
  nameSession,
  renameSession,
  restoreSnapshot,
  switchVersion,
  type SessionSummary,
} from "@/lib/sessions";
import { fetchModels, type ModelInfo } from "@/lib/models";
import { labelModels } from "@/lib/modelNames";
import { fetchTools } from "@/lib/tools";
import { Sidebar, type AppMode } from "@/components/Sidebar";
import { ChatPanel } from "@/components/ChatPanel";
import { SettingsPage, type Tab as SettingsTab } from "@/components/SettingsPage";
import { ScheduledPage } from "@/components/ScheduledPage";
import { schedulerStatus } from "@/lib/schedules";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { TracePage } from "@/components/TracePage";
import { FilePanel, type OpenRequest } from "@/components/FilePanel";
import { FolderMissingNotice } from "@/components/FolderMissingNotice";
import { FolderTrustBanner } from "@/components/FolderTrustBanner";
import { checkFolderTrust, setFolderTrust } from "@/lib/files";
import { compactThread, expandCustomCommand } from "@/lib/commands";
import { DoctorModal, MemoryEditorModal } from "@/components/CommandModals";
import { assignSessionProject, getSessionProject, type ChatProject } from "@/lib/projects";
import { ProjectsPage } from "@/components/ProjectsPage";
import { ArtifactPreview, type ArtifactItem } from "@/components/ArtifactPreview";
import { ApprovalCard } from "@/components/ApprovalCard";
import { FeaturesDialog } from "@/components/FeaturesDialog";
import { FolderChooser } from "@/components/FolderChooser";
import { PlanCard } from "@/components/PlanCard";
import { PlanPanel } from "@/components/PlanPanel";
import type { ImageAttachment } from "@/lib/chatStream";
import type { TurnAttachment } from "@/lib/types";
import { DEFAULT_PERMISSION_MODE, normalizePermissionMode, normalizeSandbox, restrictMode, type PermissionMode, type SandboxSetting } from "@/lib/modes";
import { DesktopBar } from "@/components/DesktopBar";
import { useDesktop } from "@/hooks/useDesktop";
import { ErrorBoundary } from "@/components/ErrorBoundary";

/** "minimal" -> "Minimal": the picker's label for a provider's level. */
const levelLabel = (level: string) => level.charAt(0).toUpperCase() + level.slice(1);

const MODE_KEYS: Record<AppMode, string> = {
  chat: "pos.permissionMode.chat",
  code: "pos.permissionMode.code",
  desktop: "pos.permissionMode.desktop",
};
const LEGACY_PERMISSION_KEY = "pos.permissionMode";
const MODEL_KEYS: Record<AppMode, string> = {
  chat: "pos.model.chat",
  code: "pos.model.code",
  desktop: "pos.model.desktop",
};
const LEGACY_MODEL_KEY = "pos.model";
const LEVEL_KEYS: Record<AppMode, string> = {
  chat: "pos.level.chat",
  code: "pos.level.code",
  desktop: "pos.level.desktop",
};

const APP_MODES: AppMode[] = ["chat", "code", "desktop"];

function readStorage(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string | null): void {
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch {
    // storage blocked
  }
}

export default function Home() {
  const session = useChatSession();
  // A folder picked while a chat is open starts a new chat there: a chat
  // stays in the folder it was made in (its snapshots and undo point there).
  const onFolderPickedRef = useRef<(path: string, previous: string | null) => void>(undefined);
  const workspace = useWorkspaceFolder((path, previous) => onFolderPickedRef.current?.(path, previous));
  // Per-mode thinking level (chat, code, desktop), persisted independently in localStorage.
  const [levelsByMode, setLevelsByMode] = useState<Record<AppMode, string>>({ chat: "", code: "", desktop: "" });
  const [appMode, setAppModeState] = useState<AppMode>("code");
  useEffect(() => {
    const next: Record<AppMode, string> = { chat: "", code: "", desktop: "" };
    for (const m of APP_MODES) {
      const saved = readStorage(LEVEL_KEYS[m]);
      if (saved) next[m] = saved;
    }
    // eslint-disable-next-line react-hooks/set-state-in-effect -- read once from storage after mount
    setLevelsByMode(next);
  }, []);
  const level = levelsByMode[appMode];
  const setLevel = useCallback(
    (next: string) => {
      setLevelsByMode((all) => ({ ...all, [appMode]: next }));
      writeStorage(LEVEL_KEYS[appMode], next || null);
    },
    [appMode],
  );
  const [showMemoryModal, setShowMemoryModal] = useState(false);
  const [showDoctorModal, setShowDoctorModal] = useState(false);
  const [showProjectsModal, setShowProjectsModal] = useState(false);
  const [activeProject, setActiveProject] = useState<ChatProject | null>(null);
  const [activeArtifact, setActiveArtifact] = useState<ArtifactItem | null>(null);
  // Visible error banner for failed user-triggered actions (open/rename/delete/trust/project).
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    const onPreview = (ev: Event) => {
      const detail = (ev as CustomEvent<ArtifactItem>).detail;
      if (detail?.code && detail?.language) setActiveArtifact(detail);
    };
    window.addEventListener("pos:preview-artifact", onPreview);
    return () => window.removeEventListener("pos:preview-artifact", onPreview);
  }, []);

  useEffect(() => {
    if (!session.threadId) return;
    let live = true;
    getSessionProject(session.threadId)
      .then((proj) => {
        if (live) setActiveProject(proj);
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [session.threadId]);
  useEffect(() => {
    const saved = localStorage.getItem("pos.appMode");
    // eslint-disable-next-line react-hooks/set-state-in-effect -- read once from storage after mount
    if (saved === "chat" || saved === "code" || saved === "desktop") setAppModeState(saved);
  }, []);
  const setAppMode = useCallback((next: AppMode) => {
    setAppModeState(next);
    localStorage.setItem("pos.appMode", next);
  }, []);
  const isDesktopMode = appMode === "desktop";
  const isChatMode = appMode !== "code"; // Desktop is chat mode too: no folder
  const [folderTrust, setFolderTrustState] = useState<{ folder: string; trusted: boolean; risks: string[] } | null>(null);
  const [trustDismissedFor, setTrustDismissedFor] = useState<string | null>(null);
  const [trustBusy, setTrustBusy] = useState(false);
  const [trustVersion, setTrustVersion] = useState(0);

  useEffect(() => {
    const path = workspace.folderPath;
    if (isChatMode || !path) {
      setFolderTrustState(null);
      return;
    }
    let cancelled = false;
    checkFolderTrust(path)
      .then((info) => {
        if (!cancelled) setFolderTrustState(info);
      })
      .catch(() => {
        if (!cancelled) setFolderTrustState(null);
      });
    return () => {
      cancelled = true;
    };
  }, [isChatMode, workspace.folderPath, trustVersion]);

  const isRestricted = !isChatMode && !!workspace.folderPath && folderTrust?.folder === workspace.folderPath && !folderTrust.trusted;
  const showTrustBanner = isRestricted && trustDismissedFor !== workspace.folderPath;

  const handleTrustFolder = useCallback(async () => {
    const path = workspace.folderPath;
    if (!path) return;
    setTrustBusy(true);
    setActionError(null);
    try {
      await setFolderTrust(path, true);
      setFolderTrustState({ folder: path, trusted: true, risks: [] });
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Couldn't trust this folder.");
    } finally {
      setTrustBusy(false);
    }
  }, [workspace.folderPath]);

  // Starts in Auto, as in the Claude Code app, and is kept across chats and
  // reloads per mode (chat, code, desktop) -- except Bypass permissions, which
  // is never the remembered default: a reload falls back to the last other mode.
  const [permissionModes, setPermissionModes] = useState<Record<AppMode, PermissionMode>>({
    chat: DEFAULT_PERMISSION_MODE,
    code: DEFAULT_PERMISSION_MODE,
    desktop: DEFAULT_PERMISSION_MODE,
  });
  useEffect(() => {
    const legacy = readStorage(LEGACY_PERMISSION_KEY);
    for (const place of APP_MODES) {
      const key = MODE_KEYS[place];
      const raw = readStorage(key) ?? (place === "code" ? legacy : null);
      let saved = normalizePermissionMode(raw);
      if (place === "chat" && saved && saved !== "default" && saved !== "auto") {
        saved = DEFAULT_PERMISSION_MODE;
      }
      if (saved && saved !== "bypassPermissions") {
        // eslint-disable-next-line react-hooks/set-state-in-effect -- read once from storage after mount
        setPermissionModes((all) => ({ ...all, [place]: saved }));
        if (saved !== readStorage(key)) writeStorage(key, saved);
      } else if (readStorage(key)) {
        writeStorage(key, null);
      }
    }
  }, []);
  const permissionMode = permissionModes[appMode];
  const setPermissionMode = (m: PermissionMode) => {
    setPermissionModes((all) => ({ ...all, [appMode]: m }));
    if (m !== "bypassPermissions") writeStorage(MODE_KEYS[appMode], m);
  };
  const [showSettings, setShowSettings] = useState(false);
  const [settingsTab, setSettingsTab] = useState<SettingsTab>("general");
  const openSettings = useCallback((tab: SettingsTab = "general") => {
    setSettingsTab(tab);
    setShowSettings(true);
  }, []);
  const [settingsVersion, setSettingsVersion] = useState(0);
  const [showScheduled, setShowScheduled] = useState(false);
  // The chat list on a narrow screen, where it is a drawer.
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [showFeatures, setShowFeatures] = useState(false);
  // The plan shown in the side panel: one the user opened, else a plan
  // waiting for approval -- unless they closed that one.
  const [openedPlan, setOpenedPlan] = useState<string | null>(null);
  const [closedPlan, setClosedPlan] = useState<string | null>(null);
  const [sessions, setSessions] = useState<SessionSummary[] | null>(null);
  // The chat awaiting a delete confirmation; null when no dialog is open.
  const [pendingDelete, setPendingDelete] = useState<SessionSummary | null>(null);
  // The snapshot awaiting an undo confirmation; null when no dialog is open.
  const [pendingUndo, setPendingUndo] = useState<string | null>(null);
  const [showTrace, setShowTrace] = useState(false);
  // The file panel beside the chat, and the last file asked for from the chat.
  const [showFiles, setShowFiles] = useState(false);
  const [openRequest, setOpenRequest] = useState<OpenRequest | null>(null);
  // The models the backend can call, and which one is selected per app mode
  // (chat, code, desktop). Names come from the backend's .env; everything else
  // is looked up there.
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [modelsByMode, setModelsByMode] = useState<Record<AppMode, string>>({ chat: "", code: "", desktop: "" });
  const model = modelsByMode[appMode];
  const setModel = useCallback(
    (next: string) => {
      setModelsByMode((all) => ({ ...all, [appMode]: next }));
      writeStorage(MODEL_KEYS[appMode], next || null);
    },
    [appMode],
  );
  // The selected model's own thinking levels (Spark: Off/On; gpt-5:
  // Minimal..High; gpt-4.1: none, so no picker). A level picked under
  // another model falls back to this one's default instead of being sent.
  const selected = models.find((m) => m.name === model);
  const modelLabels = useMemo(() => labelModels(models.filter((m) => !m.error)), [models]);
  const levels = (selected?.thinking ?? []).map(levelLabel);
  const fallbackLevel = selected?.thinking_default ?? selected?.thinking?.[0] ?? "";
  const effectiveLevel = levels.includes(level) ? level : fallbackLevel ? levelLabel(fallbackLevel) : "";
  // Set when the backend has no usable provider credentials.
  const [configError, setConfigError] = useState<string | null>(null);
  // Shown when the agent's shell commands can't be sandboxed here.
  const [sandboxWarning, setSandboxWarning] = useState<string | null>(null);
  // Whether shell commands can be sandboxed here, and pos's default for a
  // chat (off, as in Claude Code, unless pos is set otherwise); then the
  // switch picked for this chat: null = pos's default. Each chat keeps its
  // own (saved with the chat).
  const [serverSandbox, setServerSandbox] = useState<{ available: boolean; reason: string; setting: SandboxSetting }>({
    available: true,
    reason: "",
    setting: "off",
  });
  const [chatSandbox, setChatSandbox] = useState<SandboxSetting | null>(null);

  useEffect(() => {
    fetchTools()
      .then(({ sandbox }) => {
        if (!sandbox) return;
        const available = sandbox.available ?? sandbox.ok;
        setServerSandbox({ available, reason: sandbox.reason ?? "", setting: available ? normalizeSandbox(sandbox.level) ?? "off" : "off" });
        if (!available) {
          setSandboxWarning(
            `Shell commands are not sandboxed: ${sandbox.reason}. ` +
              (sandbox.required ? "They are refused." : "Each one asks for your approval.")
          );
        }
      })
      .catch(() => {});
  }, []);
  // The open chat's folder is gone (known from the sidebar's folder_exists,
  // or learned when a send is refused). `noticeDismissed` = "Keep read-only".
  const [openedMissing, setOpenedMissing] = useState(false);
  const [noticeDismissed, setNoticeDismissed] = useState(false);
  const [recreating, setRecreating] = useState(false);
  const [recreateError, setRecreateError] = useState<string | null>(null);
  const readOnly = openedMissing || session.folderMissing;

  // Every folder's chats, not just the open one -- the sidebar groups them
  // by folder, so picking a chat also says which folder it belongs to.
  const refreshSessions = useCallback(async () => {
    try {
      setSessions(await fetchSessions());
    } catch {
      setSessions([]); // a transient failure shows an empty list, not a permanent spinner
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sets state only when the fetch completes
    refreshSessions();
  }, [refreshSessions]);

  const loadHistory = session.loadHistory;
  const desktop = useDesktop({
    active: isDesktopMode,
    model,
    permissionMode,
    threadId: session.threadId,
    replying: session.replying,
    replyVersion: session.replyVersion,
    onChatChanged: (id, running) => {
      fetchSession(id)
        // While it runs, its approval card is the bubble's.
        .then((r) => loadHistory(id, r.turns, running ? null : r.pending_approval ?? null, running ? null : r.pending_plan ?? null, true))
        .catch(() => {});
    },
    onReturn: () => void refreshSessions(),
  });

  const refreshModels = useCallback(() => {
    fetchModels()
      .then((d) => {
        setModels(d.models);
        const usable = (name: string | null) => !!name && d.models.some((m) => m.name === name && !m.error);
        const legacy = readStorage(LEGACY_MODEL_KEY);
        setModelsByMode((cur) => {
          const next = { ...cur };
          for (const place of APP_MODES) {
            if (usable(cur[place])) continue;
            const saved = readStorage(MODEL_KEYS[place]) ?? (usable(legacy) ? legacy : null);
            next[place] = usable(saved) ? (saved as string) : d.default;
          }
          return next;
        });
        setConfigError(d.config_error);
      })
      .catch(() => {
        setConfigError("Can't reach the backend. Is it running?");
      });
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sets state only when the fetch completes
    refreshModels();
  }, [refreshModels]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sets state only when the fetch completes
    if (session.historyVersion > 0) refreshSessions();
  }, [session.historyVersion, refreshSessions]);

  // Scheduled runs finish with nobody watching. Every half minute: has a
  // new one finished? Then its chat appears in the sidebar, and -- if this
  // tab may -- a notification says so. The first look only sets the mark.
  useEffect(() => {
    let seen: number | null | undefined;
    const check = async () => {
      try {
        const latest = (await schedulerStatus()).latest_finished;
        const id = latest?.id ?? null;
        if (seen !== undefined && id !== null && id !== seen && latest) {
          refreshSessions();
          if ("Notification" in window && Notification.permission === "granted") {
            const word = latest.status === "failed" ? "failed" : "finished";
            new Notification(`⏰ ${latest.name} ${word}`, { body: "Open pos to read it.", tag: `pos-run-${id}` });
          }
        }
        seen = id;
      } catch {
        // the backend is down or restarting; try again next time
      }
    };
    check();
    const timer = setInterval(check, 30_000);
    return () => clearInterval(timer);
  }, [refreshSessions]);

  // How full the model's context is. Not `input_tokens` -- that sums every
  // round of a turn, so a turn with 11 tool calls reports ~121k for a thread
  // that is really ~17k. `context_tokens` is the last round's input, which is
  // the thread as it now stands.
  // A stopped reply measured nothing (its last round never finished), so
  // skip back to the last one that did rather than drop the meter to zero.
  const waitingPlan = session.pendingPlan?.feature_id ?? null;
  const planInPanel = openedPlan ?? (waitingPlan && waitingPlan !== closedPlan ? waitingPlan : null);
  // Context fullness, total chat cost, whether every call had a known price, and compaction cost.
  const sessionLines = session.lines;
  const { contextUsed, contextWindow, chatCostUsd, chatCostKnown, chatCompactionUsd } = useMemo(() => {
    let lastUsage: (typeof sessionLines)[number]["usage"];
    let costSum = 0;
    let costKnownAll = true;
    let compactionSum = 0;
    for (const l of sessionLines) {
      if (l.usage?.context_tokens) lastUsage = l.usage;
      if (l.usage) {
        costSum += l.usage.cost_usd ?? 0;
        if (costKnownAll && !costKnown(l.usage)) costKnownAll = false;
        compactionSum += l.usage.breakdown?.compaction?.cost_usd ?? 0;
      }
    }
    return {
      contextUsed: lastUsage?.context_tokens ?? undefined,
      contextWindow: lastUsage?.context_window ?? undefined,
      chatCostUsd: costSum || undefined,
      chatCostKnown: costKnownAll,
      chatCompactionUsd: compactionSum || undefined,
    };
  }, [sessionLines]);

  const handleSlashCommand = useCallback(
    async (command: string, arg?: string) => {
      if (command === "memory") {
        setShowMemoryModal(true);
        return;
      }
      if (command === "doctor") {
        setShowDoctorModal(true);
        return;
      }
      if (command === "settings") {
        setShowSettings(true);
        return;
      }
      if (command === "trace") {
        setShowTrace(true);
        return;
      }
      if (command === "files") {
        if (isChatMode || !workspace.folderPath) {
          session.addNotice("Open a project folder in Code mode to toggle files.");
          return;
        }
        setShowFiles((v) => !v);
        return;
      }
      if (command === "model") {
        const usable = models.filter((m) => !m.error);
        const target = arg?.trim();
        if (target) {
          const match = usable.find((m) => m.name.toLowerCase() === target.toLowerCase());
          if (match) {
            setModel(match.name);
            session.addNotice(`Switched model to ${match.name}.`);
          } else {
            session.addNotice(`Unknown model "${target}". Available: ${usable.map((m) => m.name).join(", ") || "none"}.`);
          }
        } else {
          session.addNotice(`Current model: ${model || "none"}. Available: ${usable.map((m) => m.name).join(", ") || "none"}.`);
        }
        return;
      }
      if (command === "help") {
        const cmds = isChatMode
          ? "/compact, /memory, /doctor, /projects, /new, /clear, /upload, /model, /trace, /settings, /help"
          : "/compact, /init, /memory, /doctor, /new, /clear, /upload, /files, /model, /trace, /settings, /help";
        session.addNotice(`Commands: ${cmds}.`);
        return;
      }
      if (command === "projects") {
        if (!isChatMode) setAppMode("chat");
        setShowScheduled(false);
        setShowProjectsModal(true);
        return;
      }
      if (command === "compact") {
        if (!session.threadId) {
          session.addNotice("Start a conversation before running /compact.");
          return;
        }
        try {
          const res = await compactThread(session.threadId, arg?.trim() || undefined, model || undefined);
          if (res.compacted) {
            session.addNotice(
              `Compacted ${res.messages_compacted ?? 0} earlier messages (saved ~${(res.saved_tokens ?? 0).toLocaleString()} tokens).` +
                (res.summarized === false ? " The model couldn't summarize, so automatic notes were used." : ""),
            );
          } else {
            session.addNotice(res.reason || "Nothing to compact yet.");
          }
        } catch (e) {
          session.addNotice(e instanceof Error ? e.message : "Compaction failed.", "error");
        }
        return;
      }
      if (command === "init") {
        if (isChatMode || !workspace.folderPath) {
          session.addNotice("Open a project folder in Code mode to run /init.");
          return;
        }
        session.sendText(
          "Inspect this repository's structure, build/test commands, and conventions, then write a concise AGENTS.md (under 150 lines) at the project root.",
          {
            folder: workspace.folderPath,
            chatMode: false,
            reasoningEffort: effectiveLevel,
            model,
            permissionMode: restrictMode(permissionMode, isRestricted),
            sandbox: isRestricted ? "on" : chatSandbox,
            restricted: isRestricted,
          },
        );
      }
    },
    [session, models, model, setModel, isChatMode, setAppMode, workspace.folderPath, effectiveLevel, isRestricted, permissionMode, chatSandbox],
  );

  const selectSeqRef = useRef(0);

  // Code mode: every new chat asks for its folder. Chat mode: starts fresh immediately.
  const handleNewChat = useCallback(() => {
    selectSeqRef.current += 1;
    session.newChat();
    setChatSandbox(null);
    setOpenedMissing(false);
    setShowScheduled(false);
    setShowProjectsModal(false);
    setShowTrace(false);
    if (!isChatMode) {
      workspace.setFolder(null);
      workspace.openFolder();
    }
  }, [session, workspace, isChatMode]);

  const handleSendText = useCallback(
    (
      text: string,
      images?: ImageAttachment[],
      modelOverride?: string,
      attachments?: TurnAttachment[],
      threadIdOverride?: string,
      voice?: boolean,
      voiceTiming?: { speech_end_to_send_ms?: number },
    ) => {
      const trimmed = text.trim();
      if (/^\/(clear|new)$/i.test(trimmed) && !images?.length && !attachments?.length) {
        handleNewChat();
        return;
      }
      const slashMatch = /^\/(compact|init|memory|doctor|projects|model|trace|settings|help|files)(?:\s+([\s\S]*))?$/i.exec(trimmed);
      if (slashMatch && !images?.length && !attachments?.length) {
        void handleSlashCommand(slashMatch[1].toLowerCase(), slashMatch[2]);
        return;
      }
      const customMatch = /^\/([a-z0-9][a-z0-9_-]{0,40})(?:\s+([\s\S]*))?$/i.exec(trimmed);
      if (customMatch && !images?.length && !attachments?.length) {
        const cmdName = customMatch[1].toLowerCase();
        const cmdArgs = (customMatch[2] ?? "").trim();
        const activeFolder = isChatMode ? null : workspace.folderPath;
        void expandCustomCommand(cmdName, cmdArgs, activeFolder)
          .then((expanded) => {
            session.sendText(expanded ?? text, {
              folder: activeFolder,
              chatMode: isChatMode,
              desktopMode: isDesktopMode,
              reasoningEffort: modelOverride ? "" : effectiveLevel,
              model: modelOverride ?? model,
              threadIdOverride,
              permissionMode: restrictMode(permissionMode, isRestricted),
              sandbox: isRestricted ? "on" : chatSandbox,
              restricted: isRestricted,
              projectId: isChatMode ? activeProject?.id ?? null : null,
            });
          })
          .catch(() => {
            session.sendText(text, {
              folder: activeFolder,
              chatMode: isChatMode,
              desktopMode: isDesktopMode,
              reasoningEffort: modelOverride ? "" : effectiveLevel,
              model: modelOverride ?? model,
              threadIdOverride,
              permissionMode: restrictMode(permissionMode, isRestricted),
              sandbox: isRestricted ? "on" : chatSandbox,
              restricted: isRestricted,
              projectId: isChatMode ? activeProject?.id ?? null : null,
            });
          });
        return;
      }
      return session.sendText(text, {
        folder: isChatMode ? null : workspace.folderPath,
        chatMode: isChatMode,
        desktopMode: isDesktopMode,
        reasoningEffort: modelOverride ? "" : effectiveLevel,
        model: modelOverride ?? model,
        images,
        attachments,
        threadIdOverride,
        permissionMode: restrictMode(permissionMode, isRestricted),
        sandbox: isRestricted ? "on" : chatSandbox,
        restricted: isRestricted,
        projectId: isChatMode ? activeProject?.id ?? null : null,
        voice,
        voiceTiming,
      });
    },
    [session, handleNewChat, handleSlashCommand, isChatMode, isDesktopMode, isRestricted, activeProject, workspace.folderPath, effectiveLevel, model, permissionMode, chatSandbox]
  );

  // Edit and Retry: the same message settings, as a new version of that message.
  const handleResend = useCallback(
    (turnId: number, text: string) =>
      session.sendText(text, {
        folder: isChatMode ? null : workspace.folderPath,
        chatMode: isChatMode,
        desktopMode: isDesktopMode,
        reasoningEffort: effectiveLevel,
        model,
        permissionMode: restrictMode(permissionMode, isRestricted),
        sandbox: isRestricted ? "on" : chatSandbox,
        restricted: isRestricted,
        projectId: isChatMode ? activeProject?.id ?? null : null,
        editOf: turnId,
      }),
    [session, isChatMode, isDesktopMode, isRestricted, activeProject, workspace.folderPath, effectiveLevel, model, permissionMode, chatSandbox]
  );

  // The ◀ n/N ▶ arrows: the chat (and the folder) as that version left it.
  const handleSwitchVersion = useCallback(
    async (turnId: number) => {
      const id = session.threadId;
      if (!id) return;
      try {
        const r = await switchVersion(id, turnId);
        session.loadHistory(id, r.turns, r.pending_approval ?? null, r.pending_plan ?? null);
        if (r.files_restored) session.addNotice("Files put back as this version left them.");
      } catch (e) {
        session.addNotice(e instanceof Error ? e.message : "Couldn't switch versions.", "error");
      }
    },
    [session]
  );

  // Opening a past chat also switches to the folder it belongs to -- otherwise
  // the next message in it would run against whichever folder happened to be
  // open, and get stored under that one.
  const handleSelectSession = useCallback(
    async (summary: SessionSummary) => {
      const seq = ++selectSeqRef.current;
      setActionError(null);
      try {
        const { turns, pending_approval, pending_plan, sandbox_level, desktop: madeInDesktop } = await fetchSession(summary.id);
        if (selectSeqRef.current !== seq) return;
        setAppMode(summary.folder ? "code" : madeInDesktop ? "desktop" : "chat");
        workspace.setFolder(summary.folder);
        setChatSandbox(normalizeSandbox(sandbox_level));
        session.loadHistory(summary.id, turns, pending_approval ?? null, pending_plan ?? null);
        setShowScheduled(false);
        setShowProjectsModal(false);
        setShowTrace(false);
        if (summary.unread) {
          // Opening a scheduled run's chat is reading it.
          await markSessionRead(summary.id);
          if (selectSeqRef.current === seq) refreshSessions();
        }
        if (selectSeqRef.current !== seq) return;
        setOpenedMissing(Boolean(summary.folder) && !summary.folder_exists);
        setNoticeDismissed(false);
        setRecreateError(null);
      } catch (e) {
        if (selectSeqRef.current === seq) {
          setActionError(e instanceof Error ? e.message : "Couldn't open that chat.");
        }
      }
    },
    [session, workspace, refreshSessions, setAppMode]
  );

  // "Open chat" in a task's history: the run's chat, wherever it is.
  const handleOpenRunChat = useCallback(
    async (threadId: string, folder: string) => {
      const list = await fetchSessions().catch(() => null);
      if (list) setSessions(list);
      const found = list?.find((s) => s.id === threadId);
      await handleSelectSession(found ?? { id: threadId, folder, title: null, created_at: "", folder_exists: true });
    },
    [handleSelectSession]
  );

  const handleNewChatInFolder = useCallback(
    (folder: string) => {
      selectSeqRef.current += 1;
      setAppMode("code");
      workspace.setFolder(folder);
      session.newChat();
      setChatSandbox(null);
      setOpenedMissing(false);
      setShowScheduled(false);
      setShowProjectsModal(false);
      setShowTrace(false);
    },
    [session, workspace, setAppMode]
  );

  // Clicking a file in the chat opens the panel on it.
  const handleOpenFile = useCallback((path: string) => {
    setShowFiles(true);
    setOpenRequest((prev) => ({ path, nonce: (prev?.nonce ?? 0) + 1 }));
  }, []);

  // Deleting is permanent -- the chat, its stored turns and its memory all
  // go -- so it asks first. Deleting the chat you're looking at leaves the
  // transcript pointing at a thread that no longer exists, so start a fresh one.
  const handleConfirmDelete = useCallback(async () => {
    const summary = pendingDelete;
    setPendingDelete(null);
    if (!summary) return;
    setActionError(null);
    try {
      await deleteSession(summary.id);
      if (summary.id === session.threadId) {
        // Back to the start: no chat and no folder, as when pos first opens
        // -- the next chat picks its folder again.
        session.newChat();
        setChatSandbox(null);
        workspace.setFolder(null);
        setOpenedMissing(false);
      }
      await refreshSessions();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Couldn't delete that chat.");
    }
  }, [pendingDelete, session, refreshSessions, workspace]);

  const handleAppModeChange = useCallback(
    (next: AppMode) => {
      if (next === appMode) return;
      selectSeqRef.current += 1;
      setAppMode(next);
      session.newChat();
      setOpenedMissing(false);
      setShowScheduled(false);
      setShowProjectsModal(false);
      setShowTrace(false);
      if (next !== "code") {
        setShowFiles(false);
        setShowFeatures(false);
      }
    },
    [appMode, setAppMode, session]
  );

  // Picking another folder in an open chat: a new chat in that folder, the
  // old one left as it was (it stays under its own folder in the sidebar).
  useEffect(() => {
    onFolderPickedRef.current = (path, previous) => {
      const norm = (p: string | null) => (p ?? "").replace(/[/\\]+$/, "");
      if (session.threadId && norm(path) !== norm(previous)) {
        session.newChat();
        setChatSandbox(null);
        setOpenedMissing(false);
        setShowScheduled(false);
      }
    };
  });

  const handleRecreateFolder = useCallback(async () => {
    const id = session.threadId;
    if (!id) return;
    setRecreating(true);
    setRecreateError(null);
    try {
      await recreateFolder(id);
      setOpenedMissing(false);
      session.clearFolderMissing();
      setNoticeDismissed(false);
      await refreshSessions();
    } catch (e) {
      setRecreateError((e as Error).message);
    } finally {
      setRecreating(false);
    }
  }, [session, refreshSessions]);

  const hideChatPanel = showProjectsModal || showScheduled || showTrace;
  const hasOverlayOpen =
    showSettings ||
    showTrace ||
    showProjectsModal ||
    showScheduled ||
    showFeatures ||
    sidebarOpen ||
    workspace.choosing ||
    Boolean(pendingDelete) ||
    Boolean(pendingUndo) ||
    showMemoryModal ||
    showDoctorModal ||
    Boolean(activeArtifact);

  return (
    <ErrorBoundary fullScreen>
      <div className="relative flex h-dvh items-stretch overflow-hidden">
        {actionError && (
          <div
            role="alert"
            className="fixed top-3 left-1/2 z-50 flex max-w-[min(92vw,540px)] -translate-x-1/2 items-center gap-3 rounded-xl border border-danger/40 bg-danger-tint px-4 py-2.5 text-[13px] text-danger shadow-[var(--shadow)]"
          >
            <span className="min-w-0 flex-1 break-words">{actionError}</span>
            <button
              type="button"
              onClick={() => setActionError(null)}
              aria-label="Dismiss error"
              className="shrink-0 text-danger/80 hover:text-danger"
            >
              ✕
            </button>
          </div>
        )}
        <Sidebar
          appMode={appMode}
          onAppModeChange={handleAppModeChange}
          sessions={sessions}
          activeFolder={workspace.folderPath}
          activeSessionId={session.threadId}
          onSelectSession={handleSelectSession}
          onNewChat={handleNewChat}
          onNewChatInFolder={handleNewChatInFolder}
          onDeleteSession={setPendingDelete}
          onNameSession={async (summary) => {
            setActionError(null);
            try {
              await nameSession(summary.id, model);
            } catch (e) {
              setActionError(e instanceof Error ? e.message : "Couldn't name that chat.");
            }
            await refreshSessions();
          }}
          onRenameSession={async (summary, title) => {
            setActionError(null);
            try {
              await renameSession(summary.id, title);
              await refreshSessions();
            } catch (e) {
              setActionError(e instanceof Error ? e.message : "Couldn't rename that chat.");
            }
          }}
          onOpenFolder={workspace.openFolder}
          onOpenSettings={() => openSettings("general")}
          onOpenSystemSettings={() => openSettings("system")}
          onOpenScheduled={() => {
            setShowProjectsModal(false);
            setShowScheduled(true);
          }}
          scheduledOpen={showScheduled}
          onOpenProjects={() => {
            setShowScheduled(false);
            setShowTrace(false);
            setShowProjectsModal(true);
          }}
          projectsOpen={showProjectsModal}
          open={sidebarOpen}
          onClose={() => setSidebarOpen(false)}
        />
        {showProjectsModal && (
          <ErrorBoundary name="Projects" onReset={() => setShowProjectsModal(false)} resetLabel="Back to chat">
            <ProjectsPage
              activeProjectId={activeProject?.id ?? null}
              onSelectProject={async (proj) => {
                const previous = activeProject;
                setActiveProject(proj);
                if (session.threadId) {
                  setActionError(null);
                  try {
                    await assignSessionProject(session.threadId, proj?.id ?? null);
                  } catch (e) {
                    setActiveProject(previous);
                    setActionError(e instanceof Error ? e.message : "Couldn't assign project to this chat.");
                  }
                }
              }}
              onStartChatInProject={(proj) => {
                setActiveProject(proj);
                setShowProjectsModal(false);
                session.newChat();
              }}
              onBack={() => setShowProjectsModal(false)}
              onOpenSidebar={() => setSidebarOpen(true)}
            />
          </ErrorBoundary>
        )}
        {!showProjectsModal && showScheduled && (
          <ErrorBoundary name="Scheduled" onReset={() => setShowScheduled(false)} resetLabel="Back to chat">
            <ScheduledPage
              folders={[...new Set((sessions ?? []).map((s) => s.folder).filter((f): f is string => !!f))]}
              currentFolder={workspace.folderPath}
              models={models}
              defaultModel={model}
              onOpenChat={handleOpenRunChat}
              onBack={() => setShowScheduled(false)}
              onOpenSidebar={() => setSidebarOpen(true)}
            />
          </ErrorBoundary>
        )}
        {!showProjectsModal && !showScheduled && showTrace && (
          <ErrorBoundary name="Trace" onReset={() => setShowTrace(false)} resetLabel="Back to chat">
            <TracePage lines={session.lines} onBack={() => setShowTrace(false)} root={workspace.folderPath} />
          </ErrorBoundary>
        )}
        <ChatPanel
          hidden={hideChatPanel}
          overlayOpen={hasOverlayOpen}
          permissionMode={permissionMode}
          onPermissionModeChange={setPermissionMode}
          sandbox={chatSandbox ?? serverSandbox.setting}
          sandboxAvailable={serverSandbox.available}
          sandboxReason={serverSandbox.reason}
          onSandboxChange={setChatSandbox}
          desktopMode={isDesktopMode}
          vision={!!selected?.vision}
          lines={session.lines}
          lineCountLabel={session.lineCountLabel}
          onSendText={handleSendText}
          threadId={session.threadId}
          replying={session.replying}
          stopping={session.stopping}
          onStop={session.stop}
          activity={session.activity}
          contextUsed={contextUsed}
          contextWindow={contextWindow}
          chatCostUsd={chatCostUsd}
          chatCostKnown={chatCostKnown}
          chatCompactionUsd={chatCompactionUsd}
          model={model}
          models={modelLabels}
          onModelChange={setModel}
          levels={levels}
          level={effectiveLevel}
          onLevelChange={setLevel}
          folderName={isChatMode ? null : workspace.folderName}
          folderPath={isChatMode ? null : workspace.folderPath}
          chatMode={isChatMode}
          banner={isDesktopMode ? <DesktopBar desktop={desktop} onSettingsChanged={() => setSettingsVersion((v) => v + 1)} /> : null}
          onNewChat={handleNewChat}
          folderReady={workspace.ready}
          onOpenFolder={workspace.openFolder}
          folderPicking={workspace.picking}
          folderError={workspace.error}
          configError={configError}
          onOpenTrace={() => setShowTrace(true)}
          onOpenSettings={() => setShowSettings(true)}
          onOpenFile={handleOpenFile}
          filesOpen={!isChatMode && showFiles}
          onToggleFiles={() => setShowFiles((v) => !v)}
          readOnly={isChatMode ? false : readOnly}
          restoreDraft={session.refusedDraft}
          chatVersion={session.chatVersion}
          draftKey={session.threadId ?? "new"}
          onUndo={setPendingUndo}
          onResend={handleResend}
          onSwitchVersion={handleSwitchVersion}
          sandboxWarning={sandboxWarning}
          onDraftTaken={session.takeRefusedDraft}
          onOpenFeatures={() => setShowFeatures(true)}
          onOpenSidebar={() => setSidebarOpen(true)}
          onSlashCommand={handleSlashCommand}
          activeProjectName={isChatMode ? activeProject?.name ?? null : null}
          onOpenProjects={isChatMode ? () => setShowProjectsModal(true) : undefined}
          settingsVersion={settingsVersion}
          pendingApproval={session.pendingApproval}
          onAnswerApproval={(decision) =>
            session.sendText("", {
              folder: isChatMode ? null : workspace.folderPath,
              chatMode: isChatMode,
              desktopMode: isDesktopMode,
              reasoningEffort: effectiveLevel,
              permissionMode: restrictMode(permissionMode, isRestricted),
              sandbox: isRestricted ? "on" : chatSandbox,
              restricted: isRestricted,
              model,
              resume: { decision, always: false },
              voice: true,
            })
          }
          notice={
            session.pendingPlan && !session.replying && !readOnly ? (
              <PlanCard
                plan={session.pendingPlan}
                panelOpen={planInPanel === session.pendingPlan.feature_id}
                onOpen={() => {
                  setOpenedPlan(session.pendingPlan?.feature_id ?? null);
                  setClosedPlan(null);
                }}
                onAnswer={(answer) => {
                  // Approving switches the mode the build runs in.
                  const picked: PermissionMode = answer.plan === "approve_auto" ? "auto" : answer.plan === "approve_manual" ? "default" : permissionMode;
                  // An untrusted folder stays Manual + sandbox on, plan approved or not.
                  const mode = restrictMode(picked, isRestricted);
                  if (mode !== permissionMode) setPermissionMode(mode);
                  session.sendText("", {
                    folder: isChatMode ? null : workspace.folderPath,
                    chatMode: isChatMode,
                    desktopMode: isDesktopMode,
                    reasoningEffort: effectiveLevel,
                    permissionMode: mode,
                    sandbox: isRestricted ? "on" : chatSandbox,
                    restricted: isRestricted,
                    model,
                    resume: isRestricted && answer.plan === "approve_auto" ? { ...answer, plan: "approve_manual" } : answer,
                  });
                }}
              />
            ) : session.pendingApproval && !session.replying && !readOnly ? (
              <ApprovalCard
                approval={session.pendingApproval}
                onAnswer={(decision, always) =>
                  session.sendText("", {
                    folder: isChatMode ? null : workspace.folderPath,
                    chatMode: isChatMode,
                    desktopMode: isDesktopMode,
                    reasoningEffort: effectiveLevel,
                    permissionMode: restrictMode(permissionMode, isRestricted),
                    sandbox: isRestricted ? "on" : chatSandbox,
                    restricted: isRestricted,
                    model,
                    resume: { decision, always },
                  })
                }
              />
            ) : readOnly && !noticeDismissed && workspace.folderPath ? (
              <FolderMissingNotice
                folder={workspace.folderPath}
                busy={recreating}
                error={recreateError}
                onRecreate={handleRecreateFolder}
                onKeepReadOnly={() => setNoticeDismissed(true)}
                canRecreate={session.threadId !== null}
                onChooseFolder={() => {
                  session.clearFolderMissing();
                  workspace.setFolder(null);
                  workspace.openFolder();
                }}
              />
            ) : showTrustBanner && workspace.folderPath ? (
              <FolderTrustBanner
                folder={workspace.folderPath}
                risks={folderTrust?.risks ?? []}
                busy={trustBusy}
                onTrust={handleTrustFolder}
                onStayRestricted={() => setTrustDismissedFor(workspace.folderPath)}
              />
            ) : null
          }
        />
      {showSettings && (
        <ErrorBoundary name="Settings" onReset={() => setShowSettings(false)} resetLabel="Close settings">
          <SettingsPage
            initialTab={settingsTab}
            models={models}
            model={model}
            onModelChange={setModel}
            levels={levels}
            level={effectiveLevel}
            onLevelChange={setLevel}
            onProvidersChanged={refreshModels}
            onTrustChanged={() => {
              setTrustDismissedFor(null);
              setTrustVersion((v) => v + 1);
            }}
            onBack={() => {
              setShowSettings(false);
              setSettingsVersion((v) => v + 1);
            }}
          />
        </ErrorBoundary>
      )}
      {planInPanel && !showTrace && !showSettings && !showProjectsModal && !showScheduled && (
        <PlanPanel
          key={planInPanel}
          featureId={planInPanel}
          onClose={() => {
            setClosedPlan(planInPanel);
            setOpenedPlan(null);
          }}
        />
      )}
      {!isChatMode && !planInPanel && showFiles && !showTrace && !showSettings && !showProjectsModal && !showScheduled && workspace.folderPath && !readOnly && (
        <FilePanel
          key={workspace.folderPath}
          folder={workspace.folderPath}
          version={session.filesVersion}
          openRequest={openRequest}
          onClose={() => setShowFiles(false)}
        />
      )}
      {pendingUndo && (
        <ConfirmDialog
          title="Undo this reply's changes?"
          body="The folder goes back to how it was before this reply: edited files restored, deleted files back, new files removed. Changes made after it are undone too."
          confirmLabel="Undo changes"
          danger
          onConfirm={async () => {
            const snapshot = pendingUndo;
            setPendingUndo(null);
            if (!session.threadId) return;
            try {
              await restoreSnapshot(session.threadId, snapshot);
              session.addNotice("Changes undone: the folder is back to how it was before that reply.");
            } catch (e) {
              session.addNotice((e as Error).message, "error");
            }
          }}
          onCancel={() => setPendingUndo(null)}
        />
      )}
      {showFeatures && workspace.folderPath && (
        <FeaturesDialog
          folder={workspace.folderPath}
          threadId={session.threadId}
          lastSnapshot={[...session.lines].reverse().find((l) => l.usage?.snapshot)?.usage?.snapshot ?? null}
          onClose={() => setShowFeatures(false)}
          onOpenPlan={(id) => {
            setOpenedPlan(id);
            setClosedPlan(null);
            setShowFeatures(false);
          }}
        />
      )}
      {workspace.choosing && (
        <FolderChooser
          onChosen={(path) => workspace.finishChoosing(path)}
          onCancel={() => workspace.finishChoosing(null)}
        />
      )}
      {pendingDelete && (
        <ConfirmDialog
          title={`Delete "${pendingDelete.title || "Untitled chat"}"?`}
          body="This removes the chat, its messages and everything the agent remembered from it. It can't be undone."
          confirmLabel="Delete"
          danger
          onConfirm={handleConfirmDelete}
          onCancel={() => setPendingDelete(null)}
        />
      )}
      {showMemoryModal && (
        <MemoryEditorModal
          folder={isChatMode ? null : workspace.folderPath}
          onClose={() => setShowMemoryModal(false)}
        />
      )}
      {showDoctorModal && (
        <DoctorModal
          folder={isChatMode ? null : workspace.folderPath}
          model={model || null}
          onClose={() => setShowDoctorModal(false)}
        />
      )}
      {activeArtifact && (
        <ArtifactPreview
          artifact={activeArtifact}
          mode="modal"
          onClose={() => setActiveArtifact(null)}
        />
      )}
      </div>
    </ErrorBoundary>
  );
}

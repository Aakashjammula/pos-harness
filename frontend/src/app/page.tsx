import { useCallback, useEffect, useRef, useState } from "react";
import { costKnown } from "@/lib/format";
import { useChatSession } from "@/hooks/useChatSession";
import { useWorkspaceFolder } from "@/hooks/useWorkspaceFolder";
import {
  deleteSession,
  fetchSession,
  fetchSessions,
  markSessionRead,
  recreateFolder,
  renameSession,
  restoreSnapshot,
  switchVersion,
  type SessionSummary,
} from "@/lib/sessions";
import { fetchModels, type ModelInfo } from "@/lib/models";
import { fetchTools } from "@/lib/tools";
import { Sidebar, type AppMode } from "@/components/Sidebar";
import { ChatPanel } from "@/components/ChatPanel";
import { SettingsPage } from "@/components/SettingsPage";
import { ScheduledPage } from "@/components/ScheduledPage";
import { schedulerStatus } from "@/lib/schedules";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { TracePage } from "@/components/TracePage";
import { FilePanel, type OpenRequest } from "@/components/FilePanel";
import { FolderMissingNotice } from "@/components/FolderMissingNotice";
import { ApprovalCard } from "@/components/ApprovalCard";
import { FeaturesDialog } from "@/components/FeaturesDialog";
import { FolderChooser } from "@/components/FolderChooser";
import { PlanCard } from "@/components/PlanCard";
import { PlanPanel } from "@/components/PlanPanel";
import type { ImageAttachment, SandboxLevel } from "@/lib/chatStream";
import type { TurnAttachment } from "@/lib/types";
import type { PermissionMode } from "@/components/PermissionPicker";

/** "minimal" -> "Minimal": the picker's label for a provider's level. */
const levelLabel = (level: string) => level.charAt(0).toUpperCase() + level.slice(1);

export default function Home() {
  const session = useChatSession();
  // A folder picked while a chat is open starts a new chat there: a chat
  // stays in the folder it was made in (its snapshots and undo point there).
  const onFolderPickedRef = useRef<(path: string, previous: string | null) => void>(undefined);
  const workspace = useWorkspaceFolder((path, previous) => onFolderPickedRef.current?.(path, previous));
  // The level last picked. Shown only while the selected model has it; any
  // other model gets its own default (see `levels` below).
  const [level, setLevel] = useState("");
  const [appMode, setAppModeState] = useState<AppMode>("code");
  useEffect(() => {
    const saved = localStorage.getItem("pos.appMode");
    // eslint-disable-next-line react-hooks/set-state-in-effect -- read once from storage after mount
    if (saved === "chat" || saved === "code") setAppModeState(saved);
  }, []);
  const setAppMode = useCallback((next: AppMode) => {
    setAppModeState(next);
    localStorage.setItem("pos.appMode", next);
  }, []);
  const isChatMode = appMode === "chat";

  // Kept across chats and reloads -- except Full auto, which is never the
  // remembered default: a reload falls back to the last safe mode.
  const [permissionMode, setPermissionModeState] = useState<PermissionMode>("manual");
  useEffect(() => {
    const saved = localStorage.getItem("pos.permissionMode");
    // eslint-disable-next-line react-hooks/set-state-in-effect -- read once from storage after mount
    if (saved === "auto" || saved === "plan") setPermissionModeState(saved);
  }, []);
  const setPermissionMode = (m: PermissionMode) => {
    setPermissionModeState(m);
    if (m !== "full") localStorage.setItem("pos.permissionMode", m);
  };
  const [showSettings, setShowSettings] = useState(false);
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
  // The models the backend can call, and which one is selected. Names come
  // from the backend's .env; everything else is looked up there.
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [model, setModel] = useState("");
  // The selected model's own thinking levels (Spark: Off/On; gpt-5:
  // Minimal..High; gpt-4.1: none, so no picker). A level picked under
  // another model falls back to this one's default instead of being sent.
  const selected = models.find((m) => m.name === model);
  const levels = (selected?.thinking ?? []).map(levelLabel);
  const fallbackLevel = selected?.thinking_default ?? selected?.thinking?.[0] ?? "";
  const effectiveLevel = levels.includes(level) ? level : fallbackLevel ? levelLabel(fallbackLevel) : "";
  // Set when the backend has no usable provider credentials.
  const [configError, setConfigError] = useState<string | null>(null);
  // Shown when the agent's shell commands can't be sandboxed here.
  const [sandboxWarning, setSandboxWarning] = useState<string | null>(null);
  // pos's own sandbox (POS_SANDBOX), and the level picked for this chat:
  // null = pos's default. Each chat keeps its own (saved with the chat).
  const [serverSandbox, setServerSandbox] = useState<{ ok: boolean; level: string }>({ ok: true, level: "strict" });
  const [chatSandbox, setChatSandbox] = useState<SandboxLevel | null>(null);

  useEffect(() => {
    fetchTools()
      .then(({ sandbox }) => {
        if (sandbox) setServerSandbox({ ok: sandbox.ok, level: sandbox.level ?? "strict" });
        if (sandbox && !sandbox.ok) {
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

  const refreshModels = useCallback(() => {
    fetchModels()
      .then((d) => {
        setModels(d.models);
        setModel((cur) => (cur && d.models.some((m) => m.name === cur) ? cur : d.default));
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
  const lastUsage = [...session.lines].reverse().find((l) => l.usage?.context_tokens)?.usage;
  const contextUsed = lastUsage?.context_tokens ?? undefined;
  const contextWindow = lastUsage?.context_window ?? undefined;
  // What this chat has cost so far, summed over its replies.
  const chatCostUsd = session.lines.reduce((sum, l) => sum + (l.usage?.cost_usd ?? 0), 0) || undefined;
  // False when some reply had a call with no known price: the sum leaves it out.
  const chatCostKnown = session.lines.every((l) => !l.usage || costKnown(l.usage));
  // What summarizing this chat to fit the window cost, within that sum.
  const chatCompactionUsd =
    session.lines.reduce((sum, l) => sum + (l.usage?.breakdown?.compaction?.cost_usd ?? 0), 0) || undefined;

  const handleSendText = useCallback(
    (
      text: string,
      images?: ImageAttachment[],
      modelOverride?: string,
      attachments?: TurnAttachment[],
      threadIdOverride?: string,
    ) =>
      session.sendText(text, {
        folder: isChatMode ? null : workspace.folderPath,
        chatMode: isChatMode,
        reasoningEffort: modelOverride ? "" : effectiveLevel,
        model: modelOverride ?? model,
        images,
        attachments,
        threadIdOverride,
        permissionMode,
        sandboxLevel: chatSandbox,
      }),
    [session, isChatMode, workspace.folderPath, effectiveLevel, model, permissionMode, chatSandbox]
  );

  // Edit and Retry: the same message settings, as a new version of that message.
  const handleResend = useCallback(
    (turnId: number, text: string) =>
      session.sendText(text, {
        folder: isChatMode ? null : workspace.folderPath,
        chatMode: isChatMode,
        reasoningEffort: effectiveLevel,
        model,
        permissionMode,
        sandboxLevel: chatSandbox,
        editOf: turnId,
      }),
    [session, isChatMode, workspace.folderPath, effectiveLevel, model, permissionMode, chatSandbox]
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
      try {
        const { turns, pending_approval, pending_plan, sandbox_level } = await fetchSession(summary.id);
        setAppMode(summary.folder ? "code" : "chat");
        workspace.setFolder(summary.folder);
        setChatSandbox(sandbox_level ?? null);
        session.loadHistory(summary.id, turns, pending_approval ?? null, pending_plan ?? null);
        setShowScheduled(false);
        if (summary.unread) {
          // Opening a scheduled run's chat is reading it.
          await markSessionRead(summary.id);
          refreshSessions();
        }
        setOpenedMissing(Boolean(summary.folder) && !summary.folder_exists);
        setNoticeDismissed(false);
        setRecreateError(null);
      } catch {
        // leave the current transcript alone if the reload fails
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
      setAppMode("code");
      workspace.setFolder(folder);
      session.newChat();
      setChatSandbox(null);
      setOpenedMissing(false);
      setShowScheduled(false);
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
    } catch {
      // leave the list alone if the delete failed
    }
  }, [pendingDelete, session, refreshSessions, workspace]);

  const handleAppModeChange = useCallback(
    (next: AppMode) => {
      if (next === appMode) return;
      setAppMode(next);
      session.newChat();
      setOpenedMissing(false);
      setShowScheduled(false);
      if (next === "chat") {
        setShowFiles(false);
        setShowFeatures(false);
      }
    },
    [appMode, setAppMode, session]
  );

  // Code mode: every new chat asks for its folder. Chat mode: starts fresh immediately.
  const handleNewChat = useCallback(() => {
    session.newChat();
    setChatSandbox(null);
    setOpenedMissing(false);
    setShowScheduled(false);
    if (!isChatMode) {
      workspace.setFolder(null);
      workspace.openFolder();
    }
  }, [session, workspace, isChatMode]);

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

  return (
    <div className="flex h-dvh items-stretch overflow-hidden">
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
        onRenameSession={async (summary, title) => {
          await renameSession(summary.id, title);
          await refreshSessions();
        }}
        onOpenFolder={workspace.openFolder}
        onOpenSettings={() => setShowSettings(true)}
        onOpenScheduled={() => setShowScheduled(true)}
        scheduledOpen={showScheduled}
        open={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
      />
      {showScheduled ? (
        <ScheduledPage
          folders={[...new Set((sessions ?? []).map((s) => s.folder).filter((f): f is string => !!f))]}
          currentFolder={workspace.folderPath}
          models={models}
          defaultModel={model}
          onOpenChat={handleOpenRunChat}
          onBack={() => setShowScheduled(false)}
          onOpenSidebar={() => setSidebarOpen(true)}
        />
      ) : showTrace ? (
        <TracePage lines={session.lines} onBack={() => setShowTrace(false)} root={workspace.folderPath} />
      ) : (
        <ChatPanel
          permissionMode={permissionMode}
          onPermissionModeChange={setPermissionMode}
          sandboxLevel={chatSandbox ?? serverSandbox.level}
          sandboxAvailable={serverSandbox.ok}
          onSandboxLevelChange={setChatSandbox}
          visionModels={models.filter((m) => !m.error && m.vision).map((m) => m.name)}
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
          models={models.filter((m) => !m.error).map((m) => m.name)}
          onModelChange={setModel}
          levels={levels}
          level={effectiveLevel}
          onLevelChange={setLevel}
          folderName={isChatMode ? null : workspace.folderName}
          folderPath={isChatMode ? null : workspace.folderPath}
          chatMode={isChatMode}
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
                  const mode = answer.plan === "approve_auto" ? "auto" : answer.plan === "approve_manual" ? "manual" : permissionMode;
                  if (mode !== permissionMode) setPermissionMode(mode);
                  session.sendText("", {
                    folder: isChatMode ? null : workspace.folderPath,
                    chatMode: isChatMode,
                    reasoningEffort: effectiveLevel,
                    permissionMode: mode,
                    sandboxLevel: chatSandbox,
                    model,
                    resume: answer,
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
                    reasoningEffort: effectiveLevel,
                    permissionMode,
                    sandboxLevel: chatSandbox,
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
            ) : null
          }
        />
      )}
      {showSettings && (
        <SettingsPage
          models={models}
          model={model}
          onModelChange={setModel}
          levels={levels}
          level={effectiveLevel}
          onLevelChange={setLevel}
          onProvidersChanged={refreshModels}
          onBack={() => setShowSettings(false)}
        />
      )}
      {planInPanel && !showTrace && !showSettings && (
        <PlanPanel
          key={planInPanel}
          featureId={planInPanel}
          onClose={() => {
            setClosedPlan(planInPanel);
            setOpenedPlan(null);
          }}
        />
      )}
      {!isChatMode && !planInPanel && showFiles && !showTrace && !showSettings && workspace.folderPath && !readOnly && (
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
    </div>
  );
}

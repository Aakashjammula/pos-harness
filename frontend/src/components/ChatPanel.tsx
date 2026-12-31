import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { TranscriptLine, TurnAttachment } from "@/lib/types";
import { ModelPicker } from "./ModelPicker";
import { PlusMenu } from "./PlusMenu";
import { PermissionPicker } from "./PermissionPicker";
import type { PermissionMode, SandboxSetting } from "@/lib/modes";
import { findLabel, type ModelLabel } from "@/lib/modelNames";
import { SandboxPicker } from "./SandboxPicker";
import type { Approval, ImageAttachment } from "@/lib/chatStream";
import { ArrowDownIcon, FolderIcon, MenuIcon, MicIcon } from "./icons";
import { ContextMeter } from "./ContextMeter";
import { VoiceSetup } from "./VoiceSetup";
import { VoiceModeButton } from "./VoiceModeButton";
import { useVoiceInput } from "@/hooks/useVoiceInput";
import { playChime, spokenPart, useVoiceSession, type VoiceState } from "@/lib/voiceSession";
import { fetchVoiceSettings } from "@/lib/voice";
import { speakStream, speakText } from "@/lib/tts";
import { AssistantMessage } from "./AssistantMessage";
import { UserMessage } from "./UserMessage";
import { ComposerMenu, type MenuItem } from "./ComposerMenu";
import { readBase64, searchFiles, uploadThreadAttachment } from "@/lib/files";
import { listCustomCommands } from "@/lib/commands";
import { fetchSettings, fetchTools } from "@/lib/tools";

interface ChatPanelProps {
  lines: TranscriptLine[];
  lineCountLabel: string;
  onSendText: (
    text: string,
    images?: ImageAttachment[],
    modelOverride?: string,
    attachments?: TurnAttachment[],
    threadIdOverride?: string,
    voice?: boolean,
    voiceTiming?: { speech_end_to_send_ms?: number },
  ) => void;
  /** Current thread ID (used to group uploaded files in data/uploads/<thread_id>/). */
  threadId?: string | null;
  /** Desktop mode: no folder, but its clicks go by the permission mode. */
  desktopMode?: boolean;
  /** The selected model accepts images. */
  vision: boolean;
  onOpenSettings: () => void;
  replying: boolean; // a reply is still streaming in
  stopping: boolean; // Stop was pressed; the reply is winding down
  onStop: () => void;
  activity: string | null; // e.g. "read_file /skills/pdf/SKILL.md" while a tool runs
  contextUsed?: number;
  contextWindow?: number;
  chatCostUsd?: number;
  chatCostKnown?: boolean;
  chatCompactionUsd?: number;
  model: string;
  models: ModelLabel[]; // what the backend offers
  onModelChange: (model: string) => void;
  levels: string[];
  level: string;
  permissionMode: PermissionMode;
  onPermissionModeChange: (m: PermissionMode) => void;
  /** The chat's sandbox switch (picked, else pos's default), whether
   * commands can be sandboxed here at all, and if not, why. */
  sandbox: SandboxSetting;
  sandboxAvailable: boolean;
  sandboxReason?: string;
  onSandboxChange: (s: SandboxSetting) => void;
  onLevelChange: (level: string) => void;
  folderName: string | null; // null = no folder open yet -- chat is locked until then
  folderPath: string | null; // the same folder's real path, for @-mention search
  onNewChat: () => void;
  folderReady: boolean; // false until the saved folder has been restored
  onOpenFolder: () => void;
  folderPicking: boolean; // the native OS dialog is open, waiting on you
  folderError: string | null;
  configError: string | null; // provider not set up; chatting will fail
  onOpenTrace: () => void;
  /** Opens a project file in the file panel. */
  onOpenFile: (path: string) => void;
  filesOpen: boolean;
  onToggleFiles: () => void;
  /** Opens the folder's features (plans, their docs, files changed). */
  onOpenFeatures?: () => void;
  /** General Chat mode (no project folder required). */
  chatMode?: boolean;
  /** Shown above the composer all the time (Desktop mode's switches). */
  banner?: ReactNode;
  /** The chat's folder is gone: show the transcript, refuse new messages. */
  readOnly: boolean;
  /** Shown above the composer, e.g. the missing-folder notice. */
  notice?: ReactNode;
  /** Text of a refused message to put back in the composer; cleared via onDraftTaken. */
  restoreDraft?: string | null;
  /** Changes whenever a different chat is shown (new or opened). */
  chatVersion: number;
  /** Which chat the box is typing into ("new" before it has an id): what
   * you were typing is kept per chat, and comes back when you return. */
  draftKey?: string;
  /** Undoes a reply's file changes, given the snapshot taken before it. */
  onUndo?: (snapshot: string) => void;
  /** Sends text as a new version of one of your messages (Edit, Retry). */
  onResend?: (turnId: number, text: string) => void;
  /** Shows another version of one of your messages. */
  onSwitchVersion?: (turnId: number) => void;
  /** Set when shell commands can't be sandboxed on this machine. */
  sandboxWarning?: string | null;
  onDraftTaken?: () => void;
  /** Opens the chat list, which is a drawer on narrow screens. */
  onOpenSidebar?: () => void;
  /** Handles built-in slash commands (/compact, /init, /memory, /doctor, /projects). */
  onSlashCommand?: (command: string, arg?: string) => void;
  /** Active Chat Mode project name (if assigned). */
  activeProjectName?: string | null;
  /** Opens the Chat Mode Projects modal. */
  onOpenProjects?: () => void;
  /** Bumps when Settings closes so enabled skills refresh. */
  settingsVersion?: number;
  /** Tool approval currently waiting on the user, if any. */
  pendingApproval?: Approval | null;
  /** Approves or denies the open approval card (used by voice "yes"/"no"). */
  onAnswerApproval?: (decision: "approve" | "reject") => void;
  /** Hides the panel with CSS while keeping it mounted (preserves drafts, attachments, and queue). */
  hidden?: boolean;
  /** True when any modal, dialog, drawer, or alternate view is open so Esc does not stop a reply. */
  overlayOpen?: boolean;
}

/** What "/" offers at the start of the box. */
const IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"];
const MAX_ATTACHMENTS = 8;
const MAX_FILE_BYTES = 20 * 1024 * 1024;

interface Attachment {
  id: string;
  file: File;
  image: boolean; // sent to the model; otherwise copied into uploads/
  url: string | null; // preview, for images
}

const VOICE_STATE_LABELS: Record<VoiceState, string> = {
  off: "",
  starting: "Starting…",
  listening: "Listening",
  hearing: "Hearing…",
  thinking: "Thinking",
  working: "Working",
  speaking: "Speaking",
};

function findLastBotLine(lines: TranscriptLine[]): TranscriptLine | undefined {
  for (let i = lines.length - 1; i >= 0; i--) {
    if (lines[i].who === "bot") return lines[i];
  }
  return undefined;
}

const COMMANDS: MenuItem[] = [
  { key: "compact", label: "/compact", detail: "Compact conversation history to free context window", icon: "⇕" },
  { key: "init", label: "/init", detail: "Inspect this project and create/update AGENTS.md", icon: "◈" },
  { key: "memory", label: "/memory", detail: "Edit Global or Project AGENTS.md instructions", icon: "✎" },
  { key: "doctor", label: "/doctor", detail: "Run diagnostics (model, providers, sandbox, trust, MCP)", icon: "✚" },
  { key: "projects", label: "/projects", detail: "Manage Chat Mode Projects & knowledge files", icon: "◫" },
  { key: "new", label: "/new", detail: "Start a new chat in this folder", icon: "+" },
  { key: "clear", label: "/clear", detail: "Clear the conversation (starts a new chat)", icon: "⌫" },
  { key: "upload", label: "/upload", detail: "Attach files or images (Ctrl+U)", icon: "⇪" },
  { key: "files", label: "/files", detail: "Show or hide the file panel", icon: "▤" },
  { key: "model", label: "/model", detail: "Switch model", icon: "◇" },
  { key: "trace", label: "/trace", detail: "Every step of this chat, with tokens and cost", icon: "≋" },
  { key: "settings", label: "/settings", detail: "Open settings", icon: "⚙" },
  { key: "help", label: "/help", detail: "What / and @ can do", icon: "?" },
];

/** A popup the composer is showing: what it lists, the text it is
 * completing, and where that text starts in the box. */
interface MenuState {
  kind: "file" | "command" | "model";
  query: string;
  start: number;
}

/** Which popup, if any, the text before the cursor calls for: "/word" at
 * the very start, or "@word" after a space or at the start. */
function menuFor(value: string, caret: number): MenuState | null {
  const before = value.slice(0, caret);
  const command = /^\/(\S*)$/.exec(before);
  if (command) return { kind: "command", query: command[1], start: 0 };
  const mention = /(?:^|\s)@(\S*)$/.exec(before);
  if (mention) return { kind: "file", query: mention[1], start: caret - mention[1].length - 1 };
  return null;
}

// Per browser only, as a convenience: storage may be blocked, and then
// drafts just aren't kept.
const draftStore = (key: string) => `pos.draft.${key}`;
function loadDraft(key: string): string {
  try {
    return localStorage.getItem(draftStore(key)) ?? "";
  } catch {
    return "";
  }
}
function saveDraft(key: string, text: string) {
  try {
    if (text.trim()) localStorage.setItem(draftStore(key), text);
    else localStorage.removeItem(draftStore(key));
  } catch {
    // storage blocked: nothing kept
  }
}

// An answer is every bot line between two of your messages: a reply that
// paused for approval is stored once per resume, but it is one answer.
type TranscriptItem = { kind: "line"; line: TranscriptLine } | { kind: "answer"; lines: TranscriptLine[] };

interface TranscriptListProps {
  items: TranscriptItem[];
  empty: boolean;
  settled: boolean;
  locked: boolean;
  chatMode: boolean;
  replying: boolean;
  readOnly: boolean;
  activity: string | null;
  onOpenFile: (path: string) => void;
  folderPath: string | null;
  onUndo?: (snapshot: string) => void;
  onResend?: (turnId: number, text: string) => void;
  onSwitchVersion?: (turnId: number) => void;
}

/** Memoized message list so typing in the composer does not re-render the transcript. */
const TranscriptList = memo(function TranscriptList({
  items,
  empty,
  settled,
  locked,
  chatMode,
  replying,
  readOnly,
  activity,
  onOpenFile,
  folderPath,
  onUndo,
  onResend,
  onSwitchVersion,
}: TranscriptListProps) {
  const canAct = !replying && !readOnly;
  const undoHandler = onUndo && canAct ? onUndo : undefined;

  return (
    <div className="px-4 sm:px-6">
      <div className="mx-auto max-w-[720px] pt-8 pb-4">
        {empty && settled && (
          <div className="pt-[20vh] text-center text-sm text-text-faint">
            {locked ? "Open a folder to start chatting." : chatMode ? "How can I help you today?" : "Ask something."}
          </div>
        )}
        {items.map((item, index) => {
          const latest = index === items.length - 1;
          if (item.kind === "answer") {
            const streaming = replying && latest;
            return (
              <div key={item.lines[0].id} className="mb-8 text-[16px] leading-7 break-words">
                <AssistantMessage
                  lines={item.lines}
                  streaming={streaming}
                  latest={latest}
                  activity={streaming ? activity : null}
                  onOpenFile={onOpenFile}
                  root={folderPath}
                  onUndo={undoHandler}
                />
              </div>
            );
          }
          const line = item.line;
          if (line.who === "system") {
            return (
              <div key={line.id} className="mb-6 flex justify-center">
                <span className="text-center text-[13px] text-text-faint italic">{line.text}</span>
              </div>
            );
          }
          if (line.who === "error") {
            return (
              <div key={line.id} className="mb-8">
                <div
                  role="alert"
                  className="max-w-full rounded-lg border border-danger/40 bg-danger-tint px-3.5 py-2.5 text-[14px] break-words whitespace-pre-wrap text-danger"
                >
                  {line.text}
                </div>
              </div>
            );
          }
          return (
            <UserMessage
              key={line.id}
              line={line}
              canAct={canAct}
              onResend={onResend}
              onSwitch={onSwitchVersion}
            />
          );
        })}
      </div>
    </div>
  );
});

export function ChatPanel({
  lines,
  lineCountLabel,
  onSendText,
  threadId = null,
  vision,
  desktopMode = false,
  onOpenSettings,
  replying,
  stopping,
  onStop,
  activity,
  contextUsed,
  contextWindow,
  chatCostUsd,
  chatCostKnown,
  chatCompactionUsd,
  model,
  models,
  onModelChange,
  levels,
  level,
  permissionMode,
  onPermissionModeChange,
  sandbox,
  sandboxAvailable,
  sandboxReason,
  onSandboxChange,
  onLevelChange,
  folderName,
  folderPath,
  onNewChat,
  folderReady,
  onOpenFolder,
  folderPicking,
  folderError,
  configError,
  onOpenTrace,
  onOpenFile,
  filesOpen,
  onToggleFiles,
  onOpenFeatures,
  chatMode = false,
  banner = null,
  readOnly,
  notice,
  restoreDraft,
  onDraftTaken,
  chatVersion,
  draftKey = "new",
  onUndo,
  onResend,
  onSwitchVersion,
  sandboxWarning,
  onOpenSidebar,
  onSlashCommand,
  activeProjectName,
  onOpenProjects,
  settingsVersion = 0,
  pendingApproval,
  onAnswerApproval,
  hidden = false,
  overlayOpen = false,
}: ChatPanelProps) {
  const transcriptRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [textValue, setTextValue] = useState(() => loadDraft(draftKey));

  // What you were typing, per chat: switching chats (or reloading) keeps it.
  const draftKeyRef = useRef(draftKey);
  useEffect(() => {
    if (draftKeyRef.current === draftKey) return;
    draftKeyRef.current = draftKey;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the other chat's draft comes back
    setTextValue(loadDraft(draftKey));
  }, [draftKey]);
  useEffect(() => {
    saveDraft(draftKeyRef.current, textValue);
  }, [textValue]);

  // A message the server refused comes back to the box it was typed in.
  useEffect(() => {
    if (restoreDraft == null) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- one-shot handoff from the session
    setTextValue(restoreDraft);
    onDraftTaken?.();
  }, [restoreDraft, onDraftTaken]);
  // A message sent while a reply was still running; it goes when that ends.
  const [queued, setQueued] = useState<string | null>(null);
  const queuedChatRef = useRef<number>(chatVersion);
  // A message queued in one chat must not be sent into the next one.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- reset on chat change
    setQueued(null);
    setQueuedVoice(null);
    setAttachments((prev) => {
      prev.forEach((a) => a.url && URL.revokeObjectURL(a.url));
      return [];
    });
    setAttachError(null);
    setVisionOffer(null);
    setLevelChanged(false);
    setMenu(null);
  }, [chatVersion]);
  // The "/" or "@" popup, its file results, and the highlighted row.
  const [menu, setMenu] = useState<MenuState | null>(null);
  const [fileItems, setFileItems] = useState<MenuItem[]>([]);
  const [menuActive, setMenuActive] = useState(0);
  const [showHelp, setShowHelp] = useState(false);
  const [voiceSetupOpen, setVoiceSetupOpen] = useState(false);
  const [voiceSetupReason, setVoiceSetupReason] = useState<string | null>(null);
  const voice = useVoiceInput({
    onTranscript: (spoken) => {
      const el = textareaRef.current;
      setTextValue((prev) => {
        const start = el?.selectionStart ?? prev.length;
        const end = el?.selectionEnd ?? prev.length;
        const before = prev.slice(0, start);
        const after = prev.slice(end);
        const needLeadingSpace = before.length > 0 && !/\s$/.test(before);
        const needTrailingSpace = after.length > 0 && !/^\s/.test(after);
        const inserted = `${needLeadingSpace ? " " : ""}${spoken}${needTrailingSpace ? " " : ""}`;
        const next = before + inserted + after;
        const nextPos = before.length + inserted.length;
        window.requestAnimationFrame(() => {
          if (textareaRef.current) {
            textareaRef.current.focus();
            textareaRef.current.setSelectionRange(nextPos, nextPos);
          }
        });
        return next;
      });
    },
    onNeedsSetup: (reason) => {
      setVoiceSetupReason(reason ?? null);
      setVoiceSetupOpen(true);
    },
  });

  // Voice belongs to the chat it was started in: switching chats cancels a
  // recording or a transcription still running, so its text can't land in
  // the next chat's box. (A cancelled session drops its result.)
  const voiceBusy = voice.state !== "idle" && voice.state !== "error";
  const voiceBusyRef = useRef(false);
  const cancelVoiceRef = useRef(voice.cancel);
  useEffect(() => {
    voiceBusyRef.current = voiceBusy;
    cancelVoiceRef.current = voice.cancel;
  }, [voiceBusy, voice.cancel]);
  const voiceKeyRef = useRef(draftKey);
  useEffect(() => {
    if (voiceKeyRef.current === draftKey) return;
    voiceKeyRef.current = draftKey;
    if (voiceBusyRef.current) cancelVoiceRef.current();
  }, [draftKey]);

  // Esc cancels a recording only. Listens in the capture phase, so it runs
  // before the stop-reply listener below and keeps a reply that is still
  // streaming from being stopped by the same key press.
  const voiceActive = voice.state === "recording" || voice.state === "starting";
  const cancelVoice = voice.cancel;
  useEffect(() => {
    if (!voiceActive) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        cancelVoice();
      }
    };
    window.addEventListener("keydown", onKey, { capture: true });
    return () => window.removeEventListener("keydown", onKey, { capture: true });
  }, [voiceActive, cancelVoice]);
  // Hands-free voice mode session.
  const [queuedVoice, setQueuedVoice] = useState<{ text: string; speechEndMs?: number } | null>(null);
  const [speakReplies, setSpeakReplies] = useState(true);
  const [voiceLatencyMs, setVoiceLatencyMs] = useState<number | null>(null);
  const lastTurnSentAtRef = useRef<number | null>(null);
  const activeSpeechRef = useRef<{ stop: () => void } | null>(null);
  const liveTtsStreamRef = useRef<{
    push: (text: string) => void;
    end: () => void;
    stop: () => void;
  } | null>(null);
  const liveTtsProgressRef = useRef<{
    botId: string | null;
    sentChars: number;
    sentText: string;
    capped: boolean;
    started: boolean;
  }>({ botId: null, sentChars: 0, sentText: "", capped: false, started: false });
  const prevReplyingForLiveTtsRef = useRef(replying);
  const replyingRef = useRef(replying);
  const activityRef = useRef(activity);
  const pendingApprovalRef = useRef(pendingApproval);
  const onAnswerApprovalRef = useRef(onAnswerApproval);
  useEffect(() => {
    replyingRef.current = replying;
    activityRef.current = activity;
    pendingApprovalRef.current = pendingApproval;
    onAnswerApprovalRef.current = onAnswerApproval;
  }, [replying, activity, pendingApproval, onAnswerApproval]);

  const stopSpeaking = () => {
    if (replyingRef.current) {
      liveTtsProgressRef.current.capped = true;
    }
    liveTtsStreamRef.current = null;
    const cur = activeSpeechRef.current;
    activeSpeechRef.current = null;
    cur?.stop();
  };

  const voiceMode = useVoiceSession(threadId, {
    replying,
    activity,
    onTurn: (text, speechEndMs) => {
      const cleaned = text.trim();
      if (!cleaned) return;
      const now = performance.now();
      if (replyingRef.current) {
        setQueuedVoice({ text: cleaned, speechEndMs });
        return;
      }
      lastTurnSentAtRef.current = now;
      const timing = speechEndMs !== undefined ? { speech_end_to_send_ms: speechEndMs } : undefined;
      onSendText(cleaned, undefined, undefined, undefined, undefined, true, timing);
      setLevelChanged(false);
    },
    onBargeIn: () => {
      stopSpeaking();
      setQueuedVoice(null);
      if (replyingRef.current) onStop();
    },
    onCommand: (name) => {
      if (name === "stop") {
        stopSpeaking();
        setQueuedVoice(null);
        onStop();
      } else if (name === "yes" || name === "no") {
        if (pendingApprovalRef.current && !replyingRef.current && onAnswerApprovalRef.current) {
          stopSpeaking();
          onAnswerApprovalRef.current(name === "yes" ? "approve" : "reject");
        }
      }
    },
  });

  const setVoiceSpeaking = voiceMode.setSpeaking;
  const speak = useRef<(text: string) => void>(() => {});
  useEffect(() => {
    speak.current = (text: string) => {
      const clean = text.trim();
      if (!clean) return;
      stopSpeaking();
      setVoiceSpeaking(true, clean);
      const handle = speakText(clean, {
        onStart: () => {
          if (lastTurnSentAtRef.current !== null) {
            setVoiceLatencyMs(Math.round(performance.now() - lastTurnSentAtRef.current));
            lastTurnSentAtRef.current = null;
          }
        },
        onEnd: () => {
          if (activeSpeechRef.current === handle) {
            activeSpeechRef.current = null;
            setVoiceSpeaking(false, "");
          }
        },
      });
      activeSpeechRef.current = handle;
    };
  }, [setVoiceSpeaking]);

  // Stop speech cleanly if voice mode turns off.
  useEffect(() => {
    if (!voiceMode.active) {
      stopSpeaking();
    }
  }, [voiceMode.active]);

  // Flush queued voice turn as soon as the current reply finishes (never while an approval is waiting).
  useEffect(() => {
    if (replying || pendingApproval || queuedVoice === null) return;
    lastTurnSentAtRef.current = performance.now();
    const timing =
      queuedVoice.speechEndMs !== undefined ? { speech_end_to_send_ms: queuedVoice.speechEndMs } : undefined;
    onSendText(queuedVoice.text, undefined, undefined, undefined, undefined, true, timing);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- flush queue on reply end
    setQueuedVoice(null);
    setLevelChanged(false);
  }, [replying, pendingApproval, queuedVoice, onSendText]);

  // Long tool filler: after 6 s of an active tool run with Speak replies on, say "Working on it." once per run.
  const toolRunning = !!activity;
  const fillerSpokenRef = useRef(false);
  useEffect(() => {
    if (!replying) {
      fillerSpokenRef.current = false;
      return;
    }
    if (!toolRunning || !voiceMode.active || !speakReplies || fillerSpokenRef.current) return;
    const timer = window.setTimeout(() => {
      if (replyingRef.current && activityRef.current && !fillerSpokenRef.current && !activeSpeechRef.current) {
        fillerSpokenRef.current = true;
        speak.current("Working on it.");
      }
    }, 6000);
    return () => window.clearTimeout(timer);
  }, [replying, toolRunning, voiceMode.active, speakReplies]);

  // Live sentence-streaming TTS: as the LLM streams its reply in voice mode,
  // start speaking completed sentences of the first paragraph immediately
  // instead of waiting for the whole reply to finish.
  useEffect(() => {
    const wasReplying = prevReplyingForLiveTtsRef.current;
    prevReplyingForLiveTtsRef.current = replying;
    if (!wasReplying && replying) {
      liveTtsProgressRef.current = { botId: null, sentChars: 0, sentText: "", capped: false, started: false };
    }
    if (!replying || !voiceMode.active || !speakReplies || pendingApproval) return;

    const lastBot = findLastBotLine(lines);
    if (!lastBot || !lastBot.text) return;

    if (liveTtsProgressRef.current.botId !== lastBot.id) {
      liveTtsProgressRef.current = { botId: lastBot.id, sentChars: 0, sentText: "", capped: false, started: false };
    }
    const progress = liveTtsProgressRef.current;
    if (progress.capped) return;

    const raw = lastBot.text.trimStart();
    if (raw.startsWith("```")) return;
    const blankIdx = raw.search(/\n\s*\n/);
    const firstPara = (blankIdx >= 0 ? raw.slice(0, blankIdx) : raw).replace(/\s+/g, " ");
    const cap = 400;
    const windowText = firstPara.slice(0, cap);

    const startOffset = progress.sentChars;
    const unread = windowText.slice(startOffset);
    const match = /[.!?](?=\s)/.exec(unread);
    const hitCap = firstPara.length >= cap || blankIdx >= 0;
    if (!match && !hitCap) return;

    let chunk = "";
    let nextSentChars = startOffset;
    if (hitCap) {
      chunk = spokenPart(unread, cap - startOffset);
      nextSentChars = windowText.length;
    } else if (match) {
      let lastEnd = 0;
      const re = /[.!?](?=\s)/g;
      let m: RegExpExecArray | null;
      while ((m = re.exec(unread)) !== null) {
        lastEnd = m.index + 1;
      }
      chunk = unread.slice(0, lastEnd).trim();
      nextSentChars = startOffset + lastEnd;
    }
    if (!chunk) {
      if (hitCap) {
        progress.capped = true;
        liveTtsStreamRef.current?.end();
      }
      return;
    }

    let st = liveTtsStreamRef.current;
    if (!st) {
      stopSpeaking();
      const handle = speakStream({
        onStart: () => {
          if (lastTurnSentAtRef.current !== null) {
            setVoiceLatencyMs(Math.round(performance.now() - lastTurnSentAtRef.current));
            lastTurnSentAtRef.current = null;
          }
        },
        onEnd: () => {
          if (activeSpeechRef.current === handle) {
            activeSpeechRef.current = null;
            setVoiceSpeaking(false, "");
          }
          if (liveTtsStreamRef.current === handle) liveTtsStreamRef.current = null;
        },
      });
      activeSpeechRef.current = handle;
      liveTtsStreamRef.current = handle;
      st = handle;
    }

    progress.started = true;
    progress.sentChars = Math.min(windowText.length, nextSentChars);
    progress.sentText = progress.sentText ? `${progress.sentText} ${chunk}` : chunk;
    if (hitCap) progress.capped = true;
    setVoiceSpeaking(true, progress.sentText);
    st.push(chunk);
    if (progress.capped) st.end();
  }, [lines, replying, voiceMode.active, speakReplies, pendingApproval, setVoiceSpeaking]);

  // On reply completion: flush any remaining live TTS stream, or speak the approval/first paragraph.
  const prevReplyingForVoiceRef = useRef(replying);
  useEffect(() => {
    const wasReplying = prevReplyingForVoiceRef.current;
    prevReplyingForVoiceRef.current = replying;
    if (!wasReplying || replying || !voiceMode.active) return;

    if (pendingApproval) {
      stopSpeaking();
      const promptText = `Needs your approval: ${pendingApproval.tool}. Say yes or no.`;
      if (speakReplies) {
        speak.current(promptText);
      } else {
        playChime();
      }
      return;
    }

    if (speakReplies) {
      const lastBot = findLastBotLine(lines);
      const part = lastBot ? spokenPart(lastBot.text) : "";
      const st = liveTtsStreamRef.current;
      const progress = liveTtsProgressRef.current;
      if (st) {
        if (!progress.capped && part.length > progress.sentChars) {
          const tail = part.slice(progress.sentChars).trim();
          if (tail) {
            progress.sentText = progress.sentText ? `${progress.sentText} ${tail}` : tail;
            setVoiceSpeaking(true, progress.sentText);
            st.push(tail);
          }
        }
        st.end();
        liveTtsStreamRef.current = null;
      } else if (part && (!progress.started || progress.botId !== lastBot?.id)) {
        speak.current(part);
      }
    } else {
      playChime();
    }
  }, [replying, voiceMode.active, speakReplies, pendingApproval, lines, setVoiceSpeaking]);

  // Files added to the next message: images go to the model, documents are
  // copied into the folder's uploads/ and mentioned.
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const attachmentsRef = useRef<Attachment[]>([]);
  attachmentsRef.current = attachments;
  useEffect(() => {
    return () => {
      attachmentsRef.current.forEach((a) => a.url && URL.revokeObjectURL(a.url));
    };
  }, []);
  const [attachError, setAttachError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const chatVersionRef = useRef(chatVersion);
  chatVersionRef.current = chatVersion;
  // Set when images are attached but the model can't see: offers a switch.
  const [visionOffer, setVisionOffer] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  // Skills and custom file-based commands (.pos/commands/*.md, /review) run as "/" commands too.
  const [skillCommands, setSkillCommands] = useState<MenuItem[]>([]);
  const [customCommands, setCustomCommands] = useState<MenuItem[]>([]);
  useEffect(() => {
    let live = true;
    fetchTools()
      .then(({ skills }) => {
        if (!live) return;
        setSkillCommands(
          (skills ?? [])
            .filter((sk) => sk.enabled)
            .map((sk) => ({ key: `skill:${sk.name}`, label: `/${sk.name}`, detail: sk.description.slice(0, 80), icon: "✦" })),
        );
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [settingsVersion]);
  useEffect(() => {
    let live = true;
    listCustomCommands(chatMode ? null : folderPath)
      .then((cmds) => {
        if (!live) return;
        setCustomCommands(
          cmds.map((c) => ({
            key: `custom:${c.name}`,
            label: `/${c.name}`,
            detail: c.description || (c.argument_hint ? `Args: ${c.argument_hint}` : "Custom command"),
            icon: "⌘",
          })),
        );
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [folderPath, chatMode, settingsVersion]);

  function addFiles(files: FileList | File[]) {
    const incoming = Array.from(files);
    const errors: string[] = [];
    const sized = incoming.filter((file) => {
      if (file.size > MAX_FILE_BYTES) {
        errors.push(`${file.name} exceeds the 20 MB limit.`);
        return false;
      }
      return true;
    });
    const remaining = Math.max(0, MAX_ATTACHMENTS - attachmentsRef.current.length);
    if (sized.length > remaining) {
      errors.push(`Up to ${MAX_ATTACHMENTS} files can be attached at once.`);
    }
    const accepted = sized.slice(0, remaining).map((file) => ({
      id: `${file.name}-${file.size}-${Math.random().toString(36).slice(2, 7)}`,
      file,
      image: IMAGE_TYPES.includes(file.type),
      url: IMAGE_TYPES.includes(file.type) ? URL.createObjectURL(file) : null,
    }));
    setAttachError(errors.length ? errors.join(" ") : null);
    if (accepted.length) {
      setAttachments((prev) => [...prev, ...accepted]);
    }
  }
  function removeAttachment(id: string) {
    setAttachments((prev) => {
      const target = prev.find((a) => a.id === id);
      if (target?.url) URL.revokeObjectURL(target.url);
      return prev.filter((a) => a.id !== id);
    });
  }

  const availableCommands = useMemo(
    () => COMMANDS.filter((c) => (chatMode ? c.key !== "files" && c.key !== "init" : c.key !== "projects")),
    [chatMode],
  );

  const menuItems: MenuItem[] = useMemo(() => {
    if (!menu) return [];
    if (menu.kind === "command") return [...availableCommands, ...customCommands, ...skillCommands].filter((c) => c.label.startsWith(`/${menu.query}`));
    if (menu.kind === "model") return models.map((m) => ({ key: m.id, label: m.name, icon: m === findLabel(models, model) ? "✓" : "" }));
    return fileItems;
  }, [menu, availableCommands, customCommands, models, model, fileItems, skillCommands]);

  // Files come from the server, a moment after typing pauses.
  const fileQuery = menu?.kind === "file" ? menu.query : null;
  useEffect(() => {
    if (fileQuery === null || !folderPath) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      searchFiles(folderPath, fileQuery, controller.signal)
        .then((entries) =>
          setFileItems(
            entries.map((e) => ({
              key: e.path,
              label: e.type === "dir" ? `${e.path}/` : e.path,
              icon: e.type === "dir" ? "▸" : "·",
            }))
          )
        )
        .catch(() => {
          // aborted by the next keystroke, or the folder went away: keep the old list
        });
    }, 80);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [fileQuery, folderPath]);

  function updateText(value: string, caret: number) {
    setTextValue(value);
    const next = menuFor(value, caret);
    // The model list was opened by a command, not by typing; typing leaves it.
    setMenu((prev) => (prev?.kind === "model" && !next ? prev : next));
    setMenuActive(0);
  }

  function pick(item: MenuItem) {
    if (!menu) return;
    if (menu.kind === "model") {
      onModelChange(item.key);
      setMenu(null);
      return;
    }
    if (menu.kind === "command") {
      setMenu(null);
      if (item.key.startsWith("skill:") || item.key.startsWith("custom:")) {
        // Leaves "/review " or "/pdf " in the box so optional args can be typed before Enter.
        setTextValue(`${item.label} `);
        requestAnimationFrame(() => textareaRef.current?.focus());
        return;
      }
      if (item.key === "compact") {
        setTextValue("/compact ");
        requestAnimationFrame(() => textareaRef.current?.focus());
        return;
      }
      setTextValue("");
      if (item.key === "new" || item.key === "clear") onNewChat();
      else if (item.key === "upload") fileInputRef.current?.click();
      else if (item.key === "trace") onOpenTrace();
      else if (item.key === "settings") onOpenSettings();
      else if (item.key === "files") onToggleFiles();
      else if (item.key === "help") setShowHelp(true);
      else if (item.key === "model") setMenu({ kind: "model", query: "", start: 0 });
      else if (
        item.key === "init" ||
        item.key === "memory" ||
        item.key === "doctor" ||
        item.key === "projects"
      ) {
        onSlashCommand?.(item.key);
      }
      return;
    }
    // A file: replace "@what-was-typed" with its path. A folder stays open,
    // listing what is inside it, the way Claude Code drills down.
    const el = textareaRef.current;
    const caret = el?.selectionStart ?? textValue.length;
    const isDir = item.label.endsWith("/");
    const inserted = isDir ? `@${item.label}` : `@${item.label} `;
    const value = textValue.slice(0, menu.start) + inserted + textValue.slice(caret);
    const at = menu.start + inserted.length;
    setTextValue(value);
    setMenu(isDir ? { kind: "file", query: item.label, start: menu.start } : null);
    setMenuActive(0);
    requestAnimationFrame(() => {
      el?.focus();
      el?.setSelectionRange(at, at);
    });
  }
  // Shown after the reasoning level is changed part-way through a chat.
  // OpenAI lists reasoning.effort among the settings that invalidate a
  // cached prefix, so the next message reprocesses the whole thread at the
  // uncached rate. Cleared once that message is sent.
  const [levelChanged, setLevelChanged] = useState(false);
  const started = useMemo(() => lines.some((l) => l.usage), [lines]);

  function handleLevelChange(next: string) {
    if (next !== level && started) setLevelChanged(true);
    onLevelChange(next);
  }
  // In Code mode, locked until a folder is open. In Chat mode, always ready.
  const locked = (!chatMode && !folderName) || readOnly;
  const settled = chatMode || folderReady;

  // Ctrl+U opens the file chooser, as in Claude.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "u" && !locked && !hidden) {
        e.preventDefault();
        fileInputRef.current?.click();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [locked, hidden]);

  // Follows the reply as it streams -- but only while you are at the
  // bottom. Scrolled up to read, you stay put and get a "Jump to latest".
  const stuckRef = useRef(true);
  const [showJump, setShowJump] = useState(false);
  const scrollToBottom = (smooth = false) => {
    const el = transcriptRef.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
  };
  const onTranscriptScroll = () => {
    const el = transcriptRef.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    stuckRef.current = atBottom;
    setShowJump(!atBottom);
  };
  // A different chat, or a message you just sent, always goes to the end.
  const lastYouId = useMemo(() => {
    for (let i = lines.length - 1; i >= 0; i--) {
      if (lines[i].who === "you") return lines[i].id;
    }
    return undefined;
  }, [lines]);
  useEffect(() => {
    stuckRef.current = true;
  }, [chatVersion, lastYouId]);
  useEffect(() => {
    if (stuckRef.current) scrollToBottom();
  }, [lines, chatVersion, lastYouId]);

  const items = useMemo(() => {
    const out: TranscriptItem[] = [];
    for (const line of lines) {
      const prev = out[out.length - 1];
      if (line.who === "bot" && prev?.kind === "answer") prev.lines.push(line);
      else if (line.who === "bot") out.push({ kind: "answer", lines: [line] });
      else out.push({ kind: "line", line });
    }
    return out;
  }, [lines]);

  // Esc stops a reply, as in Claude Code -- from anywhere on the page,
  // unless a menu, dialog, modal, drawer, or alternate view is open.
  useEffect(() => {
    if (!replying) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      if (hidden || overlayOpen || menu !== null || voiceSetupOpen) return;
      if (showHelp) {
        e.preventDefault();
        setShowHelp(false);
        return;
      }
      if (
        document.querySelector(
          '[role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"], [aria-modal="true"]'
        )
      ) {
        return;
      }
      onStop();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [replying, onStop, hidden, overlayOpen, menu, voiceSetupOpen, showHelp]);

  // Grows with the message, up to a cap, rather than a fixed one-line box.
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [textValue]);

  async function handleSend(useModel?: string) {
    let value = textValue.trim();
    if ((!value && !attachments.length) || locked || sending) return;
    const sendChatVersion = chatVersionRef.current;
    // "/pdf do X" runs the pdf skill, the way Claude Code runs a skill.
    const skill = /^\/([\w-]+)\s*([\s\S]*)$/.exec(value);
    if (skill && skillCommands.some((c) => c.label === `/${skill[1]}`)) {
      value = `Use the "${skill[1]}" skill for this. ${skill[2]}`.trim();
    }
    if (attachments.length) {
      const images = attachments.filter((a) => a.image);
      const docs = attachments.filter((a) => !a.image);
      if (images.length && !vision && !useModel) {
        // Offer the vision model chosen in Settings, else the first one there is.
        const preferred = await fetchSettings().then((s) => s.vision_model).catch(() => "");
        if (chatVersionRef.current !== sendChatVersion) return;
        const seeing = models.filter((m) => m.vision).map((m) => m.id);
        const offer = seeing.includes(preferred) ? preferred : seeing[0];
        if (!offer) {
          setAttachError(`${findLabel(models, model)?.name ?? model} can't see images, and no model that can is available. Load one in LM Studio (e.g. Gemma 4 E4B).`);
          return;
        }
        setVisionOffer(offer);
        return;
      }
      if (replying) {
        setAttachError("Wait for the reply to finish before sending attachments.");
        return;
      }
      setSending(true);
      try {
        // Upload documents to data/uploads/<thread_id>/ (works in Chat and Code mode
        // without touching the project repo). First upload allocates thread_id if new.
        let targetThreadId = threadId ?? undefined;
        const uploadedDocs: TurnAttachment[] = [];
        for (const d of docs) {
          const saved = await uploadThreadAttachment(d.file, targetThreadId);
          if (chatVersionRef.current !== sendChatVersion) return;
          targetThreadId = saved.thread_id;
          uploadedDocs.push({
            filename: saved.filename,
            name: saved.name,
            mime: saved.mime,
            kind: saved.kind,
            url: saved.url,
            path: saved.path,
          });
        }
        const imageData: ImageAttachment[] = await Promise.all(
          images.map(async (im) => ({ name: im.file.name || "image.png", mime: im.file.type, data: await readBase64(im.file) }))
        );
        if (chatVersionRef.current !== sendChatVersion) return;
        const docNotes = uploadedDocs
          .map((d) => (d.path ? `[attached file: ${d.name} (${d.path})]` : `[attached file: ${d.name}]`))
          .join("\n");
        const message = [value || (uploadedDocs.length ? "I've attached these files." : ""), docNotes].filter(Boolean).join("\n\n");
        setTextValue("");
        attachments.forEach((a) => a.url && URL.revokeObjectURL(a.url));
        setAttachments([]);
        setAttachError(null);
        setVisionOffer(null);
        onSendText(message, imageData, useModel, uploadedDocs, targetThreadId);
        setLevelChanged(false);
      } catch (e) {
        if (chatVersionRef.current !== sendChatVersion) return;
        setAttachError(e instanceof Error ? e.message : "Upload failed.");
      } finally {
        setSending(false);
      }
      return;
    }
    setTextValue("");
    // Mid-reply, a message waits its turn rather than being dropped -- or,
    // as when this button turned into Stop under the cursor, cutting the
    // reply short.
    if (replying) {
      queuedChatRef.current = chatVersion;
      setQueued(value);
      return;
    }
    onSendText(value);
    setLevelChanged(false);
  }

  // The queued message goes as soon as the reply in progress is over,
  // unless an approval is waiting or the user switched chats.
  useEffect(() => {
    if (replying || pendingApproval || queued === null) return;
    if (queuedChatRef.current !== chatVersion) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- drop stale queue from previous chat
      setQueued(null);
      return;
    }
    onSendText(queued);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the queue empties as it sends
    setQueued(null);
    setLevelChanged(false);
  }, [replying, pendingApproval, queued, chatVersion, onSendText]);

  // "Add file" mentions a file from the open folder: the agent reads files
  // in place, so there is nothing to upload -- an `@` opens the file picker.
  function mentionFile() {
    const el = textareaRef.current;
    const prefix = textValue && !textValue.endsWith(" ") ? `${textValue} @` : `${textValue}@`;
    updateText(prefix, prefix.length);
    requestAnimationFrame(() => {
      el?.focus();
      el?.setSelectionRange(prefix.length, prefix.length);
    });
  }

  return (
    <div className={`${hidden ? "hidden" : "flex"} h-dvh min-w-0 flex-1 flex-col`}>
      {/* topbar */}
      <div className="flex items-center justify-end gap-3 border-b border-border px-4 py-3 sm:px-6 sm:py-3.5">
        {onOpenSidebar && (
          <button
            type="button"
            onClick={onOpenSidebar}
            aria-label="Show chats"
            className="mr-auto -ml-1.5 flex h-8 w-8 items-center justify-center rounded-lg text-text-muted hover:bg-surface-sunken hover:text-text min-[901px]:hidden"
          >
            <MenuIcon className="h-5 w-5" />
          </button>
        )}
        {folderName && (
          <button
            type="button"
            onClick={onToggleFiles}
            aria-pressed={filesOpen}
            title={filesOpen ? "Hide the file panel" : "Browse this folder's files"}
            className={`rounded-full border px-2.5 py-1 text-[12.5px] font-medium ${
              filesOpen
                ? "border-text-muted text-text"
                : "border-border text-text-muted hover:border-text-muted hover:text-text"
            }`}
          >
            Files
          </button>
        )}
        {folderName && onOpenFeatures && (
          <button
            type="button"
            onClick={onOpenFeatures}
            title="Plans, their HLD/LLD docs, and what each one changed"
            className="rounded-full border border-border px-2.5 py-1 text-[12.5px] font-medium text-text-muted hover:border-text-muted hover:text-text"
          >
            Features
          </button>
        )}
        {chatMode && activeProjectName && onOpenProjects && (
          <button
            type="button"
            onClick={onOpenProjects}
            title="Active Chat Project — click to switch or edit"
            className="max-w-[180px] truncate rounded-full border border-accent/50 bg-accent/10 px-2.5 py-1 text-[12.5px] font-medium text-accent transition-colors hover:border-accent"
          >
            {activeProjectName}
          </button>
        )}
        {started && (
          <button
            type="button"
            onClick={onOpenTrace}
            title="See every step this chat took"
            className="rounded-full border border-border px-2.5 py-1 text-[12.5px] font-medium text-text-muted hover:border-text-muted hover:text-text"
          >
            Trace
          </button>
        )}
        {lineCountLabel && (
          <div className="flex items-center gap-1.5 rounded-full border border-border px-2.5 py-1 text-[12.5px] font-medium text-text-muted">
            <span className="font-mono text-[11px] text-text-faint">{lineCountLabel}</span>
          </div>
        )}
      </div>

      {/* transcript */}
      <div className="relative min-h-0 flex-1">
        <div className="chat-scroll h-full overflow-y-auto" ref={transcriptRef} onScroll={onTranscriptScroll}>
          <TranscriptList
            items={items}
            empty={lines.length === 0}
            settled={settled}
            locked={locked}
            chatMode={chatMode}
            replying={replying}
            readOnly={readOnly}
            activity={activity}
            onOpenFile={onOpenFile}
            folderPath={folderPath}
            onUndo={onUndo}
            onResend={onResend}
            onSwitchVersion={onSwitchVersion}
          />
        </div>
        {showJump && lines.length > 0 && (
          <button
            type="button"
            onClick={() => scrollToBottom(true)}
            className="absolute bottom-3 left-1/2 flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-border bg-bg px-3 py-1.5 text-[12.5px] font-medium text-text-muted shadow-[var(--shadow)] hover:text-text"
          >
            <ArrowDownIcon className="h-3.5 w-3.5" />
            Jump to latest
          </button>
        )}
      </div>

      {/* composer */}
      <div className="shrink-0 px-4 pt-2 pb-4 sm:px-6 sm:pb-5">
        {queued !== null && (
          <div className="mx-auto mb-2 flex max-w-[720px]">
            <span
              role="status"
              className="flex max-w-full items-center gap-1.5 rounded-full border border-border bg-surface-sunken px-3 py-1 text-[12px] text-text-muted"
            >
              <span className="shrink-0 text-text-faint">Queued:</span>
              <span className="min-w-0 truncate">{queued}</span>
              <button
                type="button"
                onClick={() => setQueued(null)}
                aria-label="Don't send the queued message"
                className="shrink-0 text-text-faint hover:text-danger"
              >
                ✕
              </button>
            </span>
          </div>
        )}
        {/* which folder this chat runs in -- required before you can chat at all.
            Clicking this opens the real native OS folder dialog (backend-driven,
            via POST /fs/pick) -- not a browser picker, which can't give a real path. */}
        {banner && <div className="mx-auto max-w-[720px]">{banner}</div>}
        {notice && <div className="mx-auto max-w-[720px]">{notice}</div>}
        {(!chatMode || configError) && (
          <div className="mx-auto mb-2 flex max-w-[720px] flex-wrap items-center gap-x-2 gap-y-1">
            {!chatMode && (
              <button
                type="button"
                onClick={onOpenFolder}
                disabled={folderPicking || readOnly}
                title={folderName ?? "Open a folder to start chatting"}
                className={`flex shrink-0 items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] font-medium transition-colors disabled:cursor-wait ${
                  locked && settled
                    ? "border-accent-tint bg-accent-tint text-accent hover:opacity-85"
                    : "border-border bg-surface-sunken text-text-muted hover:border-text-muted hover:text-text"
                }`}
              >
                <FolderIcon className="h-3.5 w-3.5" />
                {folderPicking ? "Waiting for folder…" : (folderName ?? (settled ? "Open folder" : "…"))}
              </button>
            )}
            {!chatMode && folderError && (
              <span role="alert" className="text-[12px] text-danger">
                {folderError}
              </span>
            )}
            {configError && (
              <span role="alert" className="text-[12px] text-danger">
                {configError}
              </span>
            )}
          </div>
        )}
        {sandboxWarning && (
          <div
            role="note"
            className="mx-auto mb-2 max-w-[720px] px-1 text-[12px] leading-snug text-amber-700 dark:text-amber-400/90"
          >
            {sandboxWarning}
          </div>
        )}
        {/* one rounded box: message at top, add/model/level along the bottom
            -- mic/dictation go in that same bottom-right row later */}
        {showHelp && (
          <div className="relative mx-auto mb-2 max-w-[720px] rounded-xl border border-border bg-surface-sunken px-4 py-3 text-[12.5px] text-text-muted">
            <button
              type="button"
              onClick={() => setShowHelp(false)}
              aria-label="Close help"
              className="absolute top-2 right-3 text-text-faint hover:text-text"
            >
              ✕
            </button>
            <div className="mb-1.5 font-medium text-text">In the message box</div>
            <div>
              <span className="font-mono text-text">@</span> — mention a file or folder. The agent gets its path,
              and a small file&apos;s contents too.
            </div>
            <div>
              <span className="font-mono text-text">/</span> — a command at the start:{" "}
              {availableCommands.map((c) => c.label).join(", ")}.
            </div>
            <div>
              <span className="font-mono text-text">Esc</span> stops a reply; typing while it runs queues your
              next message.
            </div>
          </div>
        )}
        <div
          className="relative mx-auto max-w-[720px] rounded-[26px] border border-border bg-surface-sunken px-4 pt-3.5 pb-2.5"
          onDragOver={(e) => {
            if (e.dataTransfer.types.includes("Files")) e.preventDefault();
          }}
          onDrop={(e) => {
            if (!e.dataTransfer.files.length || locked) return;
            e.preventDefault();
            addFiles(e.dataTransfer.files);
          }}
        >
          <input
            ref={fileInputRef}
            type="file"
            multiple
            hidden
            onChange={(e) => {
              if (e.target.files) addFiles(e.target.files);
              e.target.value = "";
            }}
          />
          {attachments.length > 0 && (
            <div className="mb-2 flex flex-wrap gap-2">
              {attachments.map((a) => (
                <div key={a.id} className="group relative flex items-center gap-2 rounded-lg border border-border bg-bg px-2 py-1.5 text-[12px] text-text-muted">
                  {a.url ? (
                    <img src={a.url} alt={a.file.name} className="h-10 w-10 rounded object-cover" />
                  ) : (
                    <span className="flex h-10 w-10 items-center justify-center rounded bg-surface-sunken text-[10px] uppercase text-text-faint">
                      {a.file.name.split(".").pop()?.slice(0, 4) || "file"}
                    </span>
                  )}
                  <span className="max-w-[140px] truncate">{a.file.name || "pasted image"}</span>
                  <button type="button" aria-label={`Remove ${a.file.name}`} onClick={() => removeAttachment(a.id)} className="text-text-faint hover:text-text">
                    ✕
                  </button>
                </div>
              ))}
            </div>
          )}
          {attachError && <div className="mb-2 text-[12px] text-danger">{attachError}</div>}
          {voiceMode.active && (
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-accent/30 bg-bg/80 px-3 py-1.5 text-[12px]">
              <div className="flex min-w-0 items-center gap-2">
                <span className="flex h-3 items-end gap-[2px]" aria-hidden="true">
                  {[0.4, 0.8, 1, 0.6].map((w, i) => {
                    const norm = Math.max(0, Math.min(1, (voiceMode.levelDb + 50) / 45));
                    return (
                      <span
                        key={i}
                        className="w-[2px] rounded-full bg-accent transition-all duration-75"
                        style={{ height: `${Math.max(3, Math.round(Math.min(1, norm * w + 0.15) * 12))}px` }}
                      />
                    );
                  })}
                </span>
                <span className="font-medium text-text">
                  {VOICE_STATE_LABELS[voiceMode.state]}
                  {voiceMode.state === "working" && activity ? ` (${activity})` : ""}
                </span>
                {voiceMode.liveText && (
                  <span className="truncate italic text-text-muted">{voiceMode.liveText}</span>
                )}
              </div>
              <div className="flex items-center gap-2">
                {voiceLatencyMs !== null && (
                  <span className="font-mono text-[10.5px] text-text-faint" title="Last turn to first audio">
                    {(voiceLatencyMs / 1000).toFixed(1)}s
                  </span>
                )}
                {pendingApproval && !replying && (
                  <span className="text-[11px] font-medium text-accent">
                    Needs your approval: {pendingApproval.tool}. Say yes or no.
                  </span>
                )}
                {queuedVoice && (
                  <span className="rounded bg-surface-sunken px-1.5 py-0.5 text-[11px] text-text-muted">
                    will send next: “{queuedVoice.text.length > 40 ? `${queuedVoice.text.slice(0, 40)}…` : queuedVoice.text}”
                  </span>
                )}
                {voiceMode.clipping && (
                  <span className="text-[11px] text-amber-600 dark:text-amber-400">
                    Your mic is very loud; lower input volume.
                  </span>
                )}
                <label className="flex cursor-pointer items-center gap-1.5 text-[11.5px] text-text-muted select-none">
                  <input
                    type="checkbox"
                    checked={speakReplies}
                    onChange={(e) => {
                      const next = e.target.checked;
                      setSpeakReplies(next);
                      if (!next) stopSpeaking();
                    }}
                    className="h-3.5 w-3.5 accent-accent"
                  />
                  <span>Speak replies</span>
                </label>
              </div>
            </div>
          )}
          {voiceMode.error && (
            <div
              role="alert"
              className="mb-2 flex items-center justify-between gap-2 rounded-lg border border-danger/30 bg-danger-tint px-3 py-2 text-[12px] text-danger"
            >
              <span>{voiceMode.error}</span>
              <button
                type="button"
                onClick={voiceMode.dismissError}
                aria-label="Dismiss voice mode error"
                className="text-danger/80 hover:text-danger"
              >
                ✕
              </button>
            </div>
          )}
          {voice.state === "recording" && voice.partialText && (
            <div className="mb-2 rounded-lg border border-border bg-bg/70 px-3 py-1.5 text-[12.5px] italic text-text-muted">
              {voice.partialText}
            </div>
          )}
          {voice.error && (
            <div
              role="alert"
              className="mb-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-danger/30 bg-danger-tint px-3 py-2 text-[12px] text-danger"
            >
              <span>{voice.error}</span>
              <div className="flex items-center gap-2">
                {voice.failedClip && (
                  <>
                    <button
                      type="button"
                      onClick={() => void voice.retry()}
                      className="rounded-md border border-danger/40 bg-bg px-2 py-0.5 text-[11.5px] font-medium text-text hover:border-text"
                    >
                      Retry
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        const clip = voice.failedClip;
                        if (clip) {
                          const file = new File([clip], `voice-${Date.now()}.wav`, { type: "audio/wav" });
                          addFiles([file]);
                        }
                        voice.dismissError();
                      }}
                      className="rounded-md border border-border bg-bg px-2 py-0.5 text-[11.5px] text-text-muted hover:text-text"
                    >
                      Attach clip
                    </button>
                  </>
                )}
                <button
                  type="button"
                  onClick={voice.dismissError}
                  aria-label="Dismiss voice error"
                  className="text-danger/80 hover:text-danger"
                >
                  ✕
                </button>
              </div>
            </div>
          )}
          {visionOffer && (
            <div className="mb-2 flex flex-wrap items-center gap-2 rounded-lg border border-border bg-bg px-3 py-2 text-[12.5px] text-text-muted">
              <span>
                <span className="text-text">{findLabel(models, model)?.name ?? model}</span> can&apos;t see images.
              </span>
              <button
                type="button"
                onClick={() => {
                  onModelChange(visionOffer);
                  void handleSend(visionOffer);
                }}
                className="rounded-md bg-text px-2.5 py-1 text-[12.5px] font-medium text-bg"
              >
                Use {findLabel(models, visionOffer)?.name ?? visionOffer} for this
              </button>
              <button
                type="button"
                onClick={() => {
                  setAttachments((prev) => {
                    prev.filter((a) => a.image).forEach((a) => a.url && URL.revokeObjectURL(a.url));
                    return prev.filter((a) => !a.image);
                  });
                  setVisionOffer(null);
                }}
                className="rounded-md border border-border px-2.5 py-1 hover:text-text"
              >
                Remove images
              </button>
            </div>
          )}
          {menu && (
            <ComposerMenu
              title={menu.kind === "file" ? "Files" : menu.kind === "model" ? "Model" : "Commands"}
              items={menuItems}
              active={Math.min(menuActive, Math.max(menuItems.length - 1, 0))}
              empty={menu.kind === "file" ? "No matching files." : "Nothing matches."}
              onPick={pick}
              onHover={setMenuActive}
            />
          )}
          <textarea
            ref={textareaRef}
            value={textValue}
            onPaste={(e) => {
              const files = Array.from(e.clipboardData.files);
              if (files.length) {
                e.preventDefault();
                addFiles(files);
              }
            }}
            onChange={(e) => updateText(e.target.value, e.target.selectionStart)}
            onKeyDown={(e) => {
              // Enter that confirms an IME composition (Japanese, Chinese,
              // Hindi input...) is not a send.
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (menu) {
                const count = menuItems.length;
                if (e.key === "ArrowDown" && count) {
                  e.preventDefault();
                  setMenuActive((i) => (i + 1) % count);
                  return;
                }
                if (e.key === "ArrowUp" && count) {
                  e.preventDefault();
                  setMenuActive((i) => (i - 1 + count) % count);
                  return;
                }
                if ((e.key === "Enter" && !e.shiftKey) || e.key === "Tab") {
                  if (count) {
                    e.preventDefault();
                    pick(menuItems[Math.min(menuActive, count - 1)]);
                    return;
                  }
                }
                if (e.key === "Escape") {
                  // Marks it handled, so the Esc-to-stop listener leaves the reply alone.
                  e.preventDefault();
                  setMenu(null);
                  return;
                }
              }
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void handleSend();
              }
            }}
            placeholder={
              !settled
                ? ""
                : readOnly
                  ? "Read-only: this chat's folder no longer exists."
                  : locked
                  ? "Open a folder to start chatting…"
                  : replying
                    ? "Replying… (type to queue a message, Esc to stop)"
                    : "Write a message…"
            }
            rows={1}
            disabled={locked}
            autoFocus
            className="block w-full resize-none bg-transparent text-[14.5px] leading-relaxed outline-none placeholder:text-text-faint disabled:cursor-not-allowed"
          />
          {levelChanged && (
            <div role="status" className="mt-2 text-[11.5px] text-text-faint">
              Changing the reasoning level resets the prompt cache — your next message reprocesses the
              whole conversation and costs more than usual.
            </div>
          )}
          <div className="mt-2 flex flex-wrap items-center justify-between gap-y-1.5">
            <PlusMenu
              onAddFile={mentionFile}
              onUpload={() => fileInputRef.current?.click()}
              disabled={locked}
              canMentionFiles={!chatMode}
            />
            <div className="flex flex-wrap items-center justify-end gap-1">
              <ModelPicker models={models} model={model} onModelChange={onModelChange} levels={levels} level={level} onLevelChange={handleLevelChange} />
              <PermissionPicker mode={permissionMode} onChange={onPermissionModeChange} chatOnly={chatMode && !desktopMode} />
              {!chatMode && (
                <SandboxPicker value={sandbox} available={sandboxAvailable} reason={sandboxReason} onChange={onSandboxChange} />
              )}
              <ContextMeter
                used={contextUsed}
                window={contextWindow}
                costUsd={chatCostUsd}
                costKnown={chatCostKnown}
                compactionUsd={chatCompactionUsd}
              />
              {voice.state === "recording" ? (
                <div className="ml-1 flex items-center gap-1.5 rounded-full border border-danger/40 bg-danger-tint px-2 py-0.5">
                  <span className="flex h-3 items-end gap-[2px]" aria-hidden="true">
                    {[0.35, 0.7, 1, 0.6].map((w, i) => (
                      <span
                        key={i}
                        className="w-[2px] rounded-full bg-danger transition-all duration-75"
                        style={{ height: `${Math.max(3, Math.round(Math.min(1, voice.level * w + 0.15) * 12))}px` }}
                      />
                    ))}
                  </span>
                  <span className="font-mono text-[11px] text-danger">
                    {Math.floor(voice.elapsedSec / 60)}:{String(voice.elapsedSec % 60).padStart(2, "0")}
                  </span>
                  <button
                    type="button"
                    onClick={voice.cancel}
                    aria-label="Cancel recording (Esc)"
                    title="Cancel (Esc)"
                    className="rounded-full px-1 text-[11px] text-text-muted hover:text-text"
                  >
                    ✕
                  </button>
                  <button
                    type="button"
                    onClick={() => void voice.stop()}
                    aria-label="Stop recording"
                    title="Stop recording"
                    className="flex h-5 w-5 items-center justify-center rounded-full bg-danger text-white"
                  >
                    <span className="block h-2 w-2 rounded-[1px] bg-white" />
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  onClick={() => void voice.start()}
                  disabled={locked || voice.state === "transcribing" || voice.state === "starting"}
                  aria-label={voice.state === "transcribing" ? "Transcribing voice" : "Voice input"}
                  title={voice.state === "transcribing" ? "Transcribing…" : "Voice input"}
                  className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-text-muted transition-colors hover:bg-border hover:text-text disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {voice.state === "transcribing" || voice.state === "starting" ? (
                    <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-text-muted border-t-transparent" />
                  ) : (
                    <MicIcon className="h-4 w-4" />
                  )}
                </button>
              )}
              <VoiceModeButton
                state={voiceMode.state}
                disabled={locked || voice.state === "recording" || voice.state === "transcribing"}
                onToggle={() => {
                  if (voiceMode.active) {
                    voiceMode.stop("user");
                  } else {
                    void fetchVoiceSettings()
                      .then((cfg) => {
                        setSpeakReplies(cfg.speak_replies ?? true);
                        return voiceMode.start({
                          model: cfg.live_model ?? undefined,
                          quant: cfg.live_quant ?? undefined,
                          wait: cfg.turn_wait,
                          idleMinutes: cfg.idle_minutes,
                        });
                      })
                      .catch(() => voiceMode.start());
                  }
                }}
              />
              {/* Stop only when there is nothing typed. With a message in
                  the box this stays Send (it queues), so clicking where
                  Send was a moment ago can't cut the reply short. */}
              {replying && !textValue.trim() ? (
                <button
                  type="button"
                  onClick={onStop}
                  disabled={stopping}
                  aria-label={stopping ? "Stopping" : "Stop (Esc)"}
                  title={stopping ? "Stopping…" : "Stop (Esc)"}
                  className="ml-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-text text-bg transition-opacity hover:opacity-85 disabled:cursor-wait disabled:opacity-40"
                >
                  <span className="block h-2.5 w-2.5 rounded-[2px] bg-bg" />
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => void handleSend()}
                  disabled={locked || sending}
                  aria-label="Send"
                  className="ml-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-text text-bg transition-opacity hover:opacity-85 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  ↑
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
      {voiceSetupOpen && (
        <VoiceSetup
          variant="modal"
          reason={voiceSetupReason}
          onClose={() => {
            setVoiceSetupOpen(false);
            setVoiceSetupReason(null);
          }}
        />
      )}
    </div>
  );
}

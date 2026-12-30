import { useCallback, useEffect, useRef, useState } from "react";
import { API_URL } from "@/lib/config";
import { stopChat, streamChat, type Approval, type PendingPlan, type Resume } from "@/lib/chatStream";
import { DEFAULT_PERMISSION_MODE, type PermissionMode, type SandboxSetting } from "@/lib/modes";
import { toolPath, WRITING_TOOLS } from "@/lib/files";
import type { StoredTurn } from "@/lib/sessions";
import { latencyOf, type TranscriptLine, type TurnAttachment, type Usage } from "@/lib/types";
import type { ImageAttachment } from "@/lib/chatStream";

// What the status line says while a call is still being written.
const VERBS: Record<string, string> = { write_file: "Writing", edit_file: "Editing", read_file: "Reading" };

/** 4300 -> "4.2 KB". */
const formatSize = (chars: number) => (chars < 1024 ? `${chars} B` : `${(chars / 1024).toFixed(1)} KB`);

let lineIdSeq = 0;
const nextLineId = () => `line-${++lineIdSeq}`;

interface SendOptions {
  folder?: string | null;
  reasoningEffort?: string;
  model?: string | null;
  /** Answer the approval the last reply paused at, instead of sending text. */
  resume?: Resume;
  /** Images to send with the message (vision models only). */
  images?: ImageAttachment[];
  /** Uploaded document attachments saved in data/uploads/<thread_id>/. */
  attachments?: TurnAttachment[];
  /** Thread ID allocated during pre-upload for a new chat. */
  threadIdOverride?: string;
  permissionMode?: PermissionMode;
  /** The chat's sandbox switch; null/undefined keeps the chat's saved one. */
  sandbox?: SandboxSetting | null;
  /** A new version of this earlier message of yours (Edit or Retry): the
   * transcript drops it and everything after, and the reply starts again. */
  editOf?: number;
  /** General Chat mode (no project folder required). */
  chatMode?: boolean;
  /** Desktop mode: chat mode, set up to use the apps on this computer. */
  desktopMode?: boolean;
  /** Untrusted folder: skip repo AGENTS.md, enforce Manual + sandbox on. */
  restricted?: boolean;
  /** Optional Chat Mode project id. */
  projectId?: string | null;
  /** True when this turn came from hands-free voice mode. */
  voice?: boolean;
  /** Optional client-measured voice turn timings. */
  voiceTiming?: { speech_end_to_send_ms?: number };
}

/**
 * Chat state backed by the real backend (POST /chat/stream, server-sent
 * events). `thread_id` is the session id -- reusing it across messages is
 * what gives a chat real memory (see the backend design discussion); a new
 * chat just stops reusing the old one. `historyVersion` bumps whenever a
 * session is created or titled, so the sidebar knows to refetch its list.
 */
export function useChatSession() {
  const [lines, setLines] = useState<TranscriptLine[]>([]);
  const [lineCountLabel, setLineCountLabel] = useState("");
  const [replying, setReplying] = useState(false);
  // Stop was pressed and the server is winding the reply down.
  const [stopping, setStopping] = useState(false);
  const [activity, setActivity] = useState<string | null>(null); // what it's doing right now
  // Call ids in the order they were announced, so a result can be matched
  // back to its row. Reset per turn.
  const liveIds = useRef<string[]>([]);
  const liveTools = useRef<Map<string, string>>(new Map());
  const livePending = useRef<Set<string>>(new Set());
  // Bumps whenever a tool that can change files finishes, so the file panel
  // knows to reload what it shows.
  const [filesVersion, setFilesVersion] = useState(0);
  const [historyVersion, setHistoryVersion] = useState(0);
  // Goes up once per reply, when the server has taken the message.
  const [replyVersion, setReplyVersion] = useState(0);
  const [threadId, setThreadIdState] = useState<string | null>(null);
  // Set when the server refuses because this chat's folder is gone.
  const [folderMissing, setFolderMissing] = useState(false);
  // A tool call the last reply paused at, waiting for the user's answer.
  const [pendingApproval, setPendingApproval] = useState<Approval | null>(null);
  // A plan from plan mode waiting for Build it / Keep planning.
  const [pendingPlan, setPendingPlan] = useState<PendingPlan | null>(null);
  // Bumped when a different chat is shown, so per-chat UI state can reset.
  const [chatVersion, setChatVersion] = useState(0);
  // The text of a message the server refused, for the composer to take back.
  const [refusedDraft, setRefusedDraft] = useState<string | null>(null);
  const threadIdRef = useRef<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  // Set while switching chats so a queued-message effect flushing in the same
  // commit cannot send the previous chat's queued message into the new chat.
  const switchingChatRef = useRef(false);
  // Set when a turn pauses for approval so a queued-message effect flushing as
  // `replying` turns false cannot auto-send a normal message (which rejects it).
  const approvalPauseGuardRef = useRef(false);

  useEffect(() => {
    switchingChatRef.current = false;
  }, [chatVersion]);

  useEffect(() => {
    if (!replying) {
      approvalPauseGuardRef.current = false;
    }
  }, [replying, pendingApproval]);

  const setThreadId = useCallback((id: string | null) => {
    threadIdRef.current = id;
    setThreadIdState(id);
  }, []);

  const addLine = useCallback((who: TranscriptLine["who"], text: string, usage?: Usage, id = nextLineId()) => {
    setLines((prev) => {
      const next = [...prev, { id, who, text, usage }];
      const turns = next.filter((l) => l.who === "you" || l.who === "bot").length;
      setLineCountLabel(turns ? `${turns}${turns === 1 ? " message" : " messages"}` : "");
      return next;
    });
  }, []);

  // Replace one transcript line in place (the streaming bot reply).
  const patchLine = useCallback((id: string, patch: (line: TranscriptLine) => TranscriptLine) => {
    setLines((prev) => prev.map((l) => (l.id === id ? patch(l) : l)));
  }, []);

  const sendText = useCallback(
    (text: string, options: SendOptions = {}) => {
      const value = text.trim();
      const images = options.images ?? [];
      if ((!value && !images.length && !options.attachments?.length && !options.resume) || abortRef.current) return;
      if (switchingChatRef.current) return;
      if (approvalPauseGuardRef.current && !options.resume) {
        if (value) setRefusedDraft(value);
        return;
      }
      approvalPauseGuardRef.current = false;
      setPendingApproval(null);
      setPendingPlan(null);
      // The lines an edit takes off the end, kept until the server accepts
      // the edit (its `turn` event): refused, they go back, since the
      // conversation on the server never changed.
      let removed: TranscriptLine[] = [];
      let accepted = false;
      if (options.editOf != null) {
        const editOf = options.editOf;
        setLines((prev) => {
          const at = prev.findIndex((l) => l.who === "you" && l.turnId === editOf);
          if (at < 0) return prev;
          removed = prev.slice(at);
          return prev.slice(0, at);
        });
      }

      const youId = nextLineId();
      // A plan answer is the user's turn too: show it as one.
      const planLine =
        options.resume?.plan === "approve_auto"
          ? "Build it (Auto)"
          : options.resume?.plan === "approve_manual"
            ? "Build it (ask each step)"
            : options.resume?.plan === "revise"
              ? `Keep planning: ${options.resume.feedback ?? ""}`.trim()
              : "";
      if (planLine) addLine("you", planLine, undefined, youId);
      const attachments = options.attachments ?? [];
      if (value || images.length || attachments.length) {
        addLine("you", value, undefined, youId);
        if (images.length || attachments.length) {
          const urls = images.map((im) => `data:${im.mime};base64,${im.data}`);
          const docAtts = attachments.filter((a) => a.kind !== "image");
          setLines((prev) =>
            prev.map((l) =>
              l.id === youId
                ? {
                    ...l,
                    ...(urls.length ? { images: urls } : {}),
                    ...(docAtts.length ? { attachments: docAtts } : {}),
                  }
                : l,
            ),
          );
        }
      }
      const botId = nextLineId();
      // Set by `done` or `error`. A stream that ends with neither lost its
      // connection mid-reply (server restart, network drop).
      let ended = false;
      setLines((prev) => [...prev, { id: botId, who: "bot", text: "" }]);

      liveIds.current = [];
      liveTools.current.clear();
      livePending.current.clear();

      let liveRound = 0;
      let newRoundPending = false;

      /** Adds the call's row, or updates it if it is already shown -- by
       * call id, since progress reports arrive before the call is whole. */
      const upsertCall = (id: string, tool: string, args: Record<string, unknown>, chars?: number) => {
        const index = liveIds.current.indexOf(id);
        if (index < 0) {
          if (newRoundPending) {
            liveRound += 1;
            newRoundPending = false;
          }
          liveIds.current.push(id);
          liveTools.current.set(id, tool);
        }
        const callRound = liveRound;
        livePending.current.add(id);
        patchLine(botId, (l) => {
          const calls = l.liveCalls ?? [];
          const call = { name: tool, args, pending: true, progress_chars: chars, round: callRound };
          return index < 0
            ? { ...l, liveCalls: [...calls, call] }
            : { ...l, liveCalls: calls.map((c, i) => (i === index ? { ...c, ...call, round: c.round ?? callRound } : c)) };
        });
      };
      const controller = new AbortController();
      abortRef.current = controller;
      setReplying(true);
      let afterTools = false; // tool calls ran since the last text
      let begun = false;
      const begin = () => {
        if (!begun) setReplyVersion((v) => v + 1);
        begun = true;
      };
      const finished = () => {
        if (abortRef.current !== controller) return;
        abortRef.current = null;
        setReplying(false);
        setStopping(false);
        setActivity(null);
      };

      streamChat(
        {
          message: value,
          thread_id: threadIdRef.current ?? options.threadIdOverride ?? null,
          folder: options.folder ?? null,
          reasoning_effort: options.reasoningEffort ?? "",
          model: options.model ?? null,
          ...(options.resume ? { resume: options.resume } : {}),
          ...(options.editOf != null ? { edit_of: options.editOf } : {}),
          ...(options.chatMode ? { chat_mode: true } : {}),
          ...(options.desktopMode ? { desktop_mode: true } : {}),
          ...(options.restricted ? { restricted: true } : {}),
          ...(options.projectId ? { project_id: options.projectId } : {}),
          ...(options.voice ? { voice: true } : {}),
          ...(options.voiceTiming ? { voice_timing: options.voiceTiming } : {}),
          ...(images.length ? { images } : {}),
          ...(attachments.length ? { attachments } : {}),
          permission_mode: options.permissionMode ?? DEFAULT_PERMISSION_MODE,
          ...(options.sandbox ? { sandbox_level: options.sandbox } : {}),
        },
        {
          onSession: (id) => {
            if (threadIdRef.current !== id) {
              setThreadId(id);
              setHistoryVersion((v) => v + 1); // a new session now exists
            }
          },
          onTurn: (id, versions, serverCanEdit) => {
            accepted = true;
            begin();
            // The server says whether an edit will work (a plan answer, a
            // message with images, or a new chat's first message whose reply
            // never ran can't be sent again). Older servers don't say.
            const canEdit = serverCanEdit ?? (!planLine && !images.length);
            patchLine(youId, (l) => ({ ...l, turnId: id, versions, canEdit, createdAt: l.createdAt ?? new Date().toISOString() }));
          },
          onToken: (piece) => {
            begin();
            if (newRoundPending) {
              liveRound += 1;
              newRoundPending = false;
            }
            setActivity(null); // text arriving means the tool work is done
            // A step's text after tool calls starts its own paragraph,
            // instead of running on from the last step ("now.I need").
            const gap = afterTools ? "\n\n" : "";
            afterTools = false;
            patchLine(botId, (l) => ({ ...l, text: l.text && gap && !l.text.endsWith("\n\n") ? l.text + gap + piece : l.text + piece }));
          },
          onReasoning: (piece) => {
            begin();
            setActivity(null); // generating thinking, not running a tool
            if (newRoundPending) {
              liveRound += 1;
              newRoundPending = false;
            }
            const r = liveRound;
            patchLine(botId, (l) => {
              const rounds = [...(l.liveThinkingRounds ?? [])];
              while (rounds.length <= r) rounds.push("");
              rounds[r] += piece;
              return { ...l, liveThinkingRounds: rounds };
            });
          },
          onActivityProgress: (id, tool, realPath, chars) => {
            const size = formatSize(chars);
            const path = realPath && toolPath(realPath, options.folder);
            setActivity(path ? `${VERBS[tool] ?? tool} ${path}… ${size}` : `${tool}… ${size}`);
            // The row appears now, while the model is still writing the
            // call; `onActivity` fills in its finished arguments.
            upsertCall(id, tool, { ...(path ? { file_path: path } : {}) }, chars);
          },
          onActivity: (id, tool, args) => {
            begin();
            afterTools = true;
            // Show the most telling argument (a path, a query) rather than
            // the whole blob -- this is a one-line status, not a trace.
            const detail = args.file_path ?? args.path ?? args.query ?? args.command ?? "";
            setActivity(detail ? `${tool} ${String(detail)}` : tool);
            // And add it to the reply's own list, so the activity trail
            // builds up as the turn runs rather than appearing at the end.
            upsertCall(id, tool, args);
          },
          onActivityResult: (id, result) => {
            const index = liveIds.current.indexOf(id);
            if (index < 0) return;
            newRoundPending = true;
            livePending.current.delete(id);
            if (livePending.current.size === 0) setActivity(null);
            if (WRITING_TOOLS.has(liveTools.current.get(id) ?? "")) setFilesVersion((v) => v + 1);
            patchLine(botId, (l) => ({
              ...l,
              liveCalls: (l.liveCalls ?? []).map((c, i) =>
                i === index ? { ...c, result, pending: false } : c
              ),
            }));
          },
          onDone: (d) => {
            ended = true;
            // The calls the reply paused at have no result yet: mark them,
            // so the trail doesn't say they ran.
            const calls = d.approval
              ? d.tool_calls.map((c) => (c.result == null && c.name === d.approval!.tool ? { ...c, awaiting: true } : c))
              : d.tool_calls;
            const usage: Usage = {
              ...d.usage,
              model: d.model,
              finish_reason: d.finish_reason,
              reasoning_effort: d.reasoning_effort,
              tool_calls: calls,
            };
            patchLine(botId, (l) => ({ ...l, text: d.text, usage, latency: latencyOf(d.usage) }));
            approvalPauseGuardRef.current = Boolean(d.approval);
            setPendingApproval(d.approval ?? null);
            setPendingPlan(d.plan ?? null);
            finished(); // what follows is only the chat's name
          },
          onTitle: (_title, titleUsage) => {
            setHistoryVersion((v) => v + 1); // the sidebar's row label just changed
            // Titling is its own billed request, made after `done`. The
            // backend re-states the turn's totals with it folded in, so the
            // figure on screen matches what was stored.
            if (titleUsage) {
              patchLine(botId, (l) => ({ ...l, usage: { ...l.usage, ...titleUsage } }));
            }
          },
          onError: (message, code) => {
            ended = true;
            if (code === "folder_missing") {
              // Not a failed reply: the chat becomes read-only and the
              // notice above the composer explains it.
              // Nothing was sent or stored, so take the message back out of
              // the transcript and hand its text back to the composer.
              setLines((prev) => [...prev.filter((l) => l.id !== botId && l.id !== youId), ...(accepted ? [] : removed)]);
              setRefusedDraft(value);
              setFolderMissing(true);
              return;
            }
            if (!accepted && removed.length) {
              // An edit the server refused: put the conversation back as it was.
              setLines((prev) => [...prev.filter((l) => l.id !== botId && l.id !== youId), ...removed]);
              addLine("error", message);
              return;
            }
            // Drop the empty bubble if nothing had arrived; keep partial text if it had.
            setLines((prev) => prev.filter((l) => l.id !== botId || l.text !== ""));
            addLine("error", message);
          },
        },
        controller.signal
      )
        .then(() => {
          if (ended || controller.signal.aborted) return;
          setLines((prev) => prev.filter((l) => l.id !== botId || l.text !== ""));
          addLine(
            "error",
            "The connection dropped before the reply finished. It may still have been saved: reopen the chat to check."
          );
        })
        .catch((e: unknown) => {
          if (ended || (e as Error).name === "AbortError") return; // a new chat started mid-reply
          if (!accepted && removed.length) {
            // The edit never reached the server: the old messages still stand.
            setLines((prev) => [...prev.filter((l) => l.id !== botId && l.id !== youId), ...removed]);
          } else setLines((prev) => prev.filter((l) => l.id !== botId || l.text !== ""));
          addLine("error", `Connection problem: ${(e as Error).message}`);
        })
        .finally(finished);
    },
    [addLine, patchLine, setThreadId]
  );

  /** Stops the reply in progress. What it has written so far is kept, in
   * the transcript and in the conversation the model sees next time. */
  const stop = useCallback(() => {
    if (!abortRef.current) return;
    setStopping(true);
    const id = threadIdRef.current;
    if (!id) {
      abortRef.current.abort();
      return;
    }
    stopChat(id).catch(() => {
      // Can't reach the server to ask: drop the connection instead, which
      // the server also treats as a stop.
      abortRef.current?.abort();
    });
  }, []);

  const newChat = useCallback(() => {
    switchingChatRef.current = true;
    approvalPauseGuardRef.current = false;
    abortRef.current?.abort();
    abortRef.current = null;
    setThreadId(null);
    setLines([]);
    setLineCountLabel("");
    setReplying(false);
    setStopping(false);
    setActivity(null);
    setRefusedDraft(null);
    setFolderMissing(false);
    setPendingApproval(null);
    setPendingPlan(null);
    setChatVersion((v) => v + 1);
  }, [setThreadId]);

  /** Loads a past session's stored turns into the transcript, and makes
   * new messages continue that same thread. */
  const loadHistory = useCallback(
    (id: string, turns: StoredTurn[], pending: Approval | null = null, plan: PendingPlan | null = null, again = false) => {
      // Clicking the chat that is already active while a reply is streaming
      // must be a no-op so we don't abort the running reply.
      if (id === threadIdRef.current && abortRef.current !== null) return;
      // `again`: the chat on show, gone on elsewhere. What is typed or
      // attached here stays.
      if (again && id !== threadIdRef.current) return;
      if (!again) switchingChatRef.current = true;
      approvalPauseGuardRef.current = false;
      abortRef.current?.abort();
      abortRef.current = null;
      setReplying(false);
      setStopping(false);
      setActivity(null);
      setRefusedDraft(null);
      setFolderMissing(false);
      setPendingApproval(pending); // the card comes back after a reload
      setPendingPlan(plan);
      if (!again) setChatVersion((v) => v + 1);
      setThreadId(id);
      // Chats saved before plan answers were stored: a reply that follows a
      // plan directly was the build the user approved -- say so between them.
      const shown: StoredTurn[] = [];
      turns.forEach((turn, i) => {
        const prev = turns[i - 1];
        if (turn.role !== "user" && prev && prev.role !== "user" && prev.finish_reason === "plan") {
          shown.push({ ...prev, role: "user", text: "Plan approved: build it", usage: null, tool_calls: null } as StoredTurn);
        }
        shown.push(turn);
      });
      setLines(
        shown.map((turn): TranscriptLine => {
          // A reply that failed before writing anything is stored so the
          // branch moves on past it; show it as the error it was, not as an
          // empty bubble.
          const failed = turn.role !== "user" && turn.finish_reason === "error" && !turn.text.trim();
          const storedAtts = turn.attachments ?? [];
          const storedImages = storedAtts
            .filter((a) => a.kind === "image")
            .map((a) => `${API_URL}${a.url}`);
          const storedFiles = storedAtts.filter((a) => a.kind !== "image");
          return failed
            ? { id: nextLineId(), who: "error", text: "This reply failed before it finished." }
            : {
          id: nextLineId(),
          who: turn.role === "user" ? "you" : "bot",
          text: turn.text,
          ...(storedImages.length ? { images: storedImages } : {}),
          ...(storedFiles.length ? { attachments: storedFiles } : {}),
          usage: turn.usage
            ? {
                ...turn.usage,
                model: turn.model,
                finish_reason: turn.finish_reason,
                reasoning_effort: turn.reasoning_effort ?? undefined,
                // The API returns these beside `usage`, not inside it; the
                // trace view reads them off usage, so fold them in here.
                // A turn that paused for approval never ran the calls it
                // has no result for -- they were asked, as onDone marks them.
                tool_calls:
                  turn.finish_reason === "approval"
                    ? turn.tool_calls?.map((c) => (c.result == null ? { ...c, awaiting: true } : c))
                    : (turn.tool_calls ?? undefined),
              }
            : undefined,
          latency: latencyOf(turn.usage),
          ...(turn.role === "user"
            ? { turnId: turn.id, versions: turn.versions, canEdit: turn.can_edit, createdAt: turn.created_at }
            : {}),
              };
        })
      );
      const count = turns.filter((t) => t.role === "user" || t.role === "assistant").length;
      setLineCountLabel(count ? `${count}${count === 1 ? " message" : " messages"}` : "");
    },
    [setThreadId]
  );

  const clearFolderMissing = useCallback(() => setFolderMissing(false), []);
  /** A note in the transcript from the app itself, e.g. "Changes undone." */
  const addNotice = useCallback((text: string, kind: "system" | "error" = "system") => {
    addLine(kind, text);
    if (kind === "system") setFilesVersion((v) => v + 1); // files may have changed
  }, [addLine]);
  const takeRefusedDraft = useCallback(() => setRefusedDraft(null), []);

  return {
    addNotice,
    pendingApproval,
    pendingPlan,
    chatVersion,
    replyVersion,
    folderMissing,
    clearFolderMissing,
    refusedDraft,
    takeRefusedDraft,
    lines,
    lineCountLabel,
    replying,
    stopping,
    activity,
    threadId,
    historyVersion,
    filesVersion,
    sendText,
    stop,
    newChat,
    loadHistory,
  };
}

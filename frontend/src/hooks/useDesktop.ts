import { useCallback, useEffect, useRef, useState } from "react";
import { fetchBubble, hideBubble, startBubble, type BubbleState } from "@/lib/bubble";
import type { PermissionMode } from "@/lib/modes";
import { fetchChatState } from "@/lib/sessions";
import { fetchSettings, fetchTools } from "@/lib/tools";

const POLL_MS = 3000;
/** Long enough that a reload, or a click in the address bar, isn't leaving. */
const LEFT_MS = 1000;

interface DesktopOptions {
  /** Desktop mode is on show. */
  active: boolean;
  model: string | null;
  permissionMode: PermissionMode;
  threadId: string | null;
  replying: boolean;
  /** Goes up when a reply asked for here has begun. */
  replyVersion: number;
  /** The open chat went on in the bubble: load it again. */
  onChatChanged: (threadId: string, running: boolean) => void;
  /** The user is back on this page. */
  onReturn: () => void;
}

export interface DesktopState {
  /** Desktop control's switch; null = not known yet. */
  on: boolean | null;
  /** The connector's own status. */
  status: string;
  bubble: BubbleState | null;
  /** Why the bubble didn't open. */
  error: string | null;
  /** pos is answering in this chat, asked from the bubble. */
  elsewhere: boolean;
  refresh: () => Promise<void>;
}

const away = () => document.hidden || !document.hasFocus();

/** Desktop mode's state, and its bubble: it opens by itself when the user
 * leaves the page or gives pos a task, and what is done there shows here.
 * It hides again when the user is back on the page (once a reply it shows
 * has ended) and when they leave desktop mode. */
export function useDesktop(options: DesktopOptions): DesktopState {
  const { active, threadId, replying, replyVersion } = options;
  const [on, setOn] = useState<boolean | null>(null);
  const [status, setStatus] = useState("");
  const [bubble, setBubble] = useState<BubbleState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [elsewhere, setElsewhere] = useState(false);

  const latest = useRef(options);
  const ready = useRef(false);
  useEffect(() => {
    latest.current = options;
    ready.current = active && on === true && status === "running" && bubble !== null && !bubble.unavailable;
  });

  const refresh = useCallback(async () => {
    try {
      const [settings, tools, state] = await Promise.all([fetchSettings(), fetchTools(), fetchBubble()]);
      setOn(settings.desktop_control);
      setStatus(tools.mcp?.desktop ?? "");
      setBubble(state);
    } catch {
      // pos is restarting or gone: keep what is shown, the next check may work
    }
  }, []);

  const open = useCallback(async (working: boolean) => {
    const { model, permissionMode, threadId } = latest.current;
    try {
      await startBubble(model, permissionMode, threadId, working);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "The bubble didn't open.");
    }
  }, []);

  // What this page shows of the open chat, as the server names it.
  const seen = useRef<string | null>(null);
  /** Whether pos is answering in the open chat from the bubble; null = not known. */
  const check = useCallback(async (): Promise<boolean | null> => {
    const { active, threadId, replying } = latest.current;
    if (!active || !threadId || replying) return null;
    const state = await fetchChatState(threadId).catch(() => null);
    if (!state || latest.current.threadId !== threadId || latest.current.replying) return null;
    setElsewhere(state.running);
    const now = `${state.head}:${state.running}`;
    if (seen.current !== null && seen.current !== now) latest.current.onChatChanged(threadId, state.running);
    seen.current = now;
    return state.running;
  }, []);

  // The user is on the page, which shows the chat itself: the bubble would
  // only cover it. Not while it shows a reply; that one hides it when it ends.
  // Hidden, not closed: it opens again the next time the user leaves.
  const hideIfIdle = useCallback(async () => {
    if (away() || !latest.current.active || latest.current.replying) return;
    const answering = await check();
    if (answering || away() || !latest.current.active || latest.current.replying) return;
    const state = await fetchBubble().catch(() => null);
    if (state?.running && !away()) await hideBubble().catch(() => {});
  }, [check]);

  // The page is up to date when a chat is opened and when its own reply ends.
  useEffect(() => {
    seen.current = null;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- another chat, or this page is answering
    setElsewhere(false);
    void check();
  }, [active, threadId, replying, check]);

  // Out of desktop mode, the bubble has no business on screen.
  const wasActive = useRef(active);
  useEffect(() => {
    if (wasActive.current && !active) void hideBubble().catch(() => {});
    wasActive.current = active;
  }, [active]);

  // A reply the bubble was showing has ended (the page's own, or one asked
  // there) while the user is on the page.
  const busy = replying || elsewhere;
  const lastBusy = useRef({ busy, threadId });
  useEffect(() => {
    const before = lastBusy.current;
    lastBusy.current = { busy, threadId };
    if (before.busy && !busy && before.threadId === threadId) void hideIfIdle();
  }, [busy, threadId, hideIfIdle]);

  useEffect(() => {
    if (!active) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sets state only once the answers arrive
    void refresh();
    // Opened on the page (or switched to desktop mode) with the bubble up.
    void hideIfIdle();
    const timer = setInterval(() => {
      if (document.hidden) return;
      void refresh();
      void check();
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [active, refresh, check, hideIfIdle]);

  useEffect(() => {
    if (!active) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const leave = async () => {
      if (!away() || !ready.current) return;
      const state = await fetchBubble().catch(() => null);
      // Closed with its ×, it stays closed until the next task.
      if (state && !state.running && !state.closed && !state.unavailable && away()) await open(latest.current.replying);
    };
    const changed = () => {
      clearTimeout(timer);
      if (away()) {
        timer = setTimeout(() => void leave(), LEFT_MS);
      } else {
        void refresh();
        void hideIfIdle();
        latest.current.onReturn();
      }
    };
    window.addEventListener("blur", changed);
    window.addEventListener("focus", changed);
    document.addEventListener("visibilitychange", changed);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("blur", changed);
      window.removeEventListener("focus", changed);
      document.removeEventListener("visibilitychange", changed);
    };
  }, [active, open, refresh, hideIfIdle]);

  // A task given here: the bubble shows it being done, over the app it is done in.
  const opened = useRef(replyVersion);
  useEffect(() => {
    if (opened.current === replyVersion) return;
    opened.current = replyVersion;
    if (ready.current) void open(true);
  }, [replyVersion, open]);

  return { on, status, bubble, error, elsewhere, refresh };
}

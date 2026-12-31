import { useCallback, useEffect, useRef, useState } from "react";
import { fetchBubble, startBubble, type BubbleState } from "@/lib/bubble";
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
 * leaves the page or gives pos a task, and what is done there shows here. */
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
  const check = useCallback(async () => {
    const { active, threadId, replying } = latest.current;
    if (!active || !threadId || replying) return;
    const state = await fetchChatState(threadId).catch(() => null);
    if (!state || latest.current.threadId !== threadId || latest.current.replying) return;
    setElsewhere(state.running);
    const now = `${state.head}:${state.running}`;
    if (seen.current !== null && seen.current !== now) latest.current.onChatChanged(threadId, state.running);
    seen.current = now;
  }, []);

  // The page is up to date when a chat is opened and when its own reply ends.
  useEffect(() => {
    seen.current = null;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- another chat, or this page is answering
    setElsewhere(false);
    void check();
  }, [active, threadId, replying, check]);

  useEffect(() => {
    if (!active) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sets state only once the answers arrive
    void refresh();
    const timer = setInterval(() => {
      if (document.hidden) return;
      void refresh();
      void check();
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [active, refresh, check]);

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
        void check();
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
  }, [active, open, refresh, check]);

  // A task given here: the bubble shows it being done, over the app it is done in.
  const opened = useRef(replyVersion);
  useEffect(() => {
    if (opened.current === replyVersion) return;
    opened.current = replyVersion;
    if (ready.current) void open(true);
  }, [replyVersion, open]);

  return { on, status, bubble, error, elsewhere, refresh };
}

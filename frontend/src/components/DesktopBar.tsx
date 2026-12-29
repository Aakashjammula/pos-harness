import { useCallback, useEffect, useState } from "react";
import { fetchBubble, startBubble, stopBubble, type BubbleState } from "@/lib/bubble";
import { fetchSettings, fetchTools, saveSettings } from "@/lib/tools";
import type { PermissionMode } from "@/lib/modes";

const POLL_MS = 3000;

const button = "shrink-0 rounded-lg px-3 py-1.5 text-[12.5px] font-medium disabled:opacity-50";

interface DesktopBarProps {
  model: string | null;
  permissionMode: PermissionMode;
  threadId?: string | null;
  /** Desktop control was switched on here. */
  onSettingsChanged: () => void;
}

/** Desktop mode's line above the composer: what is missing before pos can
 * use this computer's apps, and the button for the floating bubble. */
export function DesktopBar({ model, permissionMode, threadId, onSettingsChanged }: DesktopBarProps) {
  const [on, setOn] = useState<boolean | null>(null); // null = not known yet
  const [status, setStatus] = useState("");
  const [bubble, setBubble] = useState<BubbleState | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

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

  // The connector starts in the background, and the bubble has its own close button.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sets state only once the answers arrive
    void refresh();
    const timer = setInterval(() => {
      if (!document.hidden) void refresh();
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [refresh]);

  const run = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await work();
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "That didn't work.");
    } finally {
      setBusy(false);
    }
  };

  if (on === null) return null;
  const cantRun = status.startsWith("not configured") ? status.replace(/^not configured: /, "") : null;

  let text: string;
  if (cantRun) text = `Desktop control can't run here: ${cantRun}.`;
  else if (!on)
    text =
      "Desktop control is off. Switched on, pos can read and use the apps open on this computer. It asks before risky actions, and what it reads goes to your model.";
  else if (status.startsWith("failed")) text = `Desktop control isn't working (${status}).`;
  else if (status !== "running") text = "Desktop control is starting…";
  else if (bubble?.unavailable) text = `Desktop control is on. No bubble here: ${bubble.unavailable}.`;
  else text = "Desktop control is on. The bubble floats over your other apps, so you can leave this page.";

  return (
    <div className="mb-2 rounded-xl border border-border bg-surface-sunken px-3 py-2">
      <div className="flex items-center gap-3">
        <p className="m-0 flex-1 text-[12.5px] leading-[1.5] text-text-muted">{text}</p>
        {!cantRun && !on && (
          <button
            type="button"
            disabled={busy}
            onClick={() =>
              run(async () => {
                await saveSettings({ desktop_control: true });
                onSettingsChanged();
              })
            }
            className={`${button} bg-accent text-white hover:opacity-90`}
          >
            Switch on
          </button>
        )}
        {!cantRun && on && bubble && !bubble.unavailable && (
          <button
            type="button"
            disabled={busy}
            onClick={() => run(() => (bubble.running ? stopBubble() : startBubble(model, permissionMode, threadId)))}
            className={`${button} border border-border text-text-muted hover:border-text-muted hover:text-text`}
          >
            {bubble.running ? "Close bubble" : "Open bubble"}
          </button>
        )}
      </div>
      {error && <p className="mt-1 mb-0 text-[12.5px] text-danger">{error}</p>}
    </div>
  );
}

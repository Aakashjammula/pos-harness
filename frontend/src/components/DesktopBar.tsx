import { useState } from "react";
import type { DesktopState } from "@/hooks/useDesktop";
import { saveSettings } from "@/lib/tools";

interface DesktopBarProps {
  desktop: DesktopState;
  /** Desktop control was switched on here. */
  onSettingsChanged: () => void;
}

/** Desktop mode's line above the composer: what is missing before pos can
 * use this computer's apps. Nothing when all is well. */
export function DesktopBar({ desktop, onSettingsChanged }: DesktopBarProps) {
  const { on, status, bubble, elsewhere, refresh } = desktop;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const switchOn = async () => {
    setBusy(true);
    setError(null);
    try {
      await saveSettings({ desktop_control: true });
      onSettingsChanged();
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "That didn't work.");
    } finally {
      setBusy(false);
    }
  };

  if (on === null) return null;
  const cantRun = status.startsWith("not configured") ? status.replace(/^not configured: /, "") : null;

  let text = "";
  if (cantRun) text = `Desktop control can't run here: ${cantRun}.`;
  else if (!on)
    text =
      "Desktop control is off. Switched on, pos can read and use the apps open on this computer. It asks before risky actions, and what it reads goes to your model.";
  else if (status.startsWith("failed")) text = `Desktop control isn't working (${status}).`;
  else if (status !== "running") text = "Desktop control is starting…";
  else if (elsewhere) text = "pos is working on this chat in the bubble…";
  else if (bubble?.unavailable) text = `No bubble here: ${bubble.unavailable}.`;

  const problem = error ?? (on ? desktop.error : null);
  if (!text && !problem) return null;

  return (
    <div className="mb-2 rounded-xl border border-border bg-surface-sunken px-3 py-2">
      {text && (
        <div className="flex items-center gap-3">
          <p className="m-0 flex-1 text-[12.5px] leading-[1.5] text-text-muted">{text}</p>
          {!cantRun && !on && (
            <button
              type="button"
              disabled={busy}
              onClick={() => void switchOn()}
              className="shrink-0 rounded-lg bg-accent px-3 py-1.5 text-[12.5px] font-medium text-white hover:opacity-90 disabled:opacity-50"
            >
              Switch on
            </button>
          )}
        </div>
      )}
      {problem && <p className="m-0 text-[12.5px] text-danger">{problem}</p>}
    </div>
  );
}

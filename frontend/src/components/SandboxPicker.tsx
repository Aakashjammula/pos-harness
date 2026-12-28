import type { SandboxSetting } from "@/lib/modes";

const ON_HINT = "Sandbox on: shell commands run isolated, with writes kept to this folder and network access limited. Click to turn off.";
const OFF_HINT = "Sandbox off: shell commands run directly on this computer. Click to turn on.";

/**
 * The chat's sandbox: one on/off switch, off by default, as in Claude Code.
 * `value` is the one picked for this chat, else pos's default. Where shell
 * commands can't be sandboxed at all, the switch is disabled and says why.
 */
export function SandboxPicker({
  value,
  available,
  reason,
  onChange,
}: {
  value: SandboxSetting;
  available: boolean;
  reason?: string;
  onChange: (s: SandboxSetting) => void;
}) {
  const on = available && value === "on";
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label="Sandbox"
      disabled={!available}
      onClick={() => onChange(on ? "off" : "on")}
      title={available ? (on ? ON_HINT : OFF_HINT) : `Sandbox unavailable: ${reason || "shell commands can't be sandboxed here"}`}
      className={`inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-[12.5px] ${
        !available ? "cursor-not-allowed text-text-faint" : on ? "text-accent" : "text-text-muted hover:text-text"
      }`}
    >
      Sandbox
      <span
        aria-hidden
        className={`relative inline-block h-3.5 w-6 rounded-full transition-colors ${on ? "bg-accent" : "bg-border"} ${
          available ? "" : "opacity-50"
        }`}
      >
        <span
          className={`absolute top-0.5 h-2.5 w-2.5 rounded-full bg-white shadow transition-all ${on ? "left-3" : "left-0.5"}`}
        />
      </span>
    </button>
  );
}

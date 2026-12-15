import type { VoiceState } from "@/lib/voiceSession";

interface VoiceModeButtonProps {
  state: VoiceState;
  disabled?: boolean;
  onToggle: () => void;
}

export function VoiceModeButton({ state, disabled, onToggle }: VoiceModeButtonProps) {
  const active = state !== "off";
  const starting = state === "starting";

  return (
    <button
      type="button"
      onClick={onToggle}
      disabled={disabled || starting}
      aria-label={active ? "Stop voice mode" : "Voice mode"}
      aria-pressed={active}
      title={active ? "Stop voice mode" : "Voice mode"}
      className={
        active
          ? "flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-accent text-white transition-colors hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40"
          : "flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-text-muted transition-colors hover:bg-border hover:text-text disabled:cursor-not-allowed disabled:opacity-40"
      }
    >
      {starting ? (
        <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-t-transparent" />
      ) : (
        <svg viewBox="0 0 20 20" fill="none" className="h-4 w-4" aria-hidden="true">
          <path
            d="M4 10v0m3-3v6m3-9v12m3-9v6m3-3v0"
            stroke="currentColor"
            strokeWidth="1.8"
            strokeLinecap="round"
          />
        </svg>
      )}
    </button>
  );
}

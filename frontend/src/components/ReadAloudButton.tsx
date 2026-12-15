import { readAloud, useReadAloud } from "@/lib/tts";
import { SpeakerIcon, StopSquareIcon } from "./icons";

/** 🔊 Reads a reply aloud with the local voice; ■ stops it. One reply plays at a time. */
export function ReadAloudButton({ text, className = "" }: { text: string; className?: string }) {
  const { state, error } = useReadAloud(text);
  const active = state === "loading" || state === "playing";
  const label = active ? "Stop reading" : "Read aloud";
  return (
    <>
      <button
        type="button"
        onClick={() => (active ? readAloud.stop() : readAloud.play(text, text))}
        aria-label={label}
        title={error ?? label}
        aria-pressed={active}
        className={`${className} ${active ? "text-accent" : ""} ${state === "error" ? "text-danger" : ""}`}
      >
        {state === "loading" ? (
          <span className="h-3.5 w-3.5 animate-spin rounded-full border-[1.5px] border-current border-t-transparent" />
        ) : active ? (
          <StopSquareIcon className="h-3.5 w-3.5" />
        ) : (
          <SpeakerIcon className="h-3.5 w-3.5" />
        )}
      </button>
      {state === "error" && error && (
        <span role="alert" className="ml-1 max-w-[340px] truncate text-[12px] text-danger" title={error}>
          {error}{" "}
          <button type="button" onClick={() => readAloud.dismissError()} className="underline">
            OK
          </button>
        </span>
      )}
    </>
  );
}

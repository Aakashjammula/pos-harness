import { useEffect, useRef, useState } from "react";
import { API_URL } from "@/lib/config";
import type { TranscriptLine } from "@/lib/types";
import { parseServerTime, timeAgo } from "@/lib/format";
import { CopyButton } from "./CopyButton";
import { ImageViewer } from "./ImageViewer";
import { ChevronIcon, PencilIcon, RetryIcon } from "./icons";

interface UserMessageProps {
  line: TranscriptLine;
  /** Off while a reply runs or the chat is read-only: no Retry, Edit or arrows. */
  canAct: boolean;
  /** Sends `text` as a new version of this message (Edit, or Retry with the same text). */
  onResend?: (turnId: number, text: string) => void;
  /** Shows another version of this message (the ◀ n/N ▶ arrows). */
  onSwitch?: (turnId: number) => void;
}

const action = "flex h-7 w-7 items-center justify-center rounded-md hover:bg-surface-sunken hover:text-text disabled:opacity-40 disabled:hover:bg-transparent";

/** One of your messages: its text, and on hover the time, Retry, Edit and
 * Copy -- plus arrows between its versions once it has been edited. */
export function UserMessage({ line, canAct, onResend, onSwitch }: UserMessageProps) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(line.text);
  const [viewing, setViewing] = useState<string | null>(null);
  const areaRef = useRef<HTMLTextAreaElement>(null);
  const versions = line.versions ?? [];
  const at = line.turnId != null ? versions.indexOf(line.turnId) : -1;
  const editable = canAct && line.turnId != null && line.canEdit !== false && !!onResend;

  useEffect(() => {
    if (!editing) return;
    const el = areaRef.current;
    if (!el) return;
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
  }, [editing]);
  // Grows with the text, as the composer does.
  useEffect(() => {
    const el = areaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 320)}px`;
  }, [draft, editing]);

  const send = () => {
    const text = draft.trim();
    if (!text || line.turnId == null) return;
    setEditing(false);
    onResend?.(line.turnId, text);
  };

  if (editing) {
    return (
      <div className="mb-8 flex justify-end">
        <div className="w-full max-w-[85%] rounded-[20px] border border-border bg-user-bubble px-4 py-3">
          <textarea
            ref={areaRef}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              // Not while an input method is composing (Japanese, Chinese...).
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send();
              } else if (e.key === "Escape") {
                e.preventDefault(); // and so not a Stop either
                setEditing(false);
              }
            }}
            rows={1}
            aria-label="Edit your message"
            className="w-full resize-none bg-transparent text-[16px] leading-7 outline-none"
          />
          <div className="mt-2 flex items-center justify-end gap-2">
            <span className="mr-auto text-[12px] text-text-faint">
              Starts again from here: later messages move to the old version, and files go back to before this message.
            </span>
            <button
              type="button"
              onClick={() => setEditing(false)}
              className="rounded-lg border border-border px-3 py-1 text-[13px] text-text-muted hover:bg-surface-sunken hover:text-text"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={send}
              disabled={!draft.trim()}
              className="rounded-lg bg-text px-3 py-1 text-[13px] text-bg hover:opacity-85 disabled:opacity-40"
            >
              Send
            </button>
          </div>
        </div>
      </div>
    );
  }

  const sentAt = line.createdAt ? parseServerTime(line.createdAt) : NaN;
  const exact = Number.isNaN(sentAt) ? "" : new Date(sentAt).toLocaleString();
  return (
    <div className="group/you mb-8 flex flex-col items-end">
      {viewing && <ImageViewer src={viewing} alt="attached" onClose={() => setViewing(null)} />}
      {/* Attachments sit above the bubble, like Claude: images large and
          right-aligned, files as chips. One image gets the full width; more
          share a row. */}
      {line.images && line.images.length > 0 && (
        <div className="mb-2 flex max-w-[85%] flex-wrap justify-end gap-2">
          {line.images.map((src, n) => (
            <button
              key={n}
              type="button"
              onClick={() => setViewing(src)}
              className="max-w-[480px] cursor-zoom-in overflow-hidden rounded-xl border border-border transition-opacity hover:opacity-90"
              aria-label="View image"
            >
              <img
                src={src}
                alt="attached"
                className={`block object-cover ${line.images!.length === 1 ? "max-h-60 max-w-full" : "h-32 w-32"}`}
              />
            </button>
          ))}
        </div>
      )}
      {line.attachments && line.attachments.length > 0 && (
        <div className="mb-2 flex max-w-[85%] flex-wrap justify-end gap-1.5">
          {line.attachments.map((att) => (
            <a
              key={att.filename}
              href={`${API_URL}${att.url}`}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-surface-sunken px-2.5 py-1 text-[12.5px] text-text-muted hover:border-text-muted hover:text-text"
            >
              <span>📎</span>
              <span className="max-w-[200px] truncate">{att.name}</span>
            </a>
          ))}
        </div>
      )}
      {/* Your own message stays literal -- a line starting with "#" or "-" is
          text you typed, not a heading. */}
      {line.text && (
        <div className="max-w-[85%] rounded-[20px] bg-user-bubble px-4 py-2.5 text-[16px] leading-7 break-words whitespace-pre-wrap">
          {line.text}
        </div>
      )}
      <div className="mt-1 -mr-1 flex items-center gap-0.5 text-text-faint opacity-0 transition-opacity group-hover/you:opacity-100 focus-within:opacity-100 [@media(hover:none)]:opacity-100">
        {line.createdAt && (
          <span className="px-1 text-[12px]" title={exact}>
            {timeAgo(line.createdAt)}
          </span>
        )}
        {editable && (
          <>
            <button type="button" onClick={() => onResend?.(line.turnId!, line.text)} title="Retry" aria-label="Retry" className={action}>
              <RetryIcon className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => {
                setDraft(line.text);
                setEditing(true);
              }}
              title="Edit"
              aria-label="Edit"
              className={action}
            >
              <PencilIcon className="h-3.5 w-3.5" />
            </button>
          </>
        )}
        <CopyButton text={line.text} label="Copy message" className={action} />
        {versions.length > 1 && at >= 0 && (
          <div className="ml-1 flex items-center text-[12px]">
            <button
              type="button"
              disabled={!canAct || at === 0}
              onClick={() => onSwitch?.(versions[at - 1])}
              title="Previous version"
              aria-label="Previous version"
              className={action}
            >
              <ChevronIcon className="h-3.5 w-3.5 rotate-180" />
            </button>
            <span className="tabular-nums">
              {at + 1}/{versions.length}
            </span>
            <button
              type="button"
              disabled={!canAct || at === versions.length - 1}
              onClick={() => onSwitch?.(versions[at + 1])}
              title="Next version"
              aria-label="Next version"
              className={action}
            >
              <ChevronIcon className="h-3.5 w-3.5" />
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

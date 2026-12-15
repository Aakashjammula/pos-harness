import { useRef, useState } from "react";
import type { Round, TranscriptLine } from "@/lib/types";
import { combineUsage, usageRows } from "@/lib/format";
import { useClickOutside } from "@/hooks/useClickOutside";
import { Markdown } from "./Markdown";
import { ActivityTrail, Chevron, ThinkingRow, activitySummary, changedFiles } from "./ActivityTrail";
import { CopyButton } from "./CopyButton";
import { ReadAloudButton } from "./ReadAloudButton";
import { InfoIcon, UndoIcon } from "./icons";

/** The part of a reply that belongs in the bubble.
 *
 * `line.text` accumulates every round's tokens, so on a turn whose earlier
 * rounds the activity trail has already printed, only the last round's text
 * is left to show. Without rounds -- an older turn, or one still streaming
 * -- it is all of it.
 */
export function finalText(line: TranscriptLine): string {
  const rounds = line.usage?.rounds;
  if (!rounds || rounds.length < 2) return line.text;
  // Only the last step's own words: falling back to the whole text would
  // repeat an earlier step's sentence when the last step only called a tool.
  return rounds[rounds.length - 1].text ?? "";
}

interface AssistantMessageProps {
  /** One answer: the bot lines between two of your messages. A reply that
   * paused for approval and was resumed is stored as one line per resume,
   * but it is one answer, so it is shown as one. */
  lines: TranscriptLine[];
  /** The answer is still arriving. */
  streaming: boolean;
  /** The newest message: its actions stay visible instead of on hover. */
  latest: boolean;
  activity: string | null;
  onOpenFile?: (path: string) => void;
  root?: string | null;
  /** Undoes the answer's file changes, given the snapshot taken before it;
   * absent while undo isn't possible (replying, read-only). */
  onUndo?: (snapshot: string) => void;
}

const NOTE = "text-[14px] italic text-text-faint";

function WorkingDots({ activity }: { activity: string | null }) {
  return (
    <span role="status" aria-label="The assistant is working" className="flex min-w-0 items-center gap-2 py-1">
      <span className="flex items-center gap-1.5">
        {[0, 1, 2].map((i) => (
          <span
            key={i}
            className="h-2 w-2 animate-pulse rounded-full bg-text-faint"
            style={{ animationDelay: `${i * 0.2}s` }}
          />
        ))}
      </span>
      {activity && <span className="truncate font-mono text-[12px] text-text-faint">{activity}</span>}
    </span>
  );
}

/** The figures behind an answer, in a small popover off the ⓘ button. */
function StatsButton({ rows }: { rows: [string, string][] }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useClickOutside(ref, () => setOpen(false), open);
  if (!rows.length) return null;
  return (
    <div ref={ref} className="group/stats relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-label="Details: time, tokens and cost"
        aria-expanded={open}
        className="flex h-7 w-7 items-center justify-center rounded-md hover:bg-surface-sunken hover:text-text"
      >
        <InfoIcon className="h-3.5 w-3.5" />
      </button>
      <div
        role="tooltip"
        className={`absolute bottom-full left-0 z-20 mb-1.5 w-max max-w-[260px] rounded-lg border border-border bg-bg px-3 py-2 text-[12px] leading-5 shadow-[var(--shadow)] ${
          open ? "block" : "hidden group-hover/stats:block"
        }`}
      >
        <dl className="m-0 grid grid-cols-[auto_auto] gap-x-4 gap-y-0.5">
          {rows.map(([label, value]) => (
            <div key={label} className="contents">
              <dt className="text-text-faint">{label}</dt>
              <dd className="m-0 text-right font-mono text-[11.5px] text-text-muted tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
      </div>
    </div>
  );
}

/**
 * One assistant answer, the way claude.ai shows one: what it did folded
 * into a single "Used N tools" row (open while it is working), the reply
 * itself, and a row of actions -- copy, undo, details -- under it.
 */
export function AssistantMessage({ lines, streaming, latest, activity, onOpenFile, root, onUndo }: AssistantMessageProps) {
  // null = follow the reply: open while it streams, folded once it is done.
  const [openState, setOpenState] = useState<boolean | null>(null);
  const open = openState ?? streaming;

  const last = lines[lines.length - 1];
  const earlier = lines.slice(0, -1);
  const callsOf = (l: TranscriptLine) => l.usage?.tool_calls ?? l.liveCalls ?? [];
  const calls = lines.flatMap(callsOf);
  const thought = lines.some(
    (l) => l.usage?.rounds?.some((r) => r.reasoning?.trim()) || l.liveThinkingRounds?.some((t) => t.trim()),
  );
  // Earlier steps' own words are commentary on the way, not the answer.
  const commentary = earlier.some((l) => finalText(l).trim());
  const hasActivity = calls.length > 0 || thought || commentary;

  const reply = finalText(last);
  const { usage, latency } = combineUsage(lines);
  const rows = usageRows(usage, latency);
  const copyText = lines.map(finalText).map((t) => t.trim()).filter(Boolean).join("\n\n");
  // The snapshot taken before the answer's first step; offered only when
  // a step really wrote, edited, deleted or ran something.
  const snapshot = lines.find((l) => l.usage?.snapshot)?.usage?.snapshot;
  const canUndo = !!snapshot && !!onUndo && changedFiles(calls);
  const totalMs = lines.reduce((n, l) => n + (l.latency?.total ?? 0), 0) || undefined;

  const roundsOf = (l: TranscriptLine): Round[] | undefined => {
    if (l.usage) return l.usage.rounds;
    const thinking = l.liveThinkingRounds;
    if (!thinking || thinking.length === 0) return undefined;
    const lineCalls = l.liveCalls ?? [];
    const maxRound = Math.max(thinking.length - 1, ...lineCalls.map((c) => c.round ?? 0));
    return Array.from({ length: maxRound + 1 }, (_, i) => ({
      index: i,
      input_tokens: 0,
      output_tokens: 0,
      reasoning_tokens: 0,
      cache_read: 0,
      cache_creation: 0,
      delta: null,
      tool_calls: 0,
      text: "",
      reasoning: thinking[i] ?? "",
    }));
  };

  const trail = (l: TranscriptLine, withText: boolean) => (
    <div key={l.id} className="grid min-w-0 gap-1">
      <ActivityTrail
        rounds={roundsOf(l)}
        // While streaming there is no stored trace yet, so the rows come
        // from what has been announced so far.
        toolCalls={callsOf(l)}
        onOpenFile={onOpenFile}
        root={root}
      />
      {withText && finalText(l).trim() && (
        <p className="my-1 text-[15px] leading-relaxed whitespace-pre-wrap text-text">{finalText(l).trim()}</p>
      )}
    </div>
  );

  let body;
  if (streaming && !reply) body = <WorkingDots activity={activity} />;
  else if (!reply.trim() && last.usage) {
    const reason = last.usage.finish_reason;
    body =
      reason === "stopped" ? (
        <span className={NOTE}>Stopped.</span>
      ) : reason === "approval" ? (
        <span className={NOTE}>Paused for your approval.</span>
      ) : reason === "plan" ? (
        <span className={NOTE}>Plan ready for your review.</span>
      ) : (
        // A finished turn with nothing to say. Seen with Qwen on LM Studio:
        // a round that ends inside its thinking.
        <span className={NOTE}>
          The model stopped without writing an answer
          {thought ? " — open the steps above to see what it was working on." : "."} Send “continue” to let it
          carry on.
        </span>
      );
  } else body = reply.trim() ? <Markdown streaming={streaming}>{reply}</Markdown> : null;

  return (
    <div className="group/msg grid min-w-0 gap-3">
      {hasActivity && (
        <div className="min-w-0">
          <button
            type="button"
            onClick={() => setOpenState(!open)}
            aria-expanded={open}
            className="flex min-w-0 items-center gap-1.5 rounded text-left text-[13.5px] leading-6 text-text-muted hover:text-text"
          >
            <span className={streaming ? "animate-pulse" : ""}>
              {streaming
                ? `Working…${calls.length ? ` · ${calls.length} tool${calls.length === 1 ? "" : "s"} so far` : ""}`
                : activitySummary(calls, thought, totalMs) || "Steps"}
            </span>
            <Chevron open={open} />
          </button>
          {open && (
            <div className="mt-1.5 ml-[7px] grid min-w-0 gap-1 border-l border-border pl-4">
              {earlier.map((l) => trail(l, true))}
              {trail(last, false)}
            </div>
          )}
        </div>
      )}
      {/* Thinking that streams before any step has been announced. */}
      {!hasActivity && !last.usage && last.liveThinkingRounds?.[0] && (
        <ThinkingRow text={last.liveThinkingRounds[0]} live={streaming} />
      )}
      {body}
      {!streaming && (copyText || rows.length > 0 || canUndo) && (
        <div
          className={`-mt-1 -ml-1.5 flex items-center gap-0.5 text-text-faint transition-opacity ${
            latest
              ? "opacity-100"
              : "opacity-0 group-hover/msg:opacity-100 focus-within:opacity-100 [@media(hover:none)]:opacity-100"
          }`}
        >
          {copyText && (
            <CopyButton
              text={copyText}
              label="Copy reply"
              className="flex h-7 w-7 items-center justify-center rounded-md hover:bg-surface-sunken hover:text-text"
            />
          )}
          {copyText && (
            <ReadAloudButton
              text={copyText}
              className="flex h-7 w-7 items-center justify-center rounded-md hover:bg-surface-sunken hover:text-text"
            />
          )}
          {canUndo && (
            <button
              type="button"
              onClick={() => onUndo?.(snapshot!)}
              title="Put the folder back as it was before this reply"
              className="flex h-7 items-center gap-1 rounded-md px-1.5 text-[12.5px] hover:bg-surface-sunken hover:text-text"
            >
              <UndoIcon className="h-3.5 w-3.5" />
              Undo changes
            </button>
          )}
          <StatsButton rows={rows} />
        </div>
      )}
    </div>
  );
}

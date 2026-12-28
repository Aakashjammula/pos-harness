import { useState } from "react";
import { projectPath, toolPath, WRITING_TOOLS } from "@/lib/files";
import type { Round, ToolCall } from "@/lib/types";
import { ChevronIcon } from "./icons";

interface ActivityTrailProps {
  rounds?: Round[];
  toolCalls?: ToolCall[];
  /** Opens a project file in the file panel. */
  onOpenFile?: (path: string) => void;
  /** The open folder's real path, so real paths show as the tools see them. */
  root?: string | null;
}

/** Tool calls that did the same sort of thing, shown as one row. */
interface Group {
  kind: string;
  verb: string; // "Read", "Edited", "Ran", ...
  calls: ToolCall[];
}

/** How a tool reads in the trail: past tense once done, and what it asks
 * to do while it waits for approval. */
interface Kind {
  kind: string;
  verb: string;
  ask: string;
}

const KINDS: Record<string, Kind> = {
  read_file: { kind: "read", verb: "Read", ask: "read" },
  write_file: { kind: "edit", verb: "Wrote", ask: "write" },
  edit_file: { kind: "edit", verb: "Edited", ask: "edit" },
  delete: { kind: "edit", verb: "Deleted", ask: "delete" },
  execute: { kind: "run", verb: "Ran", ask: "run" },
  ls: { kind: "look", verb: "Looked through", ask: "look through" },
  glob: { kind: "look", verb: "Searched", ask: "search" },
  grep: { kind: "look", verb: "Searched", ask: "search" },
  tavily_search: { kind: "web", verb: "Searched the web for", ask: "search the web for" }, // old chats
  mcp__searxng__searxng_web_search: { kind: "web", verb: "Searched the web for", ask: "search the web for" },
  mcp__searxng__web_url_read: { kind: "page", verb: "Read", ask: "read" },
  mcp__playwright__browser_navigate: { kind: "browse", verb: "Opened", ask: "open" },
  mcp__playwright__browser_navigate_back: { kind: "browse", verb: "Went back", ask: "go back" },
  mcp__playwright__browser_snapshot: { kind: "browse", verb: "Looked at the page", ask: "look at the page" },
  mcp__playwright__browser_click: { kind: "browse", verb: "Clicked", ask: "click" },
  mcp__playwright__browser_type: { kind: "browse", verb: "Typed", ask: "type" },
  mcp__playwright__browser_press_key: { kind: "browse", verb: "Pressed", ask: "press" },
  mcp__playwright__browser_wait_for: { kind: "browse", verb: "Waited", ask: "wait" },
  mcp__playwright__browser_take_screenshot: { kind: "browse", verb: "Took a screenshot", ask: "take a screenshot" },
  mcp__playwright__browser_tabs: { kind: "browse", verb: "Managed tabs", ask: "manage tabs" },
  mcp__playwright__browser_close: { kind: "browse", verb: "Closed the browser", ask: "close the browser" },
  mcp__desktop__desktop_windows: { kind: "desktop", verb: "Looked at open apps", ask: "look at open apps" },
  mcp__desktop__desktop_snapshot: { kind: "desktop", verb: "Looked at", ask: "look at" },
  mcp__desktop__desktop_click: { kind: "desktop", verb: "Pressed", ask: "press" },
  mcp__desktop__desktop_open: { kind: "desktop", verb: "Opened", ask: "open" },
  mcp__desktop__desktop_screen: { kind: "desktop", verb: "Looked at the screen", ask: "look at the screen" },
  mcp__desktop__desktop_do: { kind: "desktop", verb: "Used", ask: "use the mouse and keyboard in" },
  mcp__desktop__desktop_point: { kind: "desktop", verb: "Showed you where", ask: "draw on the screen" },
  mcp__desktop__desktop_type: { kind: "desktop", verb: "Typed in", ask: "type in" },
  skill: { kind: "skill", verb: "Used skill", ask: "use skill" },
};

/** A tool without an entry above, in words: "mcp__github__list_issues"
 * becomes "list issues" -- never the raw identifier. */
function plainName(name: string): string {
  const bare = name.startsWith("mcp__") ? name.split("__").slice(2).join(" ") || name : name;
  return bare.replace(/^browser_/, "").replace(/_/g, " ");
}

function kindOf(call: ToolCall): Kind {
  const known = KINDS[call.name];
  if (known) return known;
  const words = plainName(call.name);
  return { kind: call.name, verb: `Used ${words}`, ask: `use ${words}` };
}

/** pos refused the call (plan mode, a secret file...): it never happened. */
function refused(call: ToolCall): boolean {
  return typeof call.result === "string" && /^(Plan mode: |Refused)/.test(call.result);
}

/** The calls in a turn that may have changed files: writes, edits, deletes
 * and shell commands that actually ran. */
export function changedFiles(calls: ToolCall[]): boolean {
  return calls.some((c) => WRITING_TOOLS.has(c.name) && !refused(c) && !c.awaiting && !c.pending);
}

function describe(call: ToolCall): { kind: string; verb: string } {
  const known = kindOf(call);
  if (refused(call)) return { kind: `${known.kind}-refused`, verb: `Blocked: ${known.ask}` };
  // Paused for approval: it hasn't happened, so no past tense.
  return call.awaiting ? { kind: `${known.kind}-ask`, verb: `Asked to ${known.ask}` } : known;
}

/** The bit of a call worth showing: a path, or a command -- in full. */
function subject(call: ToolCall, root?: string | null): string {
  const args = (call.args ?? {}) as Record<string, unknown>;
  if (call.name === "skill" && typeof args.name === "string") {
    return typeof args.file === "string" && args.file ? `${args.name} · ${args.file}` : args.name;
  }
  if (call.name.startsWith("mcp__")) {
    // Connector tools: show the url, query, or what was clicked, not raw JSON.
    const shown = args.url ?? args.query ?? args.element ?? args.text ?? args.key ?? args.action ?? args.app;
    return typeof shown === "string" ? shown : "";
  }
  const value = args.file_path ?? args.command ?? args.path ?? args.query ?? args.pattern;
  if (typeof value !== "string") return JSON.stringify(args);
  return args.command === undefined ? toolPath(value, root) : value;
}

/** The same, short enough for a row: a file path becomes its name. */
function shortSubject(call: ToolCall, root?: string | null): string {
  const full = subject(call, root);
  const args = (call.args ?? {}) as Record<string, unknown>;
  const isPath = typeof (args.file_path ?? args.path) === "string" && args.command === undefined && !call.name.startsWith("mcp__");
  if (!isPath || full === "/") return full;
  return full.replace(/[/\\]+$/, "").split(/[/\\]/).pop() || full;
}

/**
 * Line counts for an edit, where they are real.
 *
 * `edit_file` carries the old and new strings, so the delta is computable.
 * `write_file` does not say what was there before, so it gets nothing
 * rather than a number that looks measured but isn't.
 */
function diffOf(call: ToolCall): string {
  if (refused(call)) return "";
  const args = (call.args ?? {}) as Record<string, unknown>;
  const before = args.old_string;
  const after = args.new_string;
  if (typeof before !== "string" || typeof after !== "string") return "";
  const removed = before.split("\n").length;
  const added = after.split("\n").length;
  return `+${added} −${removed}`;
}

/** The project file a call read or wrote, if it can be opened: not a
 * deleted one. */
function openablePath(call: ToolCall, root?: string | null): string | null {
  if (call.name !== "read_file" && call.name !== "write_file" && call.name !== "edit_file") return null;
  const path = ((call.args ?? {}) as Record<string, unknown>).file_path;
  return typeof path === "string" ? projectPath(path, root) : null;
}

/** Consecutive calls of the same kind collapse into one row. */
function group(calls: ToolCall[]): Group[] {
  const groups: Group[] = [];
  for (const call of calls) {
    const { kind, verb } = describe(call);
    const last = groups[groups.length - 1];
    if (last && last.kind === kind) last.calls.push(call);
    else groups.push({ kind, verb, calls: [call] });
  }
  return groups;
}

function summarise(g: Group): string {
  // Several calls are counted, since a row of paths would not fit and the
  // expansion lists them anyway. (One call names its subject beside this.)
  if (g.calls.length === 1) return g.verb;
  if (g.kind === "desktop") return `Used your desktop ${g.calls.length} times`;
  if (g.kind === "browse") return `Used the browser ${g.calls.length} times`;
  const noun = g.kind.startsWith("run")
    ? "commands"
    : g.kind.startsWith("web")
      ? "searches"
      : g.kind.startsWith("page")
        ? "pages"
        : g.kind.startsWith("read") || g.kind.startsWith("edit") || g.kind.startsWith("look")
          ? "files"
          : "times";
  return g.kind in KINDS || /^(read|edit|look|run|web|page)/.test(g.kind)
    ? `${g.verb} ${g.calls.length} ${noun}`
    : `${g.verb} ${g.calls.length} times`;
}

/** A disclosure triangle that turns as it opens. */
export function Chevron({ open }: { open: boolean }) {
  return (
    <ChevronIcon
      className={`h-3.5 w-3.5 shrink-0 self-center text-text-faint transition-transform ${open ? "rotate-90" : ""}`}
    />
  );
}

const ROW = "text-[13.5px] leading-6 text-text-muted";

function GroupRow({
  group: g,
  onOpenFile,
  root,
}: {
  group: Group;
  onOpenFile?: (path: string) => void;
  root?: string | null;
}) {
  const [open, setOpen] = useState(false);
  const diffs = g.calls.map(diffOf).filter(Boolean);
  const one = g.calls.length === 1 ? g.calls[0] : null;
  // One file touched: offer to open it right on the row.
  const single = one && onOpenFile ? openablePath(one, root) : null;

  return (
    <div className="min-w-0">
      <div className={`flex w-full min-w-0 items-baseline gap-1.5 ${ROW}`}>
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="flex min-w-0 flex-1 items-baseline gap-1.5 rounded text-left hover:text-text"
        >
          <Chevron open={open} />
          <span className="min-w-0 flex-1 truncate">
            {summarise(g)}
            {one && (
              <>
                {" "}
                <span className="font-mono text-[12.5px]" title={subject(one, root)}>
                  {shortSubject(one, root)}
                </span>
              </>
            )}
          </span>
        </button>
        {g.calls.some((c) => c.pending) && (
          <span className="shrink-0 animate-pulse text-[12px] text-text-faint">
            {/* While the model is still writing the call itself (a file's
                whole contents), say how far it has got. */}
            {g.calls.some((c) => c.progress_chars)
              ? `writing… ${(Math.max(...g.calls.map((c) => c.progress_chars ?? 0)) / 1024).toFixed(1)} KB`
              : "running…"}
          </span>
        )}
        {diffs.length > 0 && (
          <span className="shrink-0 font-mono text-[11.5px] text-text-faint">{diffs.join(" ")}</span>
        )}
        {single && (
          <button
            type="button"
            onClick={() => onOpenFile?.(single)}
            className="shrink-0 text-[12px] text-text-faint underline-offset-2 hover:text-accent hover:underline"
          >
            open
          </button>
        )}
      </div>

      {open && (
        <div className="ml-[7px] grid min-w-0 gap-1 border-l border-border pt-1 pb-1 pl-4">
          {g.calls.map((call, i) => (
            <div key={i} className="grid min-w-0 gap-0.5">
              <div className="flex min-w-0 items-baseline justify-between gap-2">
                {onOpenFile && openablePath(call, root) ? (
                  <button
                    type="button"
                    onClick={() => onOpenFile(openablePath(call, root)!)}
                    title={`Open ${subject(call, root)}`}
                    className="min-w-0 truncate text-left font-mono text-[12px] text-text-muted hover:text-accent hover:underline"
                  >
                    {subject(call, root)}
                  </button>
                ) : (
                  <span className="min-w-0 truncate font-mono text-[12px] text-text-muted" title={subject(call, root)}>
                    {subject(call, root)}
                  </span>
                )}
                {diffOf(call) && (
                  <span className="shrink-0 font-mono text-[11.5px] text-text-faint">{diffOf(call)}</span>
                )}
              </div>
              {call.cost_tokens != null && (
                <span className="font-mono text-[11px] text-text-faint">
                  {call.cost_estimated ? "~" : "+"}
                  {call.cost_tokens.toLocaleString("en-US")} tokens of context
                </span>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/**
 * The model's thinking, collapsed to one line until asked for. `live` while
 * it is still arriving -- then it reads "Thinking…" rather than "Thought".
 */
export function ThinkingRow({ text, live = false }: { text: string; live?: boolean }) {
  const [open, setOpen] = useState(false);
  if (!text.trim()) return null;
  return (
    <div className="min-w-0">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className={`flex w-full min-w-0 items-baseline gap-1.5 rounded text-left hover:text-text ${ROW}`}
      >
        <Chevron open={open} />
        <span className={`min-w-0 flex-1 truncate ${live ? "animate-pulse" : ""}`}>
          {live ? "Thinking…" : "Thought"}
        </span>
      </button>
      {open && (
        <div className="ml-[7px] max-h-72 overflow-y-auto border-l border-border py-1 pl-4 text-[13.5px] leading-relaxed whitespace-pre-wrap text-text-muted">
          {text}
        </div>
      )}
    </div>
  );
}

/**
 * What the assistant did during one turn, in order: what it said, what it
 * ran, what it said next.
 *
 * Each round's own text is stored (see trace.py), which is what lets the
 * commentary sit between the tool batches instead of all of it landing
 * after them.
 */
export function ActivityTrail({ rounds, toolCalls, onOpenFile, root }: ActivityTrailProps) {
  const calls = toolCalls ?? [];
  const thought = (rounds ?? []).some((r) => r.reasoning?.trim());
  if (calls.length === 0 && !thought) return null;

  // Turns recorded before per-round text existed have no rounds to walk, so
  // fall back to every tool group followed by the whole reply.
  if (!rounds || rounds.length === 0) {
    return (
      <div className="grid min-w-0 gap-0.5">
        {group(calls).map((g, i) => (
          <GroupRow key={i} group={g} onOpenFile={onOpenFile} root={root} />
        ))}
      </div>
    );
  }

  return (
    <div className="grid min-w-0 gap-1">
      {rounds.map((round) => {
        const mine = calls.filter((c) => (c.round ?? 0) === round.index);
        const isLast = round.index === rounds[rounds.length - 1].index;
        return (
          <div key={round.index} className="grid min-w-0 gap-0.5">
            <ThinkingRow text={round.reasoning ?? ""} />
            {/* The last round's text is the reply itself, rendered by the
                transcript -- showing it here too would duplicate it. */}
            {round.text?.trim() && !isLast && (
              <p className="my-1 text-[15px] leading-relaxed whitespace-pre-wrap text-text">{round.text.trim()}</p>
            )}
            {group(mine).map((g, i) => (
              <GroupRow key={i} group={g} onOpenFile={onOpenFile} root={root} />
            ))}
          </div>
        );
      })}
    </div>
  );
}

/** How many tool calls a set of turns made, and whether any of them
 * thought: the words on a finished answer's collapsed summary row. */
export function activitySummary(calls: ToolCall[], thought: boolean, ms?: number): string {
  const n = calls.length;
  const tools = n ? `used ${n} tool${n === 1 ? "" : "s"}` : "";
  const time = ms != null && ms >= 1000 ? `${Math.round(ms / 1000)}s` : "";
  const head = thought ? (time ? `Thought for ${time}` : "Thought") : time && n ? `Worked for ${time}` : "";
  const text = [head, tools].filter(Boolean).join(" · ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

import type { Latency, Usage } from "./types";

/** 1048576 -> "1M", 200000 -> "200k", 4200 -> "4.2k". */
/** A server timestamp in ms, or NaN. SQLite's are UTC without a zone
 * ("2026-12-08 10:42:00"), which `new Date()` would take as local time. */
export function parseServerTime(when: string): number {
  return Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(when) ? when : `${when.replace(" ", "T")}Z`);
}

/** "just now", "5 min ago", "3 hours ago", "2 days ago", then the date. */
export function timeAgo(when: string, now = Date.now()): string {
  const t = parseServerTime(when);
  if (Number.isNaN(t)) return "";
  const s = Math.max(0, (now - t) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) {
    const h = Math.floor(s / 3600);
    return `${h} hour${h === 1 ? "" : "s"} ago`;
  }
  if (s < 7 * 86400) {
    const d = Math.floor(s / 86400);
    return `${d} day${d === 1 ? "" : "s"} ago`;
  }
  return new Date(t).toLocaleDateString();
}

/** The sidebar heading a chat made `when` is listed under: "Today",
 * "Yesterday", "Previous 7 days", "Previous 30 days", then its month
 * ("November 2026"). Calendar days, in local time. */
export function dateGroup(when: string, now = Date.now()): string {
  const t = parseServerTime(when);
  if (Number.isNaN(t)) return "Older";
  const day = (ms: number) => {
    const d = new Date(ms);
    return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  };
  const days = Math.round((day(now) - day(t)) / 86400000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days <= 7) return "Previous 7 days";
  if (days <= 30) return "Previous 30 days";
  return new Date(t).toLocaleDateString(undefined, { month: "long", year: "numeric" });
}

/** A server timestamp as local date and time, for a tooltip; "" if unreadable. */
export function localTime(when: string): string {
  const t = parseServerTime(when);
  return Number.isNaN(t) ? "" : new Date(t).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${+(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${+(n / 1_000).toFixed(1)}k`;
  return String(n);
}

const seconds = (ms: number) => `${(ms / 1000).toFixed(1)}s`;

/** Below this, generation time is too short to divide by: a cached or
 * one-chunk reply would report "10800 tok/s". */
const MIN_RATE_MS = 200;

/** Output tokens per second, or null when the timing can't support one. */
export function tokensPerSecond(usage?: Usage): number | null {
  if (!usage?.gen_ms || !usage.output_tokens || usage.gen_ms < MIN_RATE_MS) return null;
  return Math.round(usage.output_tokens / (usage.gen_ms / 1000));
}

/**
 * Several turns' usage as one: an answer that paused for approval is stored
 * as one turn per resume, but reads as a single reply. Counts add up; the
 * context figures are the last turn's, since that is where the thread ends.
 */
export function combineUsage(parts: { usage?: Usage; latency?: Latency }[]): { usage?: Usage; latency?: Latency } {
  const used = parts.filter((p) => p.usage);
  if (used.length <= 1) return used[0] ?? {};
  const add = (pick: (u: Usage) => number | null | undefined) => {
    const values = used.map((p) => pick(p.usage!)).filter((v): v is number => v != null);
    return values.length ? values.reduce((a, b) => a + b, 0) : undefined;
  };
  const last = used[used.length - 1].usage!;
  const latencies = parts.map((p) => p.latency).filter((l): l is Latency => !!l);
  return {
    usage: {
      ...last,
      input_tokens: add((u) => u.input_tokens),
      output_tokens: add((u) => u.output_tokens),
      reasoning_tokens: add((u) => u.reasoning_tokens),
      cache_read: add((u) => u.cache_read),
      cache_creation: add((u) => u.cache_creation),
      cost_usd: add((u) => u.cost_usd),
      cost_known: used.every((p) => p.usage!.cost_known !== false && p.usage!.cost_usd !== null),
      estimated: used.some((p) => p.usage!.estimated),
      breakdown: combineBreakdown(used.map((p) => p.usage!.breakdown)),
      gen_ms: add((u) => u.gen_ms),
      cache_reported: used.some((p) => p.usage!.cache_reported !== false),
    },
    latency: latencies.length
      ? { ttft: latencies[0].ttft, total: latencies.reduce((n, l) => n + l.total, 0) }
      : undefined,
  };
}

function combineBreakdown(parts: (Usage["breakdown"] | undefined)[]): Usage["breakdown"] {
  const out: NonNullable<Usage["breakdown"]> = {};
  for (const part of parts) {
    for (const [kind, b] of Object.entries(part ?? {})) {
      const o = out[kind];
      out[kind] = o
        ? {
            calls: o.calls + b.calls,
            input_tokens: o.input_tokens + b.input_tokens,
            output_tokens: o.output_tokens + b.output_tokens,
            cost_usd: o.cost_usd == null && b.cost_usd == null ? null : (o.cost_usd ?? 0) + (b.cost_usd ?? 0),
            cost_known: o.cost_known && b.cost_known,
            estimated: o.estimated || b.estimated,
          }
        : { ...b };
    }
  }
  return Object.keys(out).length ? out : undefined;
}

export const usd = (v: number) => `$${v.toFixed(4)}`;

/**
 * What a cost reads as. pos prices calls from list prices, so it is an
 * estimate; a model with no known price is "unknown", never $0 -- and a
 * total that leaves such calls out says it is partial.
 *
 * @param cost The summed cost of the calls that had a price, or null.
 * @param known False when some call had no known price.
 */
export function costText(cost: number | null | undefined, known = true): string {
  if (cost == null) return known ? usd(0) : "unknown";
  return known ? usd(cost) : `${usd(cost)} + unknown`;
}

/** "includes compaction $0.3100", when a long chat was summarized. */
export function compactionNote(usage?: Usage): string | null {
  const c = usage?.breakdown?.compaction;
  if (!c) return null;
  return `includes compaction ${c.cost_usd == null ? "(price unknown)" : usd(c.cost_usd)}`;
}

/** Whether a turn's cost is all known (turns from before this was tracked are). */
export function costKnown(usage?: Usage): boolean {
  return usage?.cost_known !== false && usage?.cost_usd !== null;
}

/**
 * A reply's figures as label/value rows, for the info popover under it:
 * time, tokens in (and how much came from cache), tokens out (and how much
 * of that was thinking), speed and cost. Cost only when there is one -- a
 * local model's $0.0000 says nothing.
 */
export function usageRows(usage?: Usage, latency?: Latency): [string, string][] {
  const rows: [string, string][] = [];
  const n = (v: number) => v.toLocaleString("en-US");
  if (latency) {
    rows.push(["Time", seconds(latency.total)]);
    if (latency.ttft != null) rows.push(["First word", seconds(latency.ttft)]);
  }
  if (usage?.input_tokens != null) {
    rows.push(["Input", `${n(usage.input_tokens)} tokens`]);
    if (usage.cache_reported !== false && usage.input_tokens > 0 && usage.cache_read != null) {
      rows.push(["Cached", `${n(usage.cache_read)} (${Math.round((usage.cache_read / usage.input_tokens) * 100)}%)`]);
    }
  }
  if (usage?.output_tokens != null) {
    const thinking = usage.reasoning_tokens ?? 0;
    rows.push(["Output", `${n(usage.output_tokens)} tokens`]);
    if (thinking > 0) rows.push(["Thinking", `${n(thinking)} of those`]);
  }
  const rate = tokensPerSecond(usage);
  if (rate != null) rows.push(["Speed", `${rate} tok/s`]);
  if (usage && !costKnown(usage)) rows.push(["Cost (est.)", costText(usage.cost_usd, false)]);
  else if (usage?.cost_usd) rows.push(["Cost (est.)", usd(usage.cost_usd)]);
  // The calls that are not rounds of the reply, each on its own line: what
  // compacting a long chat cost is otherwise invisible in the total.
  const LABELS: Record<string, string> = {
    compaction: "Compaction",
    retry: "Retried call",
    title: "Title",
    explore: "Explore subagent",
  };
  for (const [kind, b] of Object.entries(usage?.breakdown ?? {})) {
    if (!LABELS[kind]) continue;
    rows.push([`incl. ${LABELS[kind]}`, b.cost_usd == null ? "unknown" : usd(b.cost_usd)]);
  }
  if (usage?.estimated) rows.push(["Counted", "partly estimated (stopped call)"]);
  if (usage?.model) rows.push(["Model", usage.model]);
  // The tokens above only count rounds that finished; say why it ends early.
  if (usage?.finish_reason === "stopped") rows.push(["Ended", "stopped early"]);
  return rows;
}

export const TRACE_RESULT_MAX_CHARS = 200;

export function truncateToolResult(result: unknown): string {
  const str = result != null ? String(result) : "";
  return str.length > TRACE_RESULT_MAX_CHARS ? str.slice(0, TRACE_RESULT_MAX_CHARS) + "…" : str;
}

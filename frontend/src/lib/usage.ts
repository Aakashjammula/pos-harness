import { API_URL } from "./config";

export interface DayUsage {
  day: string;
  input: number;
  output: number;
  messages: number;
  cost: number;
}

export interface ModelUsage {
  model: string;
  input: number;
  output: number;
  /** Replies the model gave (older deleted chats: their messages). */
  messages: number;
  cost: number;
  share: number;
  /** Output over generating time; null when no reply was timed. */
  tokens_per_sec: number | null;
}

export interface PriceSource {
  /** "download" (models.dev, or POS_MODELS_URL), "cache" (an older
   * download), "snapshot" (the list shipped with pos), "file"
   * (POS_MODELS_FILE) or "none". */
  source: string;
  updated: string | null;
  /** Why it isn't a fresh download, when it isn't. */
  reason: string | null;
  /** One line saying all of the above. */
  summary: string;
}

export interface UsageSummary {
  range: string;
  /** Chats with activity in the range (not made in it). */
  sessions: { total: number; active: number; deleted: number; chat: number; code: number; scheduled: number };
  /** Messages the user sent (an approval or plan answer isn't one). */
  messages: number;
  replies: number;
  /** Messages edited or retried. */
  edits: number;
  active_days: number;
  peak_hour: number | null;
  favorite_model: string | null;
  totals: {
    input: number;
    output: number;
    total: number;
    cost: number;
    cache_read: number;
    cache_creation: number;
    reasoning: number;
    /** Replies and calls whose cost was unknown or only partly known. */
    unpriced: number;
    /** Of `cost`, by what it was spent on. Older deleted chats are in none. */
    cost_by_kind: { chat: number; compaction: number; explore: number; title: number; other: number };
  };
  /** All output over all generating time; null when nothing was timed. */
  tokens_per_sec: number | null;
  tools: { calls: number; errors: number; top: { name: string; calls: number }[] };
  outcomes: { stopped: number; errors: number; rejected: number };
  /** Where the prices behind `cost` came from. */
  prices?: PriceSource;
  /** Every day of the range, empty ones included. */
  by_day: DayUsage[];
  by_model: ModelUsage[];
  /** Chats deleted before per-chat stats were kept: in every total above,
   * with nothing else known about them. */
  legacy: {
    messages: number;
    input: number;
    output: number;
    total: number;
    cost: number;
    unpriced: number;
  } | null;
}

/** Forgets deleted chats' usage (their stats and the older ledger). */
export async function clearDeletedUsage(): Promise<number> {
  const res = await fetch(`${API_URL}/usage/deleted`, { method: "DELETE" });
  if (!res.ok) throw new Error(`DELETE /usage/deleted failed: ${res.status}`);
  return (await res.json()).cleared;
}

/** The browser's IANA time zone, so the server buckets days and the peak
 * hour in local time rather than UTC. "" when the browser won't say. */
function timeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "";
  } catch {
    return "";
  }
}

export async function fetchUsage(range: string): Promise<UsageSummary> {
  const params = new URLSearchParams({ range });
  const tz = timeZone();
  if (tz) params.set("tz", tz);
  const res = await fetch(`${API_URL}/usage?${params}`);
  if (!res.ok) throw new Error(`GET /usage failed: ${res.status}`);
  return res.json();
}

export function exportSessionsUrl(): string {
  const tz = timeZone();
  const qs = tz ? `?tz=${encodeURIComponent(tz)}` : "";
  return `${API_URL}/usage/export${qs}`;
}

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
  messages: number;
  cost: number;
  share: number;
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
  sessions: number;
  messages: number;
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
    /** Messages with a call whose price was unknown: `cost` leaves it out. */
    unpriced?: number;
    /** The part of `cost` spent summarizing long chats to fit the window. */
    compaction_cost?: number;
    /** The part of `cost` the explore_codebase subagent's own model calls took. */
    explore_cost?: number;
  };
  /** Where the prices behind `cost` came from. */
  prices?: PriceSource;
  by_day: DayUsage[];
  by_model: ModelUsage[];
  /** What chats you have since deleted cost. Included in `totals` -- the
   * provider billed for them -- and broken out so the figure is explained. */
  deleted: { turns: number; input: number; output: number; cost: number };
}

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

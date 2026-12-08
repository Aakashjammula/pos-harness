import { API_URL } from "./config";

export type SchedulePermission = "read_only" | "auto" | "full";
export type RunStatus = "queued" | "running" | "done" | "failed" | "skipped" | "missed" | "interrupted";

export interface ScheduleRun {
  id: number;
  schedule_id: number;
  due_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  status: RunStatus;
  thread_id: string | null;
  error: string | null;
  cost: number | null;
  tokens: number | null;
  /** "sent to ...", "failed: ...", "not sent: nothing new"; null when not asked for. */
  email_status: string | null;
  chat_title?: string | null;
}

export interface Schedule {
  id: number;
  name: string;
  prompt: string;
  folder: string;
  model: string | null;
  reasoning_effort: string;
  when_spec: string;
  when_text: string;
  timezone: string;
  permission: SchedulePermission;
  allow_browser: boolean;
  catch_up: boolean;
  enabled: boolean;
  email_result: boolean;
  /** Tokens one run may use (input + output, all its model calls). */
  token_limit: number;
  next_run_at: string | null;
  last_run_at: string | null;
  created_at: string;
  last_run: ScheduleRun | null;
}

/** What the form sends; the server fills in the rest. */
export interface ScheduleInput {
  name: string;
  prompt: string;
  folder: string;
  model: string;
  when_spec: string;
  timezone?: string;
  permission: SchedulePermission;
  allow_browser: boolean;
  catch_up: boolean;
  enabled?: boolean;
  email_result?: boolean;
  token_limit?: number;
}

export interface SchedulerStatus {
  running: boolean;
  last_tick: string | null;
  now: string;
  last_error: string | null;
  active_runs: number;
  latest_finished: { id: number; schedule_id: number; status: RunStatus; thread_id: string | null; finished_at: string; name: string } | null;
  /** POS_SMTP_* is set in .env, so "email me the result" can be switched on. */
  email_configured: boolean;
  default_token_limit: number;
  /** POS_SCHEDULE_DAILY_TOKENS: all scheduled runs together, per day; null when unset. */
  daily_token_limit: number | null;
  tokens_today: number;
}

/** 1234567 -> "1.2M", 500000 -> "500k". */
export function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(n % 1_000_000 ? 1 : 0)}M`;
  if (n >= 1_000) return `${Math.round(n / 1_000)}k`;
  return String(n);
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: init?.body ? { "Content-Type": "application/json" } : undefined,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    const detail = typeof body?.detail === "string" ? body.detail : `HTTP ${res.status}`;
    throw new Error(detail);
  }
  return res.json();
}

export const listSchedules = () => call<{ schedules: Schedule[] }>("/schedules").then((r) => r.schedules);
export const schedulerStatus = () => call<SchedulerStatus>("/schedules/status");
export const createSchedule = (input: ScheduleInput) =>
  call<Schedule>("/schedules", { method: "POST", body: JSON.stringify(input) });
export const updateSchedule = (id: number, changes: Partial<ScheduleInput>) =>
  call<Schedule>(`/schedules/${id}`, { method: "PATCH", body: JSON.stringify(changes) });
export const deleteSchedule = (id: number) => call<{ deleted: number }>(`/schedules/${id}`, { method: "DELETE" });
export const runScheduleNow = (id: number) => call<{ run_id: number }>(`/schedules/${id}/run`, { method: "POST" });
export const scheduleRuns = (id: number) => call<{ runs: ScheduleRun[] }>(`/schedules/${id}/runs`).then((r) => r.runs);

// -- the "when" pickers ------------------------------------------------------

export type Frequency = "daily" | "weekdays" | "weekly" | "every";
export const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;

/** The pickers' state; `toSpec` turns it into the server's when_spec. */
export interface WhenParts {
  frequency: Frequency;
  time: string; // HH:MM
  days: string[]; // weekly
  every: number;
  unit: "minutes" | "hours";
}

export function toSpec(p: WhenParts): string {
  if (p.frequency === "every") return `every ${p.every} ${p.unit}`;
  if (p.frequency === "weekly") return `weekly ${(p.days.length ? p.days : ["mon"]).join(",")} ${p.time}`;
  return `${p.frequency} ${p.time}`;
}

/** A stored when_spec back into the pickers (the server already checked it). */
export function fromSpec(spec: string): WhenParts {
  const words = spec.trim().toLowerCase().split(/\s+/);
  const base: WhenParts = { frequency: "daily", time: "08:00", days: ["mon"], every: 2, unit: "hours" };
  if (words[0] === "every") {
    const unit = words[2]?.startsWith("hour") ? "hours" : "minutes";
    return { ...base, frequency: "every", every: Number(words[1]) || 2, unit };
  }
  if (words[0] === "weekly") return { ...base, frequency: "weekly", days: words[1].split(",").map((d) => d.slice(0, 3)), time: words[2] };
  if (words[0] === "weekdays") return { ...base, frequency: "weekdays", time: words[1] };
  return { ...base, time: words[1] ?? base.time };
}

/** This browser's IANA time zone -- the same machine pos runs on. */
export function browserZone(): string | undefined {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
  } catch {
    return undefined;
  }
}

// -- templates ---------------------------------------------------------------

export interface Template {
  key: string;
  name: string;
  blurb: string;
  prompt: string;
  when: WhenParts;
  permission: SchedulePermission;
  allow_browser: boolean;
  catch_up: boolean;
}

const at = (frequency: Frequency, time: string, days: string[] = ["mon"]): WhenParts => ({ frequency, time, days, every: 2, unit: "hours" });

export const TEMPLATES: Template[] = [
  {
    key: "briefing",
    name: "Daily briefing",
    blurb: "Weekdays at 08:00: what changed in this folder yesterday, and what needs attention.",
    prompt:
      "Give me a short morning briefing on this folder: what changed since yesterday (files added, edited or removed; use git log/diff if it is a git repository) and anything that looks like it needs my attention (TODOs, failing things, half-finished work). Keep it to a few bullet points.",
    when: at("weekdays", "08:00"),
    permission: "read_only",
    allow_browser: false,
    catch_up: true,
  },
  {
    key: "weekly",
    name: "Weekly review",
    blurb: "Fridays at 17:00: what got done this week and what is still open.",
    prompt:
      "Review this week's work in this folder: summarise what got done, what is still open or unfinished, and suggest the three most useful things to do next week.",
    when: at("weekly", "17:00", ["fri"]),
    permission: "read_only",
    allow_browser: false,
    catch_up: true,
  },
  {
    key: "tests",
    name: "Test check",
    blurb: "Every 2 hours: run the tests and report only if something broke.",
    prompt:
      "Run this project's test suite. If everything passes, reply with NOTHING_NEW and nothing else. If something fails, say which tests failed and the most likely cause, without changing any files.",
    when: { frequency: "every", time: "08:00", days: ["mon"], every: 2, unit: "hours" },
    permission: "auto",
    allow_browser: false,
    catch_up: false,
  },
  {
    key: "news",
    name: "News digest",
    blurb: "Weekdays at 09:00: the latest from sites you list, in a few lines each.",
    prompt:
      "Visit these sites and give me a short digest of what is new today, a few lines per site, with links:\n- https://news.ycombinator.com\n- (add the sites you want here)",
    when: at("weekdays", "09:00"),
    permission: "read_only",
    allow_browser: true,
    catch_up: true,
  },
];

// -- showing times -----------------------------------------------------------

export function formatWhen(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

/** "in 3 h", "20 s ago": how far `iso` is from now. */
export function relative(iso: string | null, now = Date.now()): string {
  if (!iso) return "";
  const secs = Math.round((new Date(iso).getTime() - now) / 1000);
  const abs = Math.abs(secs);
  const span =
    abs < 60 ? `${abs} s` : abs < 3600 ? `${Math.round(abs / 60)} min` : abs < 86400 ? `${Math.round(abs / 3600)} h` : `${Math.round(abs / 86400)} d`;
  return secs >= 0 ? `in ${span}` : `${span} ago`;
}

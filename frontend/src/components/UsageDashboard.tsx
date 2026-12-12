import { useEffect, useState } from "react";
import { formatTokens } from "@/lib/format";
import { clearDeletedUsage, exportSessionsUrl, fetchUsage, type UsageSummary } from "@/lib/usage";

// Two series (input vs output tokens). Both colors are already in this app's
// design system, and the pair was checked with the palette validator: it
// clears the lightness band, chroma floor, CVD separation and contrast in
// both light and dark. Identity is never colour-alone -- there's a legend
// and the per-model rows state the numbers directly.
const INPUT_COLOR = "#297AFF";
const OUTPUT_COLOR = "#10a37f";

const RANGES = [
  { key: "all", label: "All" },
  { key: "30d", label: "30d" },
  { key: "7d", label: "7d" },
];

function Tile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-lg border border-border bg-surface-sunken px-3 py-2.5">
      <div className="text-[11.5px] text-text-faint">{label}</div>
      <div className="mt-0.5 truncate text-[15px] font-semibold text-text">{value}</div>
      {sub && (
        <div className="mt-0.5 truncate text-[11px] text-text-faint" title={sub}>
          {sub}
        </div>
      )}
    </div>
  );
}

const usd = (v: number) => `$${v.toFixed(4)}`;

/** "3 errors", "1 error", "3 replies"; irregular plurals pass `plural`. */
const count = (n: number, word: string, plural = `${word}s`) => `${n} ${n === 1 ? word : plural}`;

function formatHour(hour: number | null): string {
  if (hour === null) return "—";
  const suffix = hour < 12 ? "AM" : "PM";
  const h = hour % 12 === 0 ? 12 : hour % 12;
  return `${h} ${suffix}`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WEEKDAYS = ["", "Mon", "", "Wed", "", "Fri", ""];

/** Parses "YYYY-MM-DD" as a local calendar date (no UTC midnight shift). */
function parseLocalDay(iso: string): Date {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, (m || 1) - 1, d || 1);
}

function formatDayLabel(iso: string): string {
  const dt = parseLocalDay(iso);
  return `${MONTHS[dt.getMonth()]} ${dt.getDate()}, ${dt.getFullYear()}`;
}

/** Calendar heatmap, shaded by each local day's token volume -- one hue,
 * light to dark, arranged in Sun–Sat week columns with month and weekday
 * labels and a hover readout for the date, messages and tokens. */
function Heatmap({ data }: { data: UsageSummary["by_day"] }) {
  const [hovered, setHovered] = useState<UsageSummary["by_day"][number] | null>(null);
  if (data.length === 0) return null;
  const max = Math.max(...data.map((d) => d.input + d.output), 1);

  type Cell = UsageSummary["by_day"][number] | null;
  const weeks: Cell[][] = [];
  const firstDow = parseLocalDay(data[0].day).getDay();
  let col: Cell[] = Array(firstDow).fill(null);
  for (const d of data) {
    col.push(d);
    if (col.length === 7) {
      weeks.push(col);
      col = [];
    }
  }
  if (col.length > 0) {
    while (col.length < 7) col.push(null);
    weeks.push(col);
  }

  // Month label on the first column that introduces a new month (skipping
  // labels that would collide with one placed in the previous 2 columns).
  const monthLabels: string[] = [];
  let lastMonth = -1;
  let lastLabelCol = -3;
  weeks.forEach((w, idx) => {
    const first = w.find((c) => c !== null);
    if (!first) {
      monthLabels.push("");
      return;
    }
    const m = parseLocalDay(first.day).getMonth();
    if (m !== lastMonth && idx - lastLabelCol >= 2) {
      monthLabels.push(MONTHS[m]);
      lastMonth = m;
      lastLabelCol = idx;
    } else {
      monthLabels.push("");
    }
  });

  return (
    <div className="rounded-lg border border-border bg-surface-sunken px-3.5 py-3">
      <div className="mb-2.5 flex items-baseline justify-between gap-2">
        <span className="shrink-0 text-[12px] font-medium text-text-muted">Activity</span>
        <span className="min-w-0 truncate text-[11px] text-text-faint">
          {hovered
            ? `${formatDayLabel(hovered.day)} · ${count(hovered.messages, "message")} · ${formatTokens(hovered.input + hovered.output)} tokens`
            : `${formatDayLabel(data[0].day)} – ${formatDayLabel(data[data.length - 1].day)}`}
        </span>
      </div>
      <div className="overflow-x-auto pb-0.5">
        <div className="inline-grid gap-[3px]">
          <div className="flex items-end gap-[3px] pl-[26px] text-[10px] leading-none text-text-faint">
            {monthLabels.map((label, idx) => (
              <div key={idx} className="w-[13px] shrink-0 overflow-visible whitespace-nowrap">
                {label}
              </div>
            ))}
          </div>
          <div className="flex gap-[3px]">
            <div className="grid w-[23px] shrink-0 grid-rows-7 gap-[3px] pr-1 text-right text-[10px] leading-[13px] text-text-faint">
              {WEEKDAYS.map((wd, idx) => (
                <span key={idx}>{wd}</span>
              ))}
            </div>
            {weeks.map((week, wIdx) => (
              <div key={wIdx} className="grid grid-rows-7 gap-[3px]">
                {week.map((d, dIdx) => {
                  if (!d) return <div key={dIdx} className="h-[13px] w-[13px]" />;
                  const total = d.input + d.output;
                  const step = total === 0 ? 0 : Math.ceil((total / max) * 4);
                  const opacity = [0.08, 0.3, 0.5, 0.75, 1][step];
                  const tip = `${formatDayLabel(d.day)}: ${count(d.messages, "message")} · ${formatTokens(total)} tokens`;
                  return (
                    <div
                      key={d.day}
                      title={tip}
                      onMouseEnter={() => setHovered(d)}
                      onMouseLeave={() => setHovered((cur) => (cur?.day === d.day ? null : cur))}
                      className="h-[13px] w-[13px] rounded-[3px] transition-transform hover:scale-110"
                      style={{ backgroundColor: OUTPUT_COLOR, opacity }}
                    />
                  );
                })}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

/** Stacked bars per day: input below, output above, with a 2px surface gap
 * between the two segments so they never read as one block. Idle days keep
 * their (empty) slot, so the time axis stays even. */
function DayBars({ data }: { data: UsageSummary["by_day"] }) {
  if (!data.some((d) => d.input || d.output)) {
    return <div className="text-[12.5px] text-text-faint">No usage in this range.</div>;
  }
  const max = Math.max(...data.map((d) => d.input + d.output), 1);

  return (
    <div>
      <div className="overflow-x-auto">
        <div className="flex h-[150px] items-end gap-[3px]">
          {data.map((d) => {
            const total = d.input + d.output;
            return (
              <div
                key={d.day}
                title={`${d.day}: ${formatTokens(d.input)} in · ${formatTokens(d.output)} out · $${d.cost.toFixed(4)}`}
                className="flex min-w-[6px] flex-1 flex-col justify-end"
                style={{ height: "100%" }}
              >
                <div
                  className="w-full rounded-t-[4px]"
                  style={{ height: `${(d.output / max) * 100}%`, backgroundColor: OUTPUT_COLOR }}
                />
                {d.input > 0 && d.output > 0 && <div className="h-[2px] w-full" />}
                <div
                  className="w-full"
                  style={{ height: `${(d.input / max) * 100}%`, backgroundColor: INPUT_COLOR }}
                />
                <div className="sr-only">{`${d.day}: ${total} tokens`}</div>
              </div>
            );
          })}
        </div>
      </div>
      <div className="mt-2 flex items-center justify-between text-[11px] text-text-faint">
        <span>{data[0]?.day}</span>
        <span>{data[data.length - 1]?.day}</span>
      </div>
    </div>
  );
}

function Legend() {
  return (
    <div className="flex items-center gap-3 text-[11.5px] text-text-muted">
      <span className="flex items-center gap-1.5">
        <span className="h-2 w-2 rounded-[2px]" style={{ backgroundColor: INPUT_COLOR }} />
        Input
      </span>
      <span className="flex items-center gap-1.5">
        <span className="h-2 w-2 rounded-[2px]" style={{ backgroundColor: OUTPUT_COLOR }} />
        Output
      </span>
    </div>
  );
}

/** Shorten noisy MCP prefixes (`mcp__hisaab__get_context` -> `hisaab:get_context`) for compact pills. */
function shortToolName(name: string): string {
  if (name.startsWith("mcp__")) {
    const rest = name.slice(5).split("__");
    return rest.length >= 2 ? `${rest[0]}:${rest.slice(1).join("_")}` : rest[0];
  }
  return name;
}

/** Compact card for tool usage pills + run health chips (stops, errors, rejections, edits). */
function ActivityCard({ data }: { data: UsageSummary }) {
  const { tools, outcomes } = data;
  const hasOutcomes = outcomes.stopped > 0 || outcomes.errors > 0 || outcomes.rejected > 0 || data.edits > 0;
  if (tools.calls === 0 && !hasOutcomes) return null;

  return (
    <div className="rounded-lg border border-border bg-surface-sunken px-3.5 py-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-[12px] font-medium text-text-muted">
          Tools <span className="font-normal text-text-faint">· {count(tools.calls, "call")}</span>
          {tools.errors > 0 && <span className="ml-1.5 text-danger">({count(tools.errors, "error")})</span>}
        </span>
        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-text-faint">
          <span className={outcomes.stopped > 0 ? "text-text-muted" : undefined}>{outcomes.stopped} stopped</span>
          <span>·</span>
          <span className={outcomes.errors > 0 ? "text-danger" : undefined}>{count(outcomes.errors, "error")}</span>
          <span>·</span>
          <span className={outcomes.rejected > 0 ? "text-text-muted" : undefined}>{outcomes.rejected} rejected</span>
          {data.edits > 0 && (
            <>
              <span>·</span>
              <span className="text-text-muted">{count(data.edits, "edit")}</span>
            </>
          )}
        </div>
      </div>
      {tools.top.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {tools.top.slice(0, 6).map((t) => (
            <span
              key={t.name}
              title={`${t.name}: ${t.calls}`}
              className="inline-flex items-center gap-1.5 rounded-md border border-border bg-bg/60 px-2 py-0.5 font-mono text-[11px] text-text-muted"
            >
              <span className="max-w-[140px] truncate">{shortToolName(t.name)}</span>
              <span className="text-text-faint">{t.calls}</span>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

/** Single compact footer: cost split (when > 0), legacy note, price source, and Forget deleted action. */
function FooterNotes({
  data,
  forgetError,
  onForget,
}: {
  data: UsageSummary;
  forgetError: boolean;
  onForget: () => void;
}) {
  const prices = data.prices;
  const fallback = prices && prices.source !== "download" && prices.source !== "file";
  const kinds = data.totals.cost_by_kind;
  const costParts = (
    [
      ["Chat", kinds.chat],
      ["Compaction", kinds.compaction],
      ["Explore", kinds.explore],
      ["Titles", kinds.title],
      ["Other", kinds.other],
    ] as const
  ).filter(([, v]) => v > 0);
  const hasDeleted = data.sessions.deleted > 0 || Boolean(data.legacy);

  return (
    <div className="grid gap-1 border-t border-border/60 pt-2.5 text-[11px] text-text-faint">
      {costParts.length > 0 && (
        <div>Cost split: {costParts.map(([k, v]) => `${k} ${usd(v)}`).join(" · ")}</div>
      )}
      {!!data.totals.unpriced && (
        <div>{count(data.totals.unpriced, "reply", "replies")} unpriced (excluded from cost).</div>
      )}
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
          <span className={fallback ? "text-danger" : undefined}>
            Prices: {prices ? prices.summary : "unknown"}
          </span>
          {data.legacy && (
            <>
              <span>·</span>
              <span title="Chats deleted before per-chat stats were kept; their tokens and cost are included in the totals above.">
                Includes {count(data.legacy.messages, "older deleted reply", "older deleted replies")} (
                {formatTokens(data.legacy.input + data.legacy.output)} tok
                {data.legacy.cost > 0 ? `, ${usd(data.legacy.cost)}` : ""})
              </span>
            </>
          )}
          {forgetError && <span className="text-danger">· Couldn&apos;t forget deleted chats.</span>}
        </div>
        {hasDeleted && (
          <button
            type="button"
            onClick={onForget}
            className="shrink-0 underline underline-offset-2 hover:text-text-muted"
          >
            Forget deleted
          </button>
        )}
      </div>
    </div>
  );
}

export function UsageDashboard() {
  const [tab, setTab] = useState<"overview" | "models">("overview");
  const [range, setRange] = useState("all");
  const [data, setData] = useState<UsageSummary | null>(null);
  const [error, setError] = useState(false);
  // Bumped to fetch again (after Forget); every fetch goes through the one
  // effect, so a late answer for an old range never replaces a newer one.
  const [refresh, setRefresh] = useState(0);
  const [forgetError, setForgetError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    // Cleared, not kept: the old range's numbers under the new range's
    // label would read as the new range's.
    // eslint-disable-next-line react-hooks/set-state-in-effect -- refetches when the range changes
    setData(null);
    setError(false);
    fetchUsage(range)
      .then((d) => !cancelled && setData(d))
      .catch(() => !cancelled && setError(true));
    return () => {
      cancelled = true;
    };
  }, [range, refresh]);

  async function forget() {
    if (!window.confirm("Forget what deleted chats used? Their counts are removed from every range. Chats you still have are kept.")) return;
    setForgetError(false);
    try {
      await clearDeletedUsage();
      setRefresh((n) => n + 1);
    } catch {
      setForgetError(true);
    }
  }

  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex gap-0.5 rounded-lg bg-surface-sunken p-[3px]">
          {(["overview", "models"] as const).map((t) => (
            <button
              key={t}
              type="button"
              onClick={() => setTab(t)}
              className={`rounded-md px-2.5 py-1 text-[12px] font-medium capitalize transition-colors ${
                tab === t ? "bg-bg text-text shadow-[var(--shadow)]" : "text-text-muted hover:text-text"
              }`}
            >
              {t}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-2">
          <a
            href={exportSessionsUrl()}
            download="pos-sessions-export.json"
            title="Download all stored chats, turns, tool calls, and usage stats as JSON"
            className="rounded-lg border border-border bg-surface-sunken px-2.5 py-1 text-[12px] font-medium text-text-muted transition-colors hover:border-text-muted hover:text-text"
          >
            Export all chats
          </a>
          <div className="flex gap-0.5 rounded-lg bg-surface-sunken p-[3px]">
            {RANGES.map((r) => (
              <button
                key={r.key}
                type="button"
                onClick={() => setRange(r.key)}
                className={`rounded-md px-2.5 py-1 text-[12px] font-medium transition-colors ${
                  range === r.key ? "bg-bg text-text shadow-[var(--shadow)]" : "text-text-muted hover:text-text"
                }`}
              >
                {r.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {error ? (
        <div className="text-[12.5px] text-text-faint">Couldn&apos;t reach the backend.</div>
      ) : !data ? (
        <div className="text-[12.5px] text-text-faint">Loading…</div>
      ) : tab === "overview" ? (
        <>
          <div className="grid grid-cols-3 gap-2 max-[560px]:grid-cols-2">
            <Tile
              label="Sessions"
              value={String(data.sessions.total)}
              sub={`${data.sessions.chat} chat · ${data.sessions.code} code${data.sessions.deleted > 0 ? ` · ${data.sessions.deleted} deleted` : ""}${data.legacy ? " · + older" : ""}`}
            />
            <Tile label="Messages" value={String(data.messages)} sub={count(data.replies, "reply", "replies")} />
            <Tile
              label="Tokens"
              value={formatTokens(data.totals.total)}
              sub={`${formatTokens(data.totals.cache_read)} cached`}
            />
            <Tile
              label="Est. cost"
              value={`${usd(data.totals.cost)}${data.totals.unpriced ? "+" : ""}`}
              sub={data.favorite_model ?? undefined}
            />
            <Tile
              label="Speed"
              value={data.tokens_per_sec == null ? "—" : `${data.tokens_per_sec} tok/s`}
              sub="generation"
            />
            <Tile label="Peak hour" value={formatHour(data.peak_hour)} sub={`${data.active_days} active days`} />
          </div>
          <Heatmap data={data.by_day} />
          <ActivityCard data={data} />
          <FooterNotes data={data} forgetError={forgetError} onForget={forget} />
        </>
      ) : (
        <>
          <Legend />
          <DayBars data={data.by_day} />
          <div className="grid gap-1">
            {data.by_model.map((m) => (
              <div key={m.model} className="flex items-baseline justify-between gap-3 text-[12.5px]">
                <span className="truncate text-text">{m.model}</span>
                <span className="shrink-0 font-mono text-[11.5px] text-text-faint">
                  {formatTokens(m.input)} in · {formatTokens(m.output)} out · {usd(m.cost)}
                  {m.tokens_per_sec != null && ` · ${m.tokens_per_sec} tok/s`}
                </span>
                <span className="w-[46px] shrink-0 text-right font-medium text-text">
                  {(m.share * 100).toFixed(1)}%
                </span>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

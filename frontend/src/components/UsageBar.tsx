/** One colour meaning everywhere system load is shown:
 * green = fine, amber = getting full, red = nearly full. */
export type Level = "ok" | "warn" | "danger";

export function usageLevel(ratio: number | null | undefined): Level {
  if (ratio == null) return "ok";
  if (ratio >= 0.9) return "danger";
  if (ratio >= 0.75) return "warn";
  return "ok";
}

export const LEVEL_BAR: Record<Level, string> = {
  ok: "bg-accent",
  warn: "bg-warn",
  danger: "bg-danger",
};

export const LEVEL_TEXT: Record<Level, string> = {
  ok: "text-text",
  warn: "text-warn",
  danger: "text-danger",
};

/** A thin meter; `ratio` is 0..1, null shows an empty track. */
export function UsageBar({ ratio, className = "" }: { ratio: number | null | undefined; className?: string }) {
  const pct = ratio == null ? 0 : Math.min(100, Math.max(0, ratio * 100));
  return (
    <div
      className={`h-1 w-full overflow-hidden rounded-full bg-border ${className}`}
      role="meter"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={ratio == null ? undefined : Math.round(pct)}
    >
      <div
        className={`h-full rounded-full transition-[width] duration-500 ${LEVEL_BAR[usageLevel(ratio)]}`}
        style={{ width: `${pct}%` }}
      />
    </div>
  );
}

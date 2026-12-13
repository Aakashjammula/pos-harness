import { useEffect, useRef, useState } from "react";
import { useClickOutside } from "@/hooks/useClickOutside";
import { useSystemUsage } from "@/hooks/useSystemUsage";
import { fetchSystemHardware, formatGiB, formatGiBShort, type GpuUsage, type SystemHardware } from "@/lib/system";

interface SystemStatusProps {
  onOpenSystemSettings?: () => void;
}

function barColor(ratio: number): string {
  if (ratio >= 0.92) return "bg-danger";
  if (ratio >= 0.8) return "bg-amber-500";
  return "bg-accent";
}

function primaryGpu(gpus: GpuUsage[]): GpuUsage | null {
  if (!gpus.length) return null;
  // Prefer a discrete GPU that reports memory or utilization.
  return (
    gpus.find((g) => g.vendor === "nvidia" && g.memory_total_bytes != null) ??
    gpus.find((g) => g.memory_total_bytes != null) ??
    gpus[0]
  );
}

/** Compact CPU / GPU status line at the bottom of the sidebar with a click-to-open popover. */
export function SystemStatus({ onOpenSystemSettings }: SystemStatusProps) {
  const usage = useSystemUsage(2000);
  const [open, setOpen] = useState(false);
  const [hw, setHw] = useState<SystemHardware | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);

  useClickOutside(rootRef, () => setOpen(false), open);

  useEffect(() => {
    if (!open || hw) return;
    let live = true;
    fetchSystemHardware()
      .then((d) => {
        if (live) setHw(d);
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [open, hw]);

  if (!usage) return null;

  const gpu = primaryGpu(usage.gpus);
  const cpuText = usage.cpu_percent != null ? `${Math.round(usage.cpu_percent)}%` : "—";
  const gpuPctText = gpu?.utilization_percent != null ? `${Math.round(gpu.utilization_percent)}%` : "—";
  const gpuMemRatio =
    gpu?.memory_used_bytes != null && gpu?.memory_total_bytes
      ? gpu.memory_used_bytes / gpu.memory_total_bytes
      : 0;
  const gpuMemWarn = gpuMemRatio >= 0.8;

  return (
    <div ref={rootRef} className="relative mb-1">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-label="System CPU and GPU usage"
        title="Click for CPU, RAM, and GPU details"
        className="flex w-full items-center justify-between gap-1.5 rounded-lg px-2 py-1.5 text-left font-mono text-[11px] text-text-faint transition-colors hover:bg-surface-sunken hover:text-text"
      >
        <span className="truncate">
          CPU <span className="text-text-muted">{cpuText}</span>
          {gpu ? (
            <>
              <span className="mx-1 opacity-50">·</span>
              GPU <span className="text-text-muted">{gpuPctText}</span>
              {gpu.memory_used_bytes != null && gpu.memory_total_bytes != null && (
                <>
                  <span className="mx-1 opacity-50">·</span>
                  <span className={gpuMemWarn ? "text-amber-500" : "text-text-muted"}>
                    {formatGiBShort(gpu.memory_used_bytes)}/{formatGiBShort(gpu.memory_total_bytes)} GB
                  </span>
                </>
              )}
            </>
          ) : (
            usage.ram.used_bytes != null &&
            usage.ram.total_bytes != null && (
              <>
                <span className="mx-1 opacity-50">·</span>
                RAM{" "}
                <span className="text-text-muted">
                  {formatGiBShort(usage.ram.used_bytes)}/{formatGiBShort(usage.ram.total_bytes)} GB
                </span>
              </>
            )
          )}
        </span>
      </button>

      {open && (
        <div className="absolute bottom-full left-0 z-30 mb-2 w-[280px] rounded-xl border border-border bg-bg p-3.5 shadow-[var(--shadow)]">
          {/* CPU */}
          <div>
            <div className="flex items-baseline justify-between gap-2">
              <span className="truncate text-[12.5px] font-medium text-text" title={hw?.cpu.model}>
                CPU
                {hw?.cpu.threads ? (
                  <span className="ml-1.5 font-normal text-text-faint">{hw.cpu.threads} threads</span>
                ) : null}
              </span>
              <span className="shrink-0 font-mono text-[12px] text-text">{cpuText}</span>
            </div>
            {hw?.cpu.model && hw.cpu.model !== "unknown" && (
              <div className="mt-0.5 truncate text-[11px] text-text-faint" title={hw.cpu.model}>
                {hw.cpu.model}
              </div>
            )}
            <div className="mt-1.5 h-[3px] w-full overflow-hidden rounded-full bg-border">
              <div
                className={`h-full rounded-full ${barColor((usage.cpu_percent ?? 0) / 100)}`}
                style={{ width: `${Math.min(100, Math.max(0, usage.cpu_percent ?? 0))}%` }}
              />
            </div>
          </div>

          {/* RAM */}
          <div className="mt-3">
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-[12.5px] text-text-muted">RAM</span>
              <span className="font-mono text-[11.5px] text-text">
                {formatGiB(usage.ram.used_bytes)} / {formatGiB(usage.ram.total_bytes)}
              </span>
            </div>
            {usage.ram.percent != null && (
              <div className="mt-1.5 h-[3px] w-full overflow-hidden rounded-full bg-border">
                <div
                  className={`h-full rounded-full ${barColor(usage.ram.percent / 100)}`}
                  style={{ width: `${Math.min(100, Math.max(0, usage.ram.percent))}%` }}
                />
              </div>
            )}
          </div>

          {/* GPUs */}
          {usage.gpus.length > 0 && (
            <div className="mt-3 space-y-2.5 border-t border-border pt-2.5">
              {usage.gpus.map((g) => {
                const memRatio =
                  g.memory_used_bytes != null && g.memory_total_bytes
                    ? g.memory_used_bytes / g.memory_total_bytes
                    : null;
                return (
                  <div key={g.index}>
                    <div className="flex items-baseline justify-between gap-2">
                      <span className="truncate text-[12.5px] font-medium text-text" title={g.name}>
                        {g.name}
                      </span>
                      <span className="shrink-0 font-mono text-[12px] text-text">
                        {g.utilization_percent != null ? `${Math.round(g.utilization_percent)}%` : "—"}
                      </span>
                    </div>
                    {g.memory_used_bytes != null && g.memory_total_bytes != null && (
                      <>
                        <div className="mt-0.5 flex items-baseline justify-between text-[11.5px] text-text-faint">
                          <span>Memory</span>
                          <span className="font-mono text-text-muted">
                            {formatGiB(g.memory_used_bytes)} / {formatGiB(g.memory_total_bytes)}
                          </span>
                        </div>
                        {memRatio !== null && (
                          <div className="mt-1 h-[3px] w-full overflow-hidden rounded-full bg-border">
                            <div
                              className={`h-full rounded-full ${barColor(memRatio)}`}
                              style={{ width: `${Math.min(100, Math.max(0, memRatio * 100))}%` }}
                            />
                          </div>
                        )}
                      </>
                    )}
                    {g.processes.length > 0 && (
                      <div className="mt-1.5 space-y-0.5 pl-2">
                        {g.processes.slice(0, 4).map((p) => (
                          <div key={p.pid} className="flex items-baseline justify-between gap-2 text-[11px] text-text-faint">
                            <span className="truncate" title={p.display_name}>
                              {p.display_name}
                            </span>
                            <span className="shrink-0 font-mono">{formatGiB(p.memory_bytes)}</span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          {onOpenSystemSettings && (
            <div className="mt-3 border-t border-border pt-2">
              <button
                type="button"
                onClick={() => {
                  setOpen(false);
                  onOpenSystemSettings();
                }}
                className="text-[12px] font-medium text-accent hover:underline"
              >
                Hardware details in Settings →
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

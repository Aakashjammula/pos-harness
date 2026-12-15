import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useSystemUsage } from "@/hooks/useSystemUsage";
import {
  fetchSystemHardware,
  formatGiB,
  formatGiBShort,
  shortGpuName,
  type GpuUsage,
  type SystemHardware,
} from "@/lib/system";
import { LEVEL_TEXT, UsageBar, usageLevel } from "./UsageBar";

interface SystemStatusProps {
  onOpenSystemSettings?: () => void;
}

const POPOVER_WIDTH = 300;

function primaryGpu(gpus: GpuUsage[]): GpuUsage | null {
  if (!gpus.length) return null;
  // Prefer a discrete GPU that reports memory or utilization.
  return (
    gpus.find((g) => g.vendor === "nvidia" && g.memory_total_bytes != null) ??
    gpus.find((g) => g.memory_total_bytes != null) ??
    gpus[0]
  );
}

function pct(v: number | null | undefined): string {
  return v != null ? `${Math.round(v)}%` : "—";
}

function memRatio(used: number | null | undefined, total: number | null | undefined): number | null {
  return used != null && total ? used / total : null;
}

/** One labelled meter row: name on the left, value on the right, bar below. */
function MeterRow({
  label,
  hint,
  value,
  ratio,
}: {
  label: string;
  hint?: string;
  value: string;
  ratio: number | null;
}) {
  return (
    <div>
      <div className="flex items-baseline justify-between gap-3">
        <span className="min-w-0 truncate text-[12.5px] text-text" title={hint ?? label}>
          {label}
          {hint && <span className="ml-1.5 text-[11.5px] text-text-faint">{hint}</span>}
        </span>
        <span className={`shrink-0 font-mono text-[11.5px] ${LEVEL_TEXT[usageLevel(ratio)]}`}>{value}</span>
      </div>
      <UsageBar ratio={ratio} className="mt-1.5" />
    </div>
  );
}

/** Compact CPU / GPU status line at the bottom of the sidebar with a click-to-open popover. */
export function SystemStatus({ onOpenSystemSettings }: SystemStatusProps) {
  const [open, setOpen] = useState(false);
  // The GPUs are queried only while the popover is open: the always-visible
  // line polls CPU and RAM alone, so a laptop GPU can go to sleep.
  const usage = useSystemUsage(2000, true, open);
  const [hw, setHw] = useState<SystemHardware | null>(null);
  const [pos, setPos] = useState<{ left: number; bottom: number } | null>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const popRef = useRef<HTMLDivElement>(null);

  const close = useCallback(() => setOpen(false), []);

  // The popover is portalled to <body> so the sidebar's overflow can't clip
  // it; it sits just above the status line and stays inside the window.
  const place = useCallback(() => {
    const r = buttonRef.current?.getBoundingClientRect();
    if (!r) return;
    const left = Math.max(8, Math.min(r.left, window.innerWidth - POPOVER_WIDTH - 8));
    setPos({ left, bottom: window.innerHeight - r.top + 6 });
  }, []);

  useLayoutEffect(() => {
    if (!open) return;
    place();
    window.addEventListener("resize", place);
    return () => window.removeEventListener("resize", place);
  }, [open, place]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (popRef.current?.contains(t) || buttonRef.current?.contains(t)) return;
      close();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, close]);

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

  const gpu = usage.gpu_live === false ? null : primaryGpu(usage.gpus);
  const gpuMem = gpu ? memRatio(gpu.memory_used_bytes, gpu.memory_total_bytes) : null;
  const ramRatio = usage.ram.percent != null ? usage.ram.percent / 100 : null;
  const cpuRatio = usage.cpu_percent != null ? usage.cpu_percent / 100 : null;

  return (
    <div className="mb-1">
      <button
        ref={buttonRef}
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-label="System CPU and GPU usage"
        title="CPU, memory and GPU"
        className={`flex w-full items-center gap-1.5 rounded-lg px-2 py-1.5 text-left font-mono text-[11px] text-text-faint transition-colors hover:bg-surface-sunken hover:text-text ${
          open ? "bg-surface-sunken text-text" : ""
        }`}
      >
        <span className="truncate">
          CPU <span className={LEVEL_TEXT[usageLevel(cpuRatio)]}>{pct(usage.cpu_percent)}</span>
          {gpu ? (
            <>
              <span className="mx-1 opacity-50">·</span>
              GPU <span className="text-text-muted">{pct(gpu.utilization_percent)}</span>
              {gpuMem != null && (
                <>
                  <span className="mx-1 opacity-50">·</span>
                  <span className={usageLevel(gpuMem) === "ok" ? "text-text-muted" : LEVEL_TEXT[usageLevel(gpuMem)]}>
                    {formatGiBShort(gpu.memory_used_bytes)}/{formatGiBShort(gpu.memory_total_bytes)} GB
                  </span>
                </>
              )}
            </>
          ) : (
            ramRatio != null && (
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

      {open &&
        pos &&
        createPortal(
          <div
            ref={popRef}
            role="dialog"
            aria-label="System usage"
            style={{ left: pos.left, bottom: pos.bottom, width: POPOVER_WIDTH }}
            className="fixed z-50 max-h-[70vh] overflow-y-auto overflow-x-hidden rounded-xl border border-border bg-bg shadow-[var(--shadow)]"
          >
            <div className="space-y-3 p-3.5">
              <div className="text-[11px] font-medium uppercase tracking-wide text-text-faint">This computer</div>
              <MeterRow
                label="CPU"
                hint={hw?.cpu.threads ? `${hw.cpu.threads} threads` : undefined}
                value={pct(usage.cpu_percent)}
                ratio={cpuRatio}
              />
              <MeterRow
                label="Memory"
                value={`${formatGiB(usage.ram.used_bytes)} / ${formatGiB(usage.ram.total_bytes)}`}
                ratio={ramRatio}
              />
            </div>

            {usage.gpus.length > 0 && (
              <div className="space-y-3 border-t border-border p-3.5">
                {usage.gpus.map((g) => {
                  const ratio = memRatio(g.memory_used_bytes, g.memory_total_bytes);
                  return (
                    <div key={g.index} className="space-y-2">
                      <div className="flex items-baseline justify-between gap-3">
                        <span className="min-w-0 truncate text-[12.5px] font-medium text-text" title={g.name}>
                          {shortGpuName(g.name)}
                        </span>
                        <span className="shrink-0 font-mono text-[11.5px] text-text-muted">
                          {g.asleep ? "asleep" : g.utilization_percent != null ? `${Math.round(g.utilization_percent)}% busy` : ""}
                        </span>
                      </div>
                      {ratio != null ? (
                        <MeterRow
                          label="GPU memory"
                          value={`${formatGiB(g.memory_used_bytes)} / ${formatGiB(g.memory_total_bytes)}`}
                          ratio={ratio}
                        />
                      ) : (
                        <div className="text-[11.5px] text-text-faint">Shares system memory · usage not reported</div>
                      )}
                      {g.processes.length > 0 && (
                        <div className="space-y-0.5">
                          {g.processes.slice(0, 3).map((p) => (
                            <div
                              key={p.pid}
                              className="flex items-baseline justify-between gap-3 text-[11.5px] text-text-faint"
                            >
                              <span className="min-w-0 truncate" title={p.display_name}>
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
              <button
                type="button"
                onClick={() => {
                  setOpen(false);
                  onOpenSystemSettings();
                }}
                className="flex w-full items-center justify-between border-t border-border px-3.5 py-2.5 text-[12px] text-text-muted transition-colors hover:bg-surface-sunken hover:text-text"
              >
                <span>Hardware details</span>
                <span aria-hidden>→</span>
              </button>
            )}
          </div>,
          document.body,
        )}
    </div>
  );
}

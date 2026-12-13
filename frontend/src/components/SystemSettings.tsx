import { useCallback, useEffect, useState } from "react";
import { useSystemUsage } from "@/hooks/useSystemUsage";
import { fetchSystemHardware, formatGiB, type SystemHardware } from "@/lib/system";

function backendLabel(b: string): string {
  switch (b) {
    case "cpu":
      return "CPU";
    case "vulkan":
      return "Vulkan";
    case "cuda":
      return "CUDA";
    case "metal":
      return "Metal";
    default:
      return b.toUpperCase();
  }
}

export function SystemSettings() {
  const [hw, setHw] = useState<SystemHardware | null>(null);
  const [loading, setLoading] = useState(true);
  const [rescanning, setRescanning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const usage = useSystemUsage(2000);

  const load = useCallback(async (refresh = false) => {
    if (refresh) setRescanning(true);
    else setLoading(true);
    setError(null);
    try {
      const data = await fetchSystemHardware(refresh);
      setHw(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not read system hardware.");
    } finally {
      setLoading(false);
      setRescanning(false);
    }
  }, []);

  useEffect(() => {
    let live = true;
    fetchSystemHardware(false)
      .then((data) => {
        if (!live) return;
        setHw(data);
        setError(null);
      })
      .catch((e) => {
        if (!live) return;
        setError(e instanceof Error ? e.message : "Could not read system hardware.");
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, []);

  return (
    <div>
      <div className="mb-4 flex items-start justify-between gap-4">
        <div>
          <h2 className="m-0 text-[16px] font-semibold text-text">System</h2>
          <p className="m-0 mt-1 text-[12.5px] text-text-faint">
            Detected CPU, memory, GPUs, and compute backends on this machine.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void load(true)}
          disabled={rescanning || loading}
          className="rounded-lg border border-border px-3 py-1.5 text-[12.5px] font-medium text-text-muted transition-colors hover:border-text-muted hover:text-text disabled:opacity-50"
        >
          {rescanning ? "Scanning…" : "Rescan"}
        </button>
      </div>

      {error && (
        <div role="alert" className="mb-4 rounded-lg border border-danger/40 bg-danger-tint px-3 py-2 text-[13px] text-danger">
          {error}
        </div>
      )}

      {loading && !hw ? (
        <div className="py-6 text-[13px] text-text-faint">Detecting hardware…</div>
      ) : hw ? (
        <div className="space-y-5">
          {/* CPU & RAM */}
          <div className="rounded-xl border border-border bg-surface-sunken/40 px-4">
            <div className="flex items-center justify-between gap-6 border-b border-border py-3.5">
              <div className="grid min-w-0 gap-0.5">
                <span className="text-[13.5px] text-text">CPU</span>
                <span className="text-[12px] text-text-faint">{hw.cpu.model}</span>
              </div>
              <div className="shrink-0 text-right font-mono text-[12.5px] text-text-muted">
                {hw.cpu.cores != null || hw.cpu.threads != null ? (
                  <div>
                    {hw.cpu.cores ?? "?"} cores / {hw.cpu.threads ?? "?"} threads
                  </div>
                ) : null}
                {usage?.cpu_percent != null && (
                  <div className="text-[11.5px] text-text-faint">{Math.round(usage.cpu_percent)}% busy</div>
                )}
              </div>
            </div>

            {(hw.cpu.avx2 !== null || hw.cpu.avx512 !== null) && (
              <div className="flex items-center justify-between gap-6 border-b border-border py-3.5">
                <span className="text-[13.5px] text-text">Vector instructions</span>
                <div className="flex items-center gap-1.5">
                  <span className="rounded-full border border-border px-2 py-0.5 font-mono text-[11px] text-text-muted">
                    AVX2: {hw.cpu.avx2 ? "yes" : "no"}
                  </span>
                  <span className="rounded-full border border-border px-2 py-0.5 font-mono text-[11px] text-text-muted">
                    AVX-512: {hw.cpu.avx512 ? "yes" : "no"}
                  </span>
                </div>
              </div>
            )}

            <div className="flex items-center justify-between gap-6 py-3.5">
              <div className="grid min-w-0 gap-0.5">
                <span className="text-[13.5px] text-text">RAM</span>
                {usage?.ram.used_bytes != null && usage?.ram.total_bytes != null && (
                  <span className="text-[12px] text-text-faint">
                    {formatGiB(usage.ram.used_bytes)} used ({usage.ram.percent != null ? `${Math.round(usage.ram.percent)}%` : "—"})
                  </span>
                )}
              </div>
              <span className="shrink-0 font-mono text-[12.5px] text-text-muted">
                {formatGiB(hw.ram.total_bytes)}
              </span>
            </div>
          </div>

          {/* Backends */}
          <div>
            <h3 className="mb-2 text-[13px] font-medium text-text">Compute backends</h3>
            <div className="flex flex-wrap gap-2">
              {hw.backends.map((b) => (
                <span
                  key={b}
                  className="rounded-full border border-accent-tint bg-accent-tint px-2.5 py-0.5 text-[12px] font-medium text-accent"
                >
                  {backendLabel(b)}
                </span>
              ))}
            </div>
          </div>

          {/* GPUs */}
          <div>
            <h3 className="mb-2 text-[13px] font-medium text-text">GPUs</h3>
            {hw.gpus.length === 0 ? (
              <div className="rounded-xl border border-border bg-surface-sunken/40 px-4 py-3 text-[13px] text-text-faint">
                No GPU detected. Local models will run on CPU.
              </div>
            ) : (
              <div className="space-y-3">
                {hw.gpus.map((g) => {
                  const live = usage?.gpus.find((u) => u.index === g.index);
                  return (
                    <div key={g.index} className="rounded-xl border border-border bg-surface-sunken/40 px-4 py-3.5">
                      <div className="flex items-baseline justify-between gap-4">
                        <div className="min-w-0">
                          <div className="truncate text-[13.5px] font-medium text-text">{g.name}</div>
                          <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[12px] text-text-faint">
                            <span className="uppercase">{g.vendor}</span>
                            {g.driver && <span>Driver {g.driver}</span>}
                            <span>Backend: {backendLabel(g.backend)}</span>
                          </div>
                        </div>
                        <div className="shrink-0 text-right font-mono text-[12.5px] text-text-muted">
                          <div>{g.vram_bytes != null ? formatGiB(g.vram_bytes) : "Shared / unknown"}</div>
                          <div className="text-[11.5px] text-text-faint">
                            {live?.utilization_percent != null ? `${Math.round(live.utilization_percent)}% busy` : "Usage —"}
                          </div>
                        </div>
                      </div>

                      {live && live.memory_used_bytes != null && live.memory_total_bytes != null && (
                        <div className="mt-2.5">
                          <div className="flex items-baseline justify-between text-[11.5px] text-text-faint">
                            <span>VRAM in use</span>
                            <span className="font-mono text-text-muted">
                              {formatGiB(live.memory_used_bytes)} / {formatGiB(live.memory_total_bytes)}
                              {live.memory_free_bytes != null ? ` (${formatGiB(live.memory_free_bytes)} free)` : ""}
                            </span>
                          </div>
                          {live.processes.length > 0 && (
                            <div className="mt-2 space-y-1 border-t border-border/60 pt-2">
                              {live.processes.map((p) => (
                                <div key={p.pid} className="flex items-baseline justify-between gap-2 text-[11.5px] text-text-faint">
                                  <span className="truncate">{p.display_name}</span>
                                  <span className="shrink-0 font-mono">{formatGiB(p.memory_bytes)}</span>
                                </div>
                              ))}
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      ) : null}
    </div>
  );
}

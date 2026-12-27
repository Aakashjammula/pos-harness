import { useCallback, useEffect, useState } from "react";
import { setLiveUsage, useLiveUsage, useSystemUsage } from "@/hooks/useSystemUsage";
import { fetchSystemHardware, formatGiB, shortGpuName, type SystemHardware } from "@/lib/system";
import { Switch } from "./Switch";
import { LEVEL_TEXT, UsageBar, usageLevel } from "./UsageBar";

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
    case "rocm":
      return "ROCm";
    default:
      return b.toUpperCase();
  }
}

export function SystemSettings() {
  const [hw, setHw] = useState<SystemHardware | null>(null);
  const [loading, setLoading] = useState(true);
  const [rescanning, setRescanning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const live = useLiveUsage();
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

  const ramRatio = usage?.ram.percent != null ? usage.ram.percent / 100 : null;
  const cpuRatio = usage?.cpu_percent != null ? usage.cpu_percent / 100 : null;
  const bestBackend = hw ? BACKEND_ORDER.find((b) => hw.backends.includes(b)) : undefined;

  return (
    <div>
      <div className="mb-5 flex items-start justify-between gap-4">
        <div>
          <h2 className="m-0 text-[16px] font-semibold text-text">System</h2>
          <p className="m-0 mt-1 text-[12.5px] text-text-faint">
            {live
              ? "What this computer has, and how busy it is right now. Updates every 2 seconds."
              : "What this computer has. Live usage is off."}
          </p>
        </div>
        <button
          type="button"
          onClick={() => void load(true)}
          disabled={rescanning || loading}
          className="shrink-0 rounded-lg border border-border px-3 py-1.5 text-[12.5px] font-medium text-text-muted transition-colors hover:border-text-muted hover:text-text disabled:opacity-50"
        >
          {rescanning ? "Scanning…" : "Rescan"}
        </button>
      </div>

      <div className="mb-6 flex items-center justify-between gap-6 border-y border-border py-3.5">
        <div className="grid min-w-0 gap-0.5">
          <span className="text-[13.5px] text-text">Live usage</span>
          <span className="text-[12px] text-text-faint">
            Shows CPU, memory and GPU use here and at the bottom of the sidebar. Off stops the regular checks.
          </span>
        </div>
        <Switch on={live} onChange={setLiveUsage} label="Live usage" />
      </div>

      {error && (
        <div role="alert" className="mb-4 rounded-lg border border-danger/40 bg-danger-tint px-3 py-2 text-[13px] text-danger">
          {error}
        </div>
      )}

      {loading && !hw ? (
        <div className="py-6 text-[13px] text-text-faint">Detecting hardware…</div>
      ) : hw ? (
        <div className="space-y-7">
          <Section title="Processor & memory">
            <Row
              title="CPU"
              detail={hw.cpu.model}
              right={
                <Meter
                  value={usage?.cpu_percent != null ? `${Math.round(usage.cpu_percent)}%` : live ? "Not reported" : "—"}
                  sub={hw.cpu.cores != null || hw.cpu.threads != null ? `${hw.cpu.cores ?? "?"} cores · ${hw.cpu.threads ?? "?"} threads` : undefined}
                  ratio={cpuRatio}
                />
              }
            />
            <Row
              title="Memory"
              detail={usage?.ram.used_bytes != null ? `${formatGiB(usage.ram.used_bytes)} in use` : undefined}
              right={<Meter value={formatGiB(hw.ram.total_bytes)} sub="total" ratio={ramRatio} />}
            />
            {(hw.cpu.avx2 !== null || hw.cpu.avx512 !== null) && (
              <Row
                title="Vector instructions"
                detail="Speed up local models on the CPU."
                right={
                  <div className="flex gap-1.5">
                    <Chip on={Boolean(hw.cpu.avx2)}>AVX2</Chip>
                    <Chip on={Boolean(hw.cpu.avx512)}>AVX-512</Chip>
                  </div>
                }
              />
            )}
          </Section>

          <Section title="Graphics">
            {hw.gpus.length === 0 ? (
              <Row title="No GPU found" detail="Local models run on the CPU." />
            ) : (
              hw.gpus.map((g) => {
                const live = usage?.gpus.find((u) => u.index === g.index);
                const ratio =
                  live?.memory_used_bytes != null && live.memory_total_bytes
                    ? live.memory_used_bytes / live.memory_total_bytes
                    : null;
                return (
                  <div key={g.index} className="border-b border-border py-3.5 last:border-b-0">
                    <div className="flex items-start justify-between gap-6">
                      <div className="grid min-w-0 gap-0.5">
                        <span className="truncate text-[13.5px] text-text" title={g.name}>
                          {shortGpuName(g.name)}
                        </span>
                        <span className="text-[12px] text-text-faint">
                          {[
                            live?.utilization_percent != null ? `${Math.round(live.utilization_percent)}% busy` : null,
                            vendorLabel(g.vendor),
                            g.driver ? `driver ${g.driver}` : null,
                            `runs ${backendLabel(g.backend)}`,
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                        </span>
                      </div>
                      {ratio != null ? (
                        <Meter
                          value={`${formatGiB(live?.memory_used_bytes)} / ${formatGiB(live?.memory_total_bytes)}`}
                          sub={`${formatGiB(live?.memory_free_bytes)} free`}
                          ratio={ratio}
                        />
                      ) : (
                        <span className="shrink-0 text-right text-[12px] text-text-faint">
                          {live ? (
                            <>
                              Shares system memory
                              <br />
                              Usage not reported
                            </>
                          ) : (
                            "—"
                          )}
                        </span>
                      )}
                    </div>
                    {live && live.processes.length > 0 && (
                      <div className="mt-3 rounded-lg bg-surface-sunken px-3 py-2">
                        <div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-text-faint">Using this GPU</div>
                        {live.processes.map((p) => (
                          <div key={p.pid} className="flex items-baseline justify-between gap-3 py-0.5 text-[12px] text-text-muted">
                            <span className="min-w-0 truncate">{p.display_name}</span>
                            <span className="shrink-0 font-mono text-[11.5px]">{formatGiB(p.memory_bytes)}</span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </Section>

          <Section title="Compute backends" note="Ways local models can run here. The highlighted one is tried first.">
            <div className="flex flex-wrap gap-1.5 py-3.5">
              {hw.backends.map((b) => (
                <Chip key={b} on={b === bestBackend} accent>
                  {backendLabel(b)}
                </Chip>
              ))}
            </div>
          </Section>
        </div>
      ) : null}
    </div>
  );
}

const BACKEND_ORDER = ["cuda", "metal", "rocm", "vulkan", "cpu"];

function vendorLabel(v: string): string {
  return { nvidia: "NVIDIA", amd: "AMD", intel: "Intel", apple: "Apple" }[v] ?? "Unknown vendor";
}

function Section({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) {
  return (
    <section>
      <h3 className="m-0 text-[13px] font-semibold text-text">{title}</h3>
      {note && <p className="m-0 mt-0.5 text-[12px] text-text-faint">{note}</p>}
      <div className="mt-1 border-t border-border">{children}</div>
    </section>
  );
}

function Row({ title, detail, right }: { title: string; detail?: string; right?: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-6 border-b border-border py-3.5 last:border-b-0">
      <div className="grid min-w-0 gap-0.5">
        <span className="text-[13.5px] text-text">{title}</span>
        {detail && (
          <span className="truncate text-[12px] text-text-faint" title={detail}>
            {detail}
          </span>
        )}
      </div>
      {right}
    </div>
  );
}

/** Value + bar on the right of a row; colour follows the shared usage levels. */
function Meter({ value, sub, ratio }: { value: string; sub?: string; ratio: number | null }) {
  return (
    <div className="w-[200px] shrink-0">
      <div className="flex items-baseline justify-between gap-2">
        <span className="truncate text-[11.5px] text-text-faint">{sub}</span>
        <span className={`shrink-0 font-mono text-[12.5px] ${LEVEL_TEXT[usageLevel(ratio)]}`}>{value}</span>
      </div>
      <UsageBar ratio={ratio} className="mt-1.5" />
    </div>
  );
}

/** Grey information tag; `on` with `accent` marks the active one, `on` alone a supported feature. */
function Chip({ on, accent = false, children }: { on: boolean; accent?: boolean; children: React.ReactNode }) {
  const cls = on && accent
    ? "border-accent/50 bg-accent-tint text-accent"
    : on
      ? "border-border text-text-muted"
      : "border-border text-text-faint line-through decoration-text-faint/60";
  return <span className={`rounded-full border px-2.5 py-0.5 font-mono text-[11.5px] ${cls}`}>{children}</span>;
}

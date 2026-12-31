import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSystemUsage } from "@/hooks/useSystemUsage";
import { fetchSystemHardware, type SystemHardware, type SystemUsage } from "@/lib/system";
import {
  deleteVoiceModel,
  downloadVoiceModel,
  fetchVoiceModels,
  formatBytes,
  LANGUAGE_LABELS,
  type CatalogModel,
  type DownloadProgress,
  type ModelTier,
} from "@/lib/voice";
import { Dropdown } from "./Dropdown";

interface VoiceModelPickerProps {
  /** The model and size in use. */
  selectedId: string;
  selectedQuant: string | null;
  language: string;
  /** Downloads need the voice runtime; without it the list is still shown. */
  runtimeReady: boolean;
  onUse: (modelId: string, quant: string) => void;
  /** Called after a download or delete, so the page can refresh its status. */
  onChanged?: () => void;
}

type Filter = "recommended" | "all" | "streaming";

const TIER_ORDER: ModelTier[] = ["low", "mid", "high", "very_high"];

const TIER_LABEL: Record<ModelTier, string> = {
  low: "Any computer",
  mid: "16 GB RAM",
  high: "GPU",
  very_high: "Big GPU",
};

const GIB = 1024 ** 3;

/** What this computer can run comfortably, from RAM and the free memory of its best GPU. */
function machineTier(hw: SystemHardware | null, usage: SystemUsage | null): ModelTier {
  // A GPU that is asleep (or wasn't asked) reports no free memory; it will
  // have all of it when woken, so count its total from the hardware scan.
  const totalOf = (index: number) => hw?.gpus.find((h) => h.index === index)?.vram_bytes ?? 0;
  const freeVram = Math.max(
    0,
    ...(usage?.gpus ?? [])
      .filter((g) => g.vendor !== "intel")
      .map((g) => g.memory_free_bytes ?? (g.asleep || usage?.gpu_live === false ? totalOf(g.index) : 0)),
  );
  const ram = hw?.ram.total_bytes ?? usage?.ram.total_bytes ?? 0;
  if (freeVram >= 12 * GIB) return "very_high";
  if (freeVram >= 4 * GIB) return "high";
  if (ram >= 12 * GIB) return "mid";
  return "low";
}

// Best final-pass model per tier, in order of preference; the first that
// supports the chosen language wins.
const PREFERRED: Record<ModelTier, string[]> = {
  low: ["tinyasr-en", "moonshine-streaming-small", "sensevoice-small", "qwen3-asr-0.6b"],
  mid: ["cohere-transcribe-2.0-nano", "qwen3-asr-0.6b", "parakeet-tdt-0.6b-v3", "whisper-large-v3-turbo"],
  high: ["cohere-transcribe-2.0-nano", "qwen3-asr-1.7b", "nemotron-3.5-asr-streaming-0.6b", "whisper-large-v3-turbo"],
  very_high: ["cohere-transcribe-2.0-nano", "cohere-transcribe-2.0", "qwen3-asr-1.7b", "whisper-large-v3-turbo"],
};

function recommendedId(models: CatalogModel[], tier: ModelTier, language: string): string | null {
  const byId = new Map(models.map((m) => [m.id, m]));
  const fits = (m: CatalogModel | undefined) => m && (language === "auto" || m.languages.includes(language));
  for (const id of PREFERRED[tier]) if (fits(byId.get(id))) return id;
  // Nothing preferred covers the language: the smallest fitting model that does.
  const ok = models.filter((m) => fits(m) && TIER_ORDER.indexOf(m.tier) <= TIER_ORDER.indexOf(tier));
  return ok[0]?.id ?? null;
}

/** Choose, download and delete local speech models and their sizes. */
export function VoiceModelPicker({
  selectedId,
  selectedQuant,
  language,
  runtimeReady,
  onUse,
  onChanged,
}: VoiceModelPickerProps) {
  const [models, setModels] = useState<CatalogModel[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>("recommended");
  const [hw, setHw] = useState<SystemHardware | null>(null);
  const usage = useSystemUsage(5000, true, true, true);
  // The size shown in each row's dropdown, before it is used.
  const [quantFor, setQuantFor] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<{ key: string; progress: DownloadProgress | null } | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    try {
      setModels(await fetchVoiceModels());
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not load models.");
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sets state after an await
    void load();
    fetchSystemHardware()
      .then(setHw)
      .catch(() => {});
    return () => abortRef.current?.abort();
  }, [load]);

  const tier = machineTier(hw, usage);
  const recommended = useMemo(() => (models ? recommendedId(models, tier, language) : null), [models, tier, language]);

  if (!models) {
    return <div className="text-[12px] text-text-faint">{err ?? "Loading models…"}</div>;
  }

  const shown = models.filter((m) => {
    if (filter === "streaming") return m.streaming;
    if (filter === "recommended") {
      const installed = m.variants.some((v) => v.installed);
      return m.id === recommended || m.id === selectedId || installed;
    }
    return true;
  });

  const download = async (m: CatalogModel, quant: string) => {
    const key = `${m.id}:${quant}`;
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setErr(null);
    setBusy({ key, progress: null });
    try {
      await downloadVoiceModel((p) => setBusy({ key, progress: p }), ctrl.signal, { modelId: m.id, quant });
      await load();
      onChanged?.();
    } catch (e) {
      if (!ctrl.signal.aborted) setErr(e instanceof Error ? e.message : "Download failed.");
    } finally {
      setBusy(null);
      abortRef.current = null;
    }
  };

  const remove = async (m: CatalogModel, quant: string) => {
    setErr(null);
    try {
      await deleteVoiceModel({ modelId: m.id, quant });
      await load();
      onChanged?.();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not delete the model.");
    }
  };

  return (
    <div>
      <div className="mb-2 flex items-center justify-between gap-2">
        <div role="tablist" className="inline-flex rounded-lg border border-border bg-surface-sunken p-0.5">
          {(
            [
              ["recommended", "For this computer"],
              ["all", `All ${models.length}`],
              ["streaming", "Live drafts"],
            ] as [Filter, string][]
          ).map(([f, label]) => (
            <button
              key={f}
              type="button"
              role="tab"
              aria-selected={filter === f}
              onClick={() => setFilter(f)}
              className={`rounded-md px-2.5 py-1 text-[12px] transition-colors ${
                filter === f ? "bg-bg font-medium text-text shadow-xs" : "text-text-muted hover:text-text"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        <span className="text-[11.5px] text-text-faint" title="From RAM and free GPU memory">
          This computer: {TIER_LABEL[tier]}
        </span>
      </div>

      {err && (
        <div role="alert" className="mb-2 rounded-lg border border-danger/40 bg-danger-tint px-3 py-2 text-[12px] text-danger">
          {err}
        </div>
      )}

      <div className="rounded-xl border border-border">
        {shown.map((m) => {
          const isSelected = m.id === selectedId;
          const quant = quantFor[m.id] ?? (isSelected ? selectedQuant : null) ?? m.default_quant;
          const variant = m.variants.find((v) => v.quant === quant) ?? m.variants[0];
          const key = `${m.id}:${variant.quant}`;
          const inUse = isSelected && (selectedQuant ?? m.default_quant) === variant.quant;
          const tooBig = TIER_ORDER.indexOf(m.tier) > TIER_ORDER.indexOf(tier);
          const noLang = language !== "auto" && !m.languages.includes(language);
          const rowBusy = busy?.key === key;
          const options = m.variants.map((v) => v.quant);
          const labels = Object.fromEntries(
            m.variants.map((v) => [v.quant, `${v.quant} · ${formatBytes(v.size_bytes)}${v.installed ? " ✓" : ""}`]),
          );
          const hints = Object.fromEntries(
            m.variants.map((v) => [v.quant, `${quantHint(v.quant, m.default_quant)}${v.installed ? " · downloaded" : ""}`]),
          );

          return (
            <div
              key={m.id}
              className={`border-b border-border px-3 py-2.5 first:rounded-t-xl last:rounded-b-xl last:border-b-0 ${inUse ? "bg-accent-tint/40" : ""}`}
            >
              <div className="flex items-start gap-3">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[13px] font-medium text-text">{m.label}</span>
                    {m.id === recommended && <Tag tone="ok">Recommended</Tag>}
                    {m.streaming && <Tag tone="info">Live draft</Tag>}
                    <Tag tone={tooBig ? "warn" : "info"}>{TIER_LABEL[m.tier]}</Tag>
                    {noLang && <Tag tone="warn">No {LANGUAGE_LABELS[language] ?? language}</Tag>}
                    {m.license_custom && <Tag tone="warn">Custom licence</Tag>}
                  </div>
                  <div className="mt-0.5 text-[11.5px] text-text-faint">
                    {m.notes} · {m.languages.length === 1 ? (LANGUAGE_LABELS[m.languages[0]] ?? m.languages[0]) : `${m.languages.length} languages`} ·{" "}
                    {m.license}
                  </div>
                </div>

                <div className="flex shrink-0 items-center gap-1.5">
                  <Dropdown
                    value={variant.quant}
                    options={options}
                    labels={labels}
                    hints={hints}
                    chevron
                    onChange={(q) => setQuantFor((prev) => ({ ...prev, [m.id]: q }))}
                    triggerClassName="border border-border bg-surface-sunken px-2 py-1 text-left font-mono text-[11.5px] text-text"
                  />
                  {variant.installed ? (
                    <>
                      <button
                        type="button"
                        disabled={inUse}
                        onClick={() => onUse(m.id, variant.quant)}
                        className="rounded-lg border border-border px-2.5 py-1 text-[12px] font-medium text-text hover:border-text-muted disabled:border-transparent disabled:text-accent"
                      >
                        {inUse ? "In use" : "Use"}
                      </button>
                      <button
                        type="button"
                        onClick={() => void remove(m, variant.quant)}
                        aria-label={`Delete ${m.label} ${variant.quant}`}
                        title="Delete this size"
                        className="rounded-lg border border-border px-2 py-1 text-[12px] text-text-muted hover:border-danger hover:text-danger"
                      >
                        ✕
                      </button>
                    </>
                  ) : rowBusy ? (
                    <button
                      type="button"
                      onClick={() => abortRef.current?.abort()}
                      className="rounded-lg border border-border px-2.5 py-1 text-[12px] text-text-muted hover:text-text"
                    >
                      Cancel
                    </button>
                  ) : (
                    <button
                      type="button"
                      disabled={!runtimeReady || busy !== null}
                      onClick={() => void download(m, variant.quant)}
                      title={runtimeReady ? undefined : "Install the voice runtime first"}
                      className="rounded-lg bg-accent px-2.5 py-1 text-[12px] font-medium text-white hover:bg-accent-hover disabled:opacity-40"
                    >
                      Download
                    </button>
                  )}
                </div>
              </div>

              {rowBusy && (
                <div className="mt-2">
                  <div className="flex justify-between text-[11px] text-text-faint">
                    <span>
                      {busy?.progress?.status === "verifying"
                        ? "Checking the file…"
                        : `${formatBytes(busy?.progress?.downloaded_bytes ?? 0)} of ${formatBytes(variant.size_bytes)}`}
                    </span>
                    <span className="font-mono">{Math.round(busy?.progress?.percent ?? 0)}%</span>
                  </div>
                  <div className="mt-1 h-1 w-full overflow-hidden rounded-full bg-border">
                    <div
                      className="h-full rounded-full bg-accent transition-all"
                      style={{ width: `${Math.min(100, busy?.progress?.percent ?? 0)}%` }}
                    />
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>
      {filter === "recommended" && (
        <button
          type="button"
          onClick={() => setFilter("all")}
          className="mt-2 text-[12px] text-text-muted hover:text-text"
        >
          Show all {models.length} models →
        </button>
      )}
    </div>
  );
}

/** What a size means, in plain words. Smaller sizes round the weights more. */
function quantHint(quant: string, defaultQuant: string): string {
  const q = quant.toUpperCase();
  const base =
    q.startsWith("Q4")
      ? "Smallest, a little less accurate"
      : q.startsWith("Q5")
        ? "Small, close to full accuracy"
        : q.startsWith("Q6")
          ? "Nearly full accuracy"
          : q.startsWith("Q8")
            ? "Full accuracy for everyday use"
            : q === "F16" || q === "BF16"
              ? "Original weights, twice the size"
              : q === "F32"
                ? "Original weights, largest; no gain over F16"
                : "";
  return q === defaultQuant.toUpperCase() ? `${base} (default)` : base;
}

function Tag({ tone, children }: { tone: "ok" | "warn" | "info"; children: React.ReactNode }) {
  const cls =
    tone === "ok"
      ? "bg-accent-tint text-accent"
      : tone === "warn"
        ? "bg-warn-tint text-warn"
        : "border border-border text-text-faint";
  return <span className={`rounded-full px-1.5 py-px text-[10.5px] font-medium ${cls}`}>{children}</span>;
}

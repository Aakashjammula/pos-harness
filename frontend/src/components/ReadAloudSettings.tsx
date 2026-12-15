import { useCallback, useEffect, useRef, useState } from "react";
import { fetchHfStatus } from "@/lib/hf";
import {
  deleteTtsModel,
  downloadTtsModel,
  fetchTtsModels,
  fetchTtsStatus,
  fetchTtsVoices,
  readAloud,
  saveTtsSettings,
  useReadAloud,
  type TtsModel,
  type TtsStatus,
  type TtsVoice,
} from "@/lib/tts";
import { formatBytes, type DownloadProgress } from "@/lib/voice";
import { Dropdown } from "./Dropdown";

const PREVIEW_KEY = "__tts_preview__";
const PREVIEW_TEXT = "Hi! This is how I'll read replies to you.";

/** Settings → Voice → Read aloud: model, size, voice and speed. */
export function ReadAloudSettings() {
  const [status, setStatus] = useState<TtsStatus | null>(null);
  const [models, setModels] = useState<TtsModel[] | null>(null);
  const [voices, setVoices] = useState<TtsVoice[]>([]);
  const [hfLoggedIn, setHfLoggedIn] = useState(false);
  const [quantFor, setQuantFor] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<{ key: string; progress: DownloadProgress | null } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const preview = useReadAloud(PREVIEW_KEY);

  const load = useCallback(async () => {
    try {
      const [st, ms] = await Promise.all([fetchTtsStatus(), fetchTtsModels()]);
      setStatus(st);
      setModels(ms);
      const v = await fetchTtsVoices(st.model.id);
      setVoices(v.voices);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not load read aloud.");
    }
    fetchHfStatus()
      .then((h) => setHfLoggedIn(h.logged_in && !h.error))
      .catch(() => {});
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sets state after an await
    void load();
    return () => abortRef.current?.abort();
  }, [load]);

  const update = async (patch: Parameters<typeof saveTtsSettings>[0]) => {
    setErr(null);
    try {
      await saveTtsSettings(patch);
      await load();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not save.");
    }
  };

  const download = async (m: TtsModel, quant: string) => {
    const key = `${m.id}:${quant}`;
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setErr(null);
    setBusy({ key, progress: null });
    try {
      await downloadTtsModel(m.id, quant, (p) => setBusy({ key, progress: p }), ctrl.signal);
      await load();
    } catch (e) {
      if (!ctrl.signal.aborted) setErr(e instanceof Error ? e.message : "Download failed.");
    } finally {
      setBusy(null);
      abortRef.current = null;
    }
  };

  const remove = async (m: TtsModel, quant: string) => {
    setErr(null);
    try {
      await deleteTtsModel(m.id, quant);
      await load();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not delete.");
    }
  };

  if (!status || !models) {
    return (
      <div className="border-t border-border pt-5 text-[12px] text-text-faint">{err ?? "Loading read aloud…"}</div>
    );
  }

  const selected = status.model;
  const voice = status.settings.voice && voices.some((v) => v.id === status.settings.voice)
    ? status.settings.voice
    : (selected.default_voice ?? voices[0]?.id ?? "");

  return (
    <div className="border-t border-border pt-5">
      <div className="text-[13.5px] font-medium text-text">Read aloud</div>
      <p className="m-0 mt-0.5 mb-3 text-[12px] text-text-faint">
        The 🔊 button under a reply reads it with a voice that runs on this computer. Code isn&apos;t read.
      </p>

      {!status.installed && (
        <div className="mb-3 rounded-lg border border-warn/40 bg-warn-tint px-3 py-2 text-[12px] text-text">
          The read-aloud engines aren&apos;t installed. Run <code className="font-mono">{status.install_command}</code>{" "}
          and restart pos.
        </div>
      )}

      {err && (
        <div role="alert" className="mb-2 rounded-lg border border-danger/40 bg-danger-tint px-3 py-2 text-[12px] text-danger">
          {err}
        </div>
      )}

      <div className="rounded-xl border border-border">
        {models.map((m) => {
          const isSelected = m.id === selected.id;
          const quant = quantFor[m.id] ?? (isSelected ? selected.quant : m.default_quant);
          const variant = m.variants.find((v) => v.quant === quant) ?? m.variants[0];
          const key = `${m.id}:${variant.quant}`;
          const inUse = isSelected && selected.quant === variant.quant;
          const rowBusy = busy?.key === key;
          const needsLogin = m.gated && !hfLoggedIn;
          return (
            <div
              key={m.id}
              className={`border-b border-border px-3 py-2.5 first:rounded-t-xl last:rounded-b-xl last:border-b-0 ${
                inUse ? "bg-accent-tint/40" : ""
              }`}
            >
              <div className="flex items-start gap-3">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[13px] font-medium text-text">{m.label}</span>
                    {m.id === models[0].id && <Tag tone="ok">Default</Tag>}
                    {m.streaming && <Tag tone="info">Streams</Tag>}
                    {m.license_custom && (
                      <Tag tone="warn">{m.license.startsWith("CC-BY-NC") ? "Non-commercial" : m.license}</Tag>
                    )}
                    {needsLogin && <Tag tone="warn">Needs Hugging Face login</Tag>}
                  </div>
                  <div className="mt-0.5 text-[11.5px] text-text-faint">
                    {m.notes} · {m.languages.length === 1 ? "English" : `${m.languages.length} languages`}
                    {m.gated && (
                      <>
                        {" · "}
                        <a
                          href={`https://huggingface.co/${m.repo}`}
                          target="_blank"
                          rel="noreferrer"
                          className="text-accent underline"
                        >
                          accept terms
                        </a>
                      </>
                    )}
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-1.5">
                  {m.variants.length > 1 ? (
                    <Dropdown
                      value={variant.quant}
                      options={m.variants.map((v) => v.quant)}
                      labels={Object.fromEntries(
                        m.variants.map((v) => [v.quant, `${v.quant} · ${formatBytes(v.size_bytes)}${v.installed ? " ✓" : ""}`]),
                      )}
                      chevron
                      onChange={(q) => setQuantFor((prev) => ({ ...prev, [m.id]: q }))}
                      triggerClassName="border border-border bg-surface-sunken px-2 py-1 text-left font-mono text-[11.5px] text-text"
                    />
                  ) : (
                    <span className="px-1 font-mono text-[11.5px] text-text-faint">{formatBytes(variant.size_bytes)}</span>
                  )}
                  {variant.installed ? (
                    <>
                      <button
                        type="button"
                        disabled={inUse}
                        onClick={() => void update({ model: m.id, quant: variant.quant, voice: null })}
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
                      disabled={!status.installed || busy !== null || needsLogin}
                      onClick={() => void download(m, variant.quant)}
                      title={needsLogin ? "Log in to Hugging Face first (above)" : undefined}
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
                      {formatBytes(busy?.progress?.downloaded_bytes ?? 0)} of {formatBytes(variant.size_bytes)}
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

      {selected.ready && (
        <div className="mt-3 flex flex-wrap items-end gap-4">
          <div>
            <div className="mb-1 text-[12px] text-text-muted">Voice</div>
            <div className="flex items-center gap-1.5">
              <Dropdown
                value={voice}
                options={voices.map((v) => v.id)}
                labels={Object.fromEntries(voices.map((v) => [v.id, v.label]))}
                hints={Object.fromEntries(
                  voices.map((v) => [v.id, [v.locale, v.gender, v.description].filter(Boolean).join(" · ")]),
                )}
                chevron
                onChange={(v) => void update({ voice: v })}
                triggerClassName="min-w-[150px] border border-border bg-surface-sunken px-2.5 py-1.5 text-left text-[12.5px] text-text"
              />
              <button
                type="button"
                onClick={() =>
                  preview.state === "loading" || preview.state === "playing"
                    ? readAloud.stop()
                    : readAloud.play(PREVIEW_KEY, PREVIEW_TEXT)
                }
                className="rounded-lg border border-border px-2.5 py-1.5 text-[12px] text-text hover:border-text-muted"
              >
                {preview.state === "loading" ? "…" : preview.state === "playing" ? "■ Stop" : "▶ Preview"}
              </button>
            </div>
          </div>
          {selected.speed_control && (
            <label className="block">
              <div className="mb-1 text-[12px] text-text-muted">
                Speed <span className="font-mono">{status.settings.speed.toFixed(2)}×</span>
              </div>
              <input
                type="range"
                min={0.5}
                max={2}
                step={0.05}
                defaultValue={status.settings.speed}
                onPointerUp={(e) => void update({ speed: Number((e.target as HTMLInputElement).value) })}
                onKeyUp={(e) => void update({ speed: Number((e.target as HTMLInputElement).value) })}
                className="w-40 accent-[var(--accent)]"
              />
            </label>
          )}
        </div>
      )}
      {preview.state === "error" && preview.error && (
        <div role="alert" className="mt-2 text-[12px] text-danger">
          {preview.error}
        </div>
      )}
    </div>
  );
}

function Tag({ tone, children }: { tone: "ok" | "warn" | "info"; children: React.ReactNode }) {
  const cls =
    tone === "ok" ? "bg-accent-tint text-accent" : tone === "warn" ? "bg-warn-tint text-warn" : "border border-border text-text-faint";
  return <span className={`rounded-full px-1.5 py-px text-[10.5px] font-medium ${cls}`}>{children}</span>;
}

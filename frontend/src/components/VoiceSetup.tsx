import { useCallback, useEffect, useRef, useState } from "react";
import { useSystemUsage } from "@/hooks/useSystemUsage";
import { useVoiceInput } from "@/hooks/useVoiceInput";
import { formatGiB } from "@/lib/system";
import {
  deleteVoiceModel,
  deleteVoiceRecordings,
  downloadVoiceModel,
  fetchVoiceSettings,
  fetchVoiceStatus,
  formatBytes,
  hasBrowserSpeechRecognition,
  LANGUAGE_LABELS,
  saveVoiceSettings,
  type DownloadProgress,
  type VoiceDevicePref,
  type VoiceMode,
  type VoiceSettings,
  type VoiceSource,
  type VoiceStatus,
} from "@/lib/voice";

interface VoiceSetupProps {
  /** "modal" = first-click setup dialog; "settings" = embedded in Settings -> Voice. */
  variant: "modal" | "settings";
  reason?: string | null;
  onClose?: () => void;
  onReady?: () => void;
}

export function VoiceSetup({ variant, reason, onClose, onReady }: VoiceSetupProps) {
  const [settings, setSettings] = useState<VoiceSettings | null>(null);
  const [status, setStatus] = useState<VoiceStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);
  const [progress, setProgress] = useState<DownloadProgress | null>(null);
  const [copiedCmd, setCopiedCmd] = useState<string | null>(null);
  const [deletingRecs, setDeletingRecs] = useState(false);
  const [testOutput, setTestOutput] = useState<{ text: string; meta: string } | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const sysUsage = useSystemUsage(2500);
  const browserSupported = hasBrowserSpeechRecognition();

  const reload = useCallback(async () => {
    try {
      const [cfg, st] = await Promise.all([fetchVoiceSettings(), fetchVoiceStatus()]);
      setSettings(cfg);
      setStatus(st);
      setErr(null);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not load voice settings.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let live = true;
    Promise.all([fetchVoiceSettings(), fetchVoiceStatus()])
      .then(([cfg, st]) => {
        if (!live) return;
        setSettings(cfg);
        setStatus(st);
        setErr(null);
      })
      .catch((e) => {
        if (!live) return;
        setErr(e instanceof Error ? e.message : "Could not load voice settings.");
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
      abortRef.current?.abort();
    };
  }, []);

  const update = useCallback(async (patch: Partial<VoiceSettings>) => {
    setErr(null);
    try {
      const next = await saveVoiceSettings(patch);
      setSettings(next);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not save voice setting.");
    }
  }, []);

  const handleDownload = useCallback(async () => {
    setErr(null);
    setDownloading(true);
    setProgress({ status: "downloading", percent: 0 });
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    try {
      await downloadVoiceModel((p) => setProgress(p), ctrl.signal);
      await reload();
    } catch (e) {
      if (!ctrl.signal.aborted) {
        setErr(e instanceof Error ? e.message : "Download failed.");
      }
    } finally {
      setDownloading(false);
      abortRef.current = null;
    }
  }, [reload]);

  const handleDeleteModel = useCallback(async () => {
    setErr(null);
    try {
      await deleteVoiceModel();
      setProgress(null);
      await reload();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not delete model.");
    }
  }, [reload]);

  const handleDeleteRecordings = useCallback(async () => {
    setDeletingRecs(true);
    setErr(null);
    try {
      const res = await deleteVoiceRecordings();
      setStatus((prev) => (prev ? { ...prev, recordings: res.recordings } : prev));
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not delete recordings.");
    } finally {
      setDeletingRecs(false);
    }
  }, []);

  const testVoice = useVoiceInput({
    isTest: true,
    overrideSettings: settings ?? undefined,
    onTranscript: (text, meta) => {
      setTestOutput({
        text,
        meta: meta ? `${meta.seconds}s on ${meta.device}` : "Browser speech",
      });
    },
  });

  // Find primary GPU memory info from Part 1 (System Monitor) to warn if tight.
  const gpuWithMem = sysUsage?.gpus.find((g) => g.memory_total_bytes != null && g.memory_free_bytes != null);
  const vramNeedBytes = status?.model.vram_estimate_bytes ?? 750_000_000;
  const gpuFreeBytes = gpuWithMem?.memory_free_bytes ?? null;
  const gpuTight = gpuFreeBytes != null && gpuFreeBytes < vramNeedBytes + 200_000_000;
  const gpuDevices = status?.devices.filter((d) => d.type === "gpu") ?? [];

  const chosenSource: VoiceSource = settings?.source ?? (variant === "modal" ? "local" : null);
  const isLocal = chosenSource === "local" || chosenSource === null;

  const canFinishModal =
    settings?.source === "browser" ||
    (settings?.source === "local" && Boolean(status?.extra_installed) && Boolean(status?.model.installed));

  const copyCommand = (cmd: string) => {
    void navigator.clipboard?.writeText(cmd);
    setCopiedCmd(cmd);
    window.setTimeout(() => setCopiedCmd(null), 1500);
  };

  const content = (
    <div className="space-y-5">
      {variant === "settings" && (
        <div>
          <h2 className="m-0 text-[16px] font-semibold text-text">Voice</h2>
          <p className="m-0 mt-1 text-[12.5px] text-text-faint">
            Turn speech into text in the message box. Text is never sent automatically.
          </p>
        </div>
      )}

      {reason && (
        <div className="rounded-lg border border-border bg-surface-sunken px-3 py-2 text-[12.5px] text-text-muted">
          {reason}
        </div>
      )}

      {err && (
        <div role="alert" className="rounded-lg border border-danger/40 bg-danger-tint px-3 py-2 text-[12.5px] text-danger">
          {err}
        </div>
      )}

      {loading || !settings || !status ? (
        <div className="py-6 text-[13px] text-text-faint">Loading voice settings…</div>
      ) : (
        <>
          {/* 1. Where */}
          <div>
            <div className="mb-2 text-[13px] font-medium text-text">1. Where speech is transcribed</div>
            <div className="grid gap-2 sm:grid-cols-2">
              <button
                type="button"
                onClick={() => void update({ source: "local" })}
                className={`rounded-xl border p-3 text-left transition-colors ${
                  settings.source === "local"
                    ? "border-accent bg-accent-tint/50"
                    : "border-border bg-surface-sunken/40 hover:border-text-muted"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13.5px] font-medium text-text">On this computer</span>
                  <span className="rounded-full border border-accent-tint bg-accent-tint px-2 py-0.5 text-[10.5px] text-accent">
                    Private
                  </span>
                </div>
                <p className="m-0 mt-1 text-[12px] text-text-faint">
                  Runs locally with transcribe.cpp. Your voice never leaves this machine.
                </p>
              </button>

              {browserSupported && (
                <button
                  type="button"
                  onClick={() => void update({ source: "browser" })}
                  className={`rounded-xl border p-3 text-left transition-colors ${
                    settings.source === "browser"
                      ? "border-accent bg-accent-tint/50"
                      : "border-border bg-surface-sunken/40 hover:border-text-muted"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[13.5px] font-medium text-text">Browser speech</span>
                    <span className="rounded-full border border-border px-2 py-0.5 text-[10.5px] text-text-faint">
                      No download
                    </span>
                  </div>
                  <p className="m-0 mt-1 text-[12px] text-text-faint">
                    Built into your browser with live text. Chrome and Edge send audio to Google or Microsoft.
                  </p>
                </button>
              )}
            </div>
            {settings.source === "browser" && (
              <div className="mt-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[12px] text-amber-700 dark:text-amber-300">
                Privacy note: Chrome and Edge stream your voice to Google/Microsoft servers when using browser speech.
              </div>
            )}
          </div>

          {/* 2. Local model + extra */}
          {isLocal && (
            <div className="rounded-xl border border-border bg-surface-sunken/40 p-4">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <div className="text-[13px] font-medium text-text">2. Local model</div>
                  <div className="mt-1 text-[13.5px] text-text">{status.model.label}</div>
                  <div className="mt-0.5 text-[12px] text-text-faint">
                    {formatBytes(status.model.size_bytes)} · {status.model.languages.length} languages · {status.model.license}
                  </div>
                </div>
                {status.model.installed ? (
                  <div className="flex items-center gap-2">
                    <span className="rounded-full border border-accent-tint bg-accent-tint px-2.5 py-0.5 text-[11.5px] text-accent">
                      Installed
                    </span>
                    <button
                      type="button"
                      onClick={() => void handleDeleteModel()}
                      className="rounded-lg border border-border px-2.5 py-1 text-[12px] text-text-muted hover:border-danger hover:text-danger"
                    >
                      Delete
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    onClick={() => void handleDownload()}
                    disabled={downloading}
                    className="rounded-lg bg-text px-3 py-1.5 text-[12.5px] font-medium text-bg transition-opacity hover:opacity-85 disabled:opacity-50"
                  >
                    {downloading ? "Downloading…" : "Download"}
                  </button>
                )}
              </div>

              {downloading && progress && (
                <div className="mt-3">
                  <div className="flex items-baseline justify-between text-[11.5px] text-text-faint">
                    <span>
                      {progress.status === "verifying"
                        ? "Verifying SHA-256…"
                        : `Downloading… ${formatBytes(progress.downloaded_bytes ?? 0)} / ${formatBytes(progress.total_bytes ?? status.model.size_bytes)}`}
                    </span>
                    <span className="font-mono">{Math.round(progress.percent ?? 0)}%</span>
                  </div>
                  <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-border">
                    <div
                      className="h-full rounded-full bg-accent transition-all"
                      style={{ width: `${Math.min(100, Math.max(0, progress.percent ?? 0))}%` }}
                    />
                  </div>
                </div>
              )}

              {!status.extra_installed && (
                <div className="mt-3 rounded-lg border border-border bg-bg p-3">
                  <div className="text-[12.5px] font-medium text-text">Install the voice runtime</div>
                  <p className="m-0 mt-1 text-[12px] text-text-faint">
                    pos keeps speech dependencies optional (~23 MB, CPU + Vulkan). Run one of these commands, then restart pos:
                  </p>
                  <div className="mt-2 space-y-1.5">
                    {Object.entries(status.install_commands).map(([k, cmd]) => (
                      <div key={k} className="flex items-center justify-between gap-2 rounded-md border border-border bg-surface-sunken px-2.5 py-1.5 font-mono text-[11.5px] text-text">
                        <span className="truncate">{cmd}</span>
                        <button
                          type="button"
                          onClick={() => copyCommand(cmd)}
                          className="shrink-0 text-[11px] text-accent hover:underline"
                        >
                          {copiedCmd === cmd ? "Copied" : "Copy"}
                        </button>
                      </div>
                    ))}
                  </div>
                  <button
                    type="button"
                    onClick={() => void reload()}
                    className="mt-2.5 rounded-md border border-border px-2.5 py-1 text-[12px] text-text-muted hover:text-text"
                  >
                    Re-check
                  </button>
                </div>
              )}
            </div>
          )}

          {/* 3. Device */}
          {isLocal && (
            <div>
              <div className="mb-2 text-[13px] font-medium text-text">3. Device</div>
              <div className="inline-flex rounded-lg border border-border bg-surface-sunken p-0.5">
                {(["auto", "cpu", "gpu"] as VoiceDevicePref[]).map((d) => (
                  <button
                    key={d}
                    type="button"
                    onClick={() => void update({ device: d })}
                    className={`rounded-md px-3 py-1 text-[12.5px] capitalize transition-colors ${
                      settings.device === d ? "bg-bg font-medium text-text shadow-xs" : "text-text-muted hover:text-text"
                    }`}
                  >
                    {d === "auto" ? "Auto" : d.toUpperCase()}
                  </button>
                ))}
              </div>

              {status.devices.length > 0 && (
                <div className="mt-2 text-[12px] text-text-faint">
                  Detected:{" "}
                  {status.devices
                    .map((d) => (d.type === "gpu" ? `${d.backend.toUpperCase()}: ${d.name}` : d.name))
                    .join(" · ")}
                </div>
              )}

              {gpuWithMem && (
                <div
                  className={`mt-2 rounded-lg border px-3 py-2 text-[12px] ${
                    gpuTight
                      ? "border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300"
                      : "border-border bg-surface-sunken/50 text-text-muted"
                  }`}
                >
                  <span>
                    GPU free: <span className="font-mono">{formatGiB(gpuFreeBytes)}</span> · Cohere Nano needs ~
                    {formatGiB(vramNeedBytes)}.
                  </span>
                  {gpuTight && (
                    <span className="ml-1">
                      GPU memory is tight —{" "}
                      {settings.device !== "cpu" ? (
                        <button
                          type="button"
                          onClick={() => void update({ device: "cpu" })}
                          className="font-medium underline"
                        >
                          switch to CPU
                        </button>
                      ) : (
                        "CPU is selected."
                      )}
                    </span>
                  )}
                </div>
              )}

              {settings.device === "gpu" && status.extra_installed && gpuDevices.length === 0 && (
                <div className="mt-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[12px] text-amber-700 dark:text-amber-300">
                  No GPU backend was found by transcribe.cpp.{" "}
                  <button type="button" onClick={() => void update({ device: "cpu" })} className="font-medium underline">
                    Use CPU instead
                  </button>
                </div>
              )}
            </div>
          )}

          {/* 4. Language & Mode */}
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="voice-lang" className="mb-1.5 block text-[13px] font-medium text-text">
                4. Language
              </label>
              <select
                id="voice-lang"
                value={settings.language}
                onChange={(e) => void update({ language: e.target.value })}
                className="w-full rounded-lg border border-border bg-surface-sunken px-3 py-1.5 text-[13px] text-text outline-none focus:border-accent"
              >
                {[...status.model.languages, "auto"].map((code) => (
                  <option key={code} value={code}>
                    {LANGUAGE_LABELS[code] ?? code}
                  </option>
                ))}
              </select>
              <p className="m-0 mt-1 text-[11.5px] text-text-faint">
                Fixed language works best for short clips under 4 seconds.
              </p>
            </div>

            {isLocal && (
              <div>
                <div className="mb-1.5 text-[13px] font-medium text-text">Transcript style</div>
                <div className="inline-flex rounded-lg border border-border bg-surface-sunken p-0.5">
                  {(["clean", "verbatim"] as VoiceMode[]).map((m) => (
                    <button
                      key={m}
                      type="button"
                      onClick={() => void update({ mode: m })}
                      className={`rounded-md px-3 py-1 text-[12.5px] capitalize transition-colors ${
                        settings.mode === m ? "bg-bg font-medium text-text shadow-xs" : "text-text-muted hover:text-text"
                      }`}
                    >
                      {m}
                    </button>
                  ))}
                </div>
                <p className="m-0 mt-1 text-[11.5px] text-text-faint">
                  Clean removes fillers; Verbatim keeps every word.
                </p>
              </div>
            )}
          </div>

          {/* 5. Test microphone */}
          <div className="rounded-xl border border-border bg-surface-sunken/40 p-4">
            <div className="flex items-center justify-between gap-3">
              <div>
                <div className="text-[13px] font-medium text-text">5. Test microphone</div>
                <div className="text-[12px] text-text-faint">Speak a short sentence to check audio and speed.</div>
              </div>
              {testVoice.state === "recording" ? (
                <button
                  type="button"
                  onClick={() => void testVoice.stop()}
                  className="rounded-lg bg-danger px-3 py-1.5 text-[12.5px] font-medium text-white"
                >
                  Stop ({testVoice.elapsedSec}s)
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => {
                    setTestOutput(null);
                    void testVoice.start();
                  }}
                  disabled={
                    testVoice.state === "transcribing" ||
                    (isLocal && (!status.extra_installed || !status.model.installed))
                  }
                  className="rounded-lg border border-border bg-bg px-3 py-1.5 text-[12.5px] font-medium text-text hover:border-text-muted disabled:opacity-40"
                >
                  {testVoice.state === "transcribing" ? "Transcribing…" : "Test microphone"}
                </button>
              )}
            </div>
            {testVoice.error && <div className="mt-2 text-[12px] text-danger">{testVoice.error}</div>}
            {testOutput && (
              <div className="mt-2.5 rounded-lg border border-border bg-bg px-3 py-2 text-[13px] text-text">
                <div>“{testOutput.text}”</div>
                <div className="mt-1 font-mono text-[11px] text-text-faint">{testOutput.meta}</div>
              </div>
            )}
          </div>

          {/* 6. Keep my recordings (Settings tab) */}
          {variant === "settings" && (
            <div className="rounded-xl border border-border bg-surface-sunken/40 p-4">
              <div className="flex items-center justify-between gap-4">
                <div>
                  <div className="text-[13.5px] font-medium text-text">Keep my recordings</div>
                  <p className="m-0 mt-0.5 text-[12px] text-text-faint">
                    Save local voice clips and transcripts for future personal fine-tuning. Agent tools are blocked from
                    reading this folder.
                  </p>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={settings.keep_recordings}
                  aria-label="Keep my recordings"
                  disabled={settings.source === "browser"}
                  onClick={() => void update({ keep_recordings: !settings.keep_recordings })}
                  className={`relative h-5 w-9 shrink-0 rounded-full transition-colors disabled:opacity-40 ${
                    settings.keep_recordings ? "bg-accent" : "border border-border bg-surface-sunken"
                  }`}
                >
                  <span
                    className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${
                      settings.keep_recordings ? "left-[18px]" : "left-0.5"
                    }`}
                  />
                </button>
              </div>
              {settings.source === "browser" ? (
                <div className="mt-2 text-[11.5px] text-text-faint">
                  Browser speech doesn&apos;t give pos the audio, so recordings can&apos;t be saved in browser mode.
                </div>
              ) : (
                <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-2.5 text-[12px] text-text-faint">
                  <div className="min-w-0">
                    <div className="truncate font-mono text-[11.5px]" title={status.recordings.folder}>
                      {status.recordings.folder}
                    </div>
                    <div>
                      {status.recordings.count} clip{status.recordings.count === 1 ? "" : "s"} ·{" "}
                      {formatBytes(status.recordings.size_bytes)}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => void handleDeleteRecordings()}
                    disabled={deletingRecs || status.recordings.count === 0}
                    className="rounded-lg border border-border px-2.5 py-1 text-[12px] text-text-muted hover:border-danger hover:text-danger disabled:opacity-40"
                  >
                    {deletingRecs ? "Deleting…" : "Delete all"}
                  </button>
                </div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );

  if (variant === "settings") return content;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Voice input setup"
        className="flex max-h-[90dvh] w-full max-w-[560px] flex-col overflow-hidden rounded-2xl border border-border bg-bg shadow-2xl"
      >
        <div className="flex items-center justify-between border-b border-border px-5 py-3.5">
          <div>
            <h2 className="m-0 text-[15px] font-semibold text-text">Set up voice input</h2>
            <p className="m-0 text-[12px] text-text-faint">Choose local private transcription or browser speech.</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="rounded-md p-1 text-text-faint hover:text-text"
          >
            ✕
          </button>
        </div>
        <div className="overflow-y-auto px-5 py-4">{content}</div>
        <div className="flex items-center justify-end gap-2 border-t border-border px-5 py-3">
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-border px-3 py-1.5 text-[12.5px] text-text-muted hover:text-text"
          >
            Close
          </button>
          <button
            type="button"
            disabled={!canFinishModal}
            onClick={() => {
              onReady?.();
              onClose?.();
            }}
            className="rounded-lg bg-text px-3.5 py-1.5 text-[12.5px] font-medium text-bg hover:opacity-85 disabled:opacity-40"
          >
            Done
          </button>
        </div>
      </div>
    </div>
  );
}

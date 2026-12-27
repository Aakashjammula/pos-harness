import { useCallback, useEffect, useMemo, useState } from "react";
import { useSystemUsage } from "@/hooks/useSystemUsage";
import { useVoiceInput } from "@/hooks/useVoiceInput";
import { formatGiB, shortGpuName } from "@/lib/system";
import { Dropdown } from "./Dropdown";
import { VoiceModelPicker } from "./VoiceModelPicker";
import {
  deleteVoiceRecordings,
  downloadVoiceLiveAsset,
  fetchVoiceLiveStatus,
  fetchVoiceModels,
  fetchVoiceSettings,
  fetchVoiceStatus,
  formatBytes,
  getMicDeviceId,
  hasBrowserSpeechRecognition,
  isBluetoothMic,
  listMicrophones,
  setMicDeviceId,
  type CatalogModel,
  type DownloadProgress,
  type MicInfo,
  LANGUAGE_LABELS,
  saveVoiceSettings,
  type VoiceDevicePref,
  type VoiceLiveStatus,
  type VoiceMode,
  type VoiceSettings,
  type VoiceSource,
  type VoiceStatus,
  type VoiceTurnWait,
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
  const [copiedCmd, setCopiedCmd] = useState<string | null>(null);
  const [deletingRecs, setDeletingRecs] = useState(false);
  const [testOutput, setTestOutput] = useState<{ text: string; meta: string } | null>(null);
  const [liveStatus, setLiveStatus] = useState<VoiceLiveStatus | null>(null);
  const [catalogModels, setCatalogModels] = useState<CatalogModel[]>([]);
  const [liveDownloading, setLiveDownloading] = useState<string | null>(null);
  const [liveProgress, setLiveProgress] = useState<DownloadProgress | null>(null);
  const [liveError, setLiveError] = useState<string | null>(null);

  const sysUsage = useSystemUsage(2500, true, true, true);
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
    Promise.all([
      fetchVoiceSettings(),
      fetchVoiceStatus(),
      fetchVoiceLiveStatus().catch(() => null),
      fetchVoiceModels().catch(() => [] as CatalogModel[]),
    ])
      .then(([cfg, st, liveSt, cat]) => {
        if (!live) return;
        setSettings(cfg);
        setStatus(st);
        if (liveSt) setLiveStatus(liveSt);
        setCatalogModels(cat);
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
    };
  }, []);

  async function handleInstallLiveModels() {
    if (!liveStatus || liveDownloading) return;
    setLiveError(null);
    const missing = liveStatus.models.filter((m) => !liveStatus.installed[m.id]);
    try {
      for (const m of missing) {
        setLiveDownloading(m.name);
        setLiveProgress({ status: "downloading", percent: 0 });
        await downloadVoiceLiveAsset(m.id, (p) => setLiveProgress(p));
      }
      const next = await fetchVoiceLiveStatus();
      setLiveStatus(next);
    } catch (e) {
      setLiveError(e instanceof Error ? e.message : "Download failed.");
    } finally {
      setLiveDownloading(null);
      setLiveProgress(null);
    }
  }

  const update = useCallback(async (patch: Partial<VoiceSettings>) => {
    setErr(null);
    try {
      const next = await saveVoiceSettings(patch);
      setSettings(next);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not save voice setting.");
    }
  }, []);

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

  const chosenSource: VoiceSource = settings?.source ?? (variant === "modal" ? "local" : null);
  const isLocal = chosenSource === "local" || chosenSource === null;

  // The test runs on the source shown as chosen, even before it is saved
  // (first setup has source null, which would otherwise open setup again).
  const testSettings = useMemo(
    () => (settings ? { ...settings, source: chosenSource ?? "local" } : undefined),
    [settings, chosenSource],
  );
  const testVoice = useVoiceInput({
    isTest: true,
    overrideSettings: testSettings,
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


  // Judged on what the user sees selected: in the modal "On this computer" is
  // pre-selected before anything is saved, and Done saves it.
  const canFinishModal =
    chosenSource === "browser" ||
    (chosenSource === "local" && Boolean(status?.extra_installed) && Boolean(status?.model.installed));

  const copyCommand = (cmd: string) => {
    void navigator.clipboard?.writeText(cmd);
    setCopiedCmd(cmd);
    window.setTimeout(() => setCopiedCmd(null), 1500);
  };

  // Best GPU for speech: discrete first, as the backend's Auto picks it.
  const bestGpu = [...gpuDevices].sort((a, b) => Number(a.integrated ?? false) - Number(b.integrated ?? false))[0] ?? null;

  const content = (
    <div className="space-y-5">
      {variant === "settings" && (
        <div>
          <h2 className="m-0 text-[16px] font-semibold text-text">Voice input</h2>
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
          <Step n={1} title="Where speech is turned into text" done={settings.source != null}>
            <div className="grid gap-2 sm:grid-cols-2">
              <SourceCard
                selected={chosenSource === "local"}
                onSelect={() => void update({ source: "local" })}
                title="On this computer"
                badge={<Badge tone="ok">Private</Badge>}
                body={`Runs locally. Your voice never leaves this machine. Models from 50 MB.`}
              />
              {browserSupported && (
                <SourceCard
                  selected={chosenSource === "browser"}
                  onSelect={() => void update({ source: "browser" })}
                  title="Browser speech"
                  badge={<Badge tone="warn">Sends audio out</Badge>}
                  body="No download and live text, but Chrome and Edge send your audio to Google or Microsoft."
                />
              )}
            </div>
          </Step>

          {/* 2. Local model + extra */}
          {isLocal && (
            <Step
              n={2}
              title="Speech model"
              done={status.extra_installed && status.model.installed}
              hint={
                status.model.installed
                  ? `Using ${status.model.label}${status.model.quant ? ` · ${status.model.quant}` : ""}.`
                  : "Download a model to transcribe on this computer."
              }
            >
              <VoiceModelPicker
                selectedId={status.model.id}
                selectedQuant={settings.quant}
                language={settings.language}
                runtimeReady={status.extra_installed}
                onUse={(model, quant) =>
                  void update({ model, quant, ...(settings.source ? {} : { source: chosenSource ?? "local" }) }).then(() =>
                    reload(),
                  )
                }
                onChanged={() => void reload()}
              />

              {!status.extra_installed && (
                <div className="mt-3 rounded-lg border border-warn/40 bg-warn-tint p-3">
                  <div className="text-[12.5px] font-medium text-text">Install the voice runtime first</div>
                  <p className="m-0 mt-1 text-[12px] text-text-muted">
                    Speech support is optional (about 23 MB). Run one of these, then restart pos:
                  </p>
                  <div className="mt-2 space-y-1.5">
                    {Object.entries(status.install_commands).map(([k, cmd]) => (
                      <div
                        key={k}
                        className="flex items-center justify-between gap-2 rounded-md border border-border bg-bg px-2.5 py-1.5 font-mono text-[11.5px] text-text"
                      >
                        <span className="truncate">{cmd}</span>
                        <button
                          type="button"
                          onClick={() => copyCommand(cmd)}
                          className="shrink-0 text-[11px] text-text-muted hover:text-text"
                        >
                          {copiedCmd === cmd ? "Copied" : "Copy"}
                        </button>
                      </div>
                    ))}
                  </div>
                  <button
                    type="button"
                    onClick={() => void reload()}
                    className="mt-2.5 rounded-md border border-border bg-bg px-2.5 py-1 text-[12px] text-text-muted hover:text-text"
                  >
                    Check again
                  </button>
                </div>
              )}
            </Step>
          )}

          {/* 3. Device */}
          {isLocal && (
            <Step n={3} title="Run it on" done={settings.source != null}>
              <Segmented
                value={settings.device}
                options={[
                  { value: "auto", label: "Auto" },
                  { value: "cpu", label: "CPU" },
                  { value: "gpu", label: "GPU" },
                ]}
                onChange={(d) => void update({ device: d as VoiceDevicePref })}
              />
              <p className="m-0 mt-2 text-[12px] text-text-faint">
                {settings.device === "auto"
                  ? bestGpu
                    ? `Uses ${shortGpuName(bestGpu.label ?? bestGpu.name)} when it has room, otherwise the CPU.`
                    : "No GPU found, so it runs on the CPU."
                  : settings.device === "gpu"
                    ? bestGpu
                      ? `Runs on ${shortGpuName(bestGpu.label ?? bestGpu.name)}.`
                      : "No GPU found."
                    : "Always runs on the CPU. Slower, but never competes with a local LLM for GPU memory."}
              </p>

              {settings.device !== "cpu" && gpuTight && (
                <div className="mt-2 rounded-lg border border-warn/40 bg-warn-tint px-3 py-2 text-[12px] text-text">
                  GPU memory is nearly full: {formatGiB(gpuFreeBytes)} free, the model needs about{" "}
                  {formatGiB(vramNeedBytes)}.{" "}
                  {settings.device === "auto" ? (
                    "Auto will use the CPU until memory frees up."
                  ) : (
                    <button type="button" onClick={() => void update({ device: "cpu" })} className="font-medium underline">
                      Switch to CPU
                    </button>
                  )}
                </div>
              )}

              {settings.device === "gpu" && status.extra_installed && gpuDevices.length === 0 && (
                <div className="mt-2 rounded-lg border border-danger/40 bg-danger-tint px-3 py-2 text-[12px] text-danger">
                  No GPU is available for speech.{" "}
                  <button type="button" onClick={() => void update({ device: "cpu" })} className="font-medium underline">
                    Use CPU instead
                  </button>
                </div>
              )}
            </Step>
          )}

          {/* 4. Language & style */}
          <Step n={isLocal ? 4 : 2} title="Language and style" done={settings.source != null}>
            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <div className="mb-1.5 text-[12px] text-text-muted">Language you speak</div>
                <Dropdown
                  value={settings.language}
                  options={[...status.model.languages, "auto"]}
                  labels={LANGUAGE_LABELS}
                  onChange={(v) => void update({ language: v })}
                  triggerClassName="min-w-[170px] border border-border bg-surface-sunken px-3 py-1.5 text-left text-text"
                />
                <p className="m-0 mt-1.5 text-[11.5px] text-text-faint">Picking one works better than Auto for short clips.</p>
              </div>
              {isLocal && (
                <div>
                  <div className="mb-1.5 text-[12px] text-text-muted">Transcript</div>
                  <Segmented
                    value={settings.mode}
                    options={[
                      { value: "clean", label: "Clean" },
                      { value: "verbatim", label: "Verbatim" },
                    ]}
                    onChange={(m) => void update({ mode: m as VoiceMode })}
                  />
                  <p className="m-0 mt-1.5 text-[11.5px] text-text-faint">
                    {settings.mode === "clean" ? "Drops um, uh and repeats." : "Keeps every word as spoken."}
                  </p>
                </div>
              )}
            </div>
          </Step>

          {/* 5. Test microphone */}
          <Step
            n={isLocal ? 5 : 3}
            title="Microphone and test"
            hint="Say a short sentence, then play it back to hear what the model heard."
            last={variant !== "settings"}
          >
            {isLocal ? (
              <MicPicker usedLabel={testVoice.micLabel} />
            ) : (
              <p className="m-0 mb-3 text-[12px] text-text-faint">Browser speech always uses your system&apos;s default microphone.</p>
            )}
            <div className="flex items-center gap-3">
              {testVoice.state === "recording" ? (
                <button
                  type="button"
                  onClick={() => void testVoice.stop()}
                  className="flex items-center gap-2 rounded-lg bg-danger px-3 py-1.5 text-[12.5px] font-medium text-white"
                >
                  <span className="h-2 w-2 animate-pulse rounded-full bg-white" />
                  Stop · {testVoice.elapsedSec}s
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
                    testVoice.state === "starting" ||
                    (isLocal && (!status.extra_installed || !status.model.installed))
                  }
                  className="rounded-lg border border-border bg-bg px-3 py-1.5 text-[12.5px] font-medium text-text hover:border-text-muted disabled:opacity-40"
                >
                  {testVoice.state === "transcribing"
                    ? "Turning it into text…"
                    : testVoice.state === "starting"
                      ? "Opening mic…"
                      : "Test microphone"}
                </button>
              )}
              {isLocal && !status.model.installed && (
                <span className="text-[12px] text-text-faint">Download the model first.</span>
              )}
            </div>
            {testVoice.error && <div className="mt-2 text-[12px] text-danger">{testVoice.error}</div>}
            {testOutput && (
              <div className="mt-2.5 rounded-lg border border-accent/40 bg-accent-tint px-3 py-2 text-[13px] text-text">
                <div>“{testOutput.text}”</div>
                <div className="mt-1 font-mono text-[11px] text-text-muted">
                  {testOutput.meta}
                  {testVoice.micLabel ? ` · ${testVoice.micLabel}` : ""}
                </div>
              </div>
            )}
            {testVoice.lastClip && <ClipPlayer clip={testVoice.lastClip} />}
          </Step>

          {/* 6. Keep my recordings (Settings tab) */}
          {variant === "settings" && (
            <div className="border-t border-border pt-5">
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
                <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg bg-surface-sunken px-3 py-2 text-[12px] text-text-faint">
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

          {variant === "settings" && (
            <div className="space-y-4 border-t border-border pt-5">
              <div>
                <h3 className="m-0 text-[14px] font-semibold text-text">Voice mode</h3>
                <p className="m-0 mt-0.5 text-[12px] text-text-faint">
                  Hands-free conversation in a chat: pos listens, detects when you finish speaking, and replies on screen
                  or out loud.
                </p>
              </div>

              {/* Listening models (~10 MB) */}
              <div className="rounded-xl border border-border bg-surface-sunken/50 p-3.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2 text-[13px] font-medium text-text">
                      <span>Listening models</span>
                      {liveStatus?.ready ? (
                        <Badge tone="ok">Installed</Badge>
                      ) : (
                        <Badge tone="info">~10 MB</Badge>
                      )}
                    </div>
                    <p className="m-0 mt-0.5 text-[11.5px] text-text-faint">
                      {liveStatus
                        ? liveStatus.models
                            .map((m) => `${m.name} (${formatBytes(m.size)}, ${m.license})`)
                            .join(" · ")
                        : "Silero VAD (MIT) · Smart Turn v3 (BSD-2-Clause)"}
                    </p>
                  </div>
                  {!liveStatus?.ready && (
                    <button
                      type="button"
                      disabled={Boolean(liveDownloading)}
                      onClick={() => void handleInstallLiveModels()}
                      className="rounded-lg bg-accent px-3 py-1.5 text-[12px] font-medium text-white hover:opacity-90 disabled:opacity-50"
                    >
                      {liveDownloading
                        ? `Downloading ${liveDownloading}${liveProgress?.percent ? ` (${Math.round(liveProgress.percent)}%)` : "…"}`
                        : "Install listening models"}
                    </button>
                  )}
                </div>
                {liveError && <div className="mt-2 text-[12px] text-danger">{liveError}</div>}
              </div>

              {/* Voice mode STT model picker */}
              {catalogModels.length > 0 && (
                <div>
                  <div className="text-[13px] font-medium text-text">Speech-to-text model</div>
                  <p className="m-0 mt-0.5 text-[11.5px] text-text-faint">
                    Streaming models show live words as you talk; standard models transcribe each piece at pauses.
                  </p>
                  <div className="mt-2">
                    <select
                      aria-label="Voice mode speech-to-text model"
                      value={settings.live_model ?? ""}
                      onChange={(e) =>
                        void update({ live_model: e.target.value || null, live_quant: null })
                      }
                      className="w-full rounded-lg border border-border bg-bg px-3 py-1.5 text-[12.5px] text-text"
                    >
                      <option value="">Same as voice input ({settings.model})</option>
                      {catalogModels.map((m) => (
                        <option key={m.id} value={m.id}>
                          {m.label} — {m.streaming ? "live words" : "per pause"}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>
              )}

              {/* Speak replies toggle */}
              <div className="flex items-center justify-between gap-4">
                <div>
                  <div className="text-[13px] font-medium text-text">Speak replies</div>
                  <p className="m-0 mt-0.5 text-[11.5px] text-text-faint">
                    Read the first paragraph of each reply aloud. Off: answer on screen with a soft chime.
                  </p>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={settings.speak_replies ?? true}
                  aria-label="Speak replies"
                  onClick={() => void update({ speak_replies: !(settings.speak_replies ?? true) })}
                  className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${
                    (settings.speak_replies ?? true) ? "bg-accent" : "border border-border bg-surface-sunken"
                  }`}
                >
                  <span
                    className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${
                      (settings.speak_replies ?? true) ? "left-[18px]" : "left-0.5"
                    }`}
                  />
                </button>
              </div>

              {/* Fast answers toggle */}
              <div className="flex items-center justify-between gap-4">
                <div>
                  <div className="text-[13px] font-medium text-text">Fast answers (low reasoning)</div>
                  <p className="m-0 mt-0.5 text-[11.5px] text-text-faint">
                    Use the model&apos;s lowest reasoning effort on voice turns for quicker spoken replies.
                  </p>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={settings.fast_answers ?? true}
                  aria-label="Fast answers"
                  onClick={() => void update({ fast_answers: !(settings.fast_answers ?? true) })}
                  className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${
                    (settings.fast_answers ?? true) ? "bg-accent" : "border border-border bg-surface-sunken"
                  }`}
                >
                  <span
                    className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${
                      (settings.fast_answers ?? true) ? "left-[18px]" : "left-0.5"
                    }`}
                  />
                </button>
              </div>

              {/* End-of-turn wait */}
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="text-[13px] font-medium text-text">End-of-turn wait</div>
                  <p className="m-0 mt-0.5 text-[11.5px] text-text-faint">
                    How long to wait on a mid-sentence pause before sending anyway.
                  </p>
                </div>
                <Segmented
                  value={settings.turn_wait ?? "normal"}
                  options={[
                    { value: "fast", label: "Fast (1.2 s)" },
                    { value: "normal", label: "Normal (2.5 s)" },
                    { value: "patient", label: "Patient (4.0 s)" },
                  ]}
                  onChange={(v) => void update({ turn_wait: v as VoiceTurnWait })}
                />
              </div>

              {/* Idle timeout */}
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="text-[13px] font-medium text-text">Idle stop</div>
                  <p className="m-0 mt-0.5 text-[11.5px] text-text-faint">
                    End voice mode automatically after this many quiet minutes (1–60).
                  </p>
                </div>
                <div className="flex items-center gap-1.5">
                  <input
                    type="number"
                    min={1}
                    max={60}
                    aria-label="Idle stop minutes"
                    value={settings.idle_minutes ?? 5}
                    onChange={(e) => {
                      const n = Number(e.target.value);
                      if (Number.isFinite(n)) void update({ idle_minutes: Math.max(1, Math.min(60, Math.round(n))) });
                    }}
                    className="w-16 rounded-lg border border-border bg-bg px-2 py-1 text-right text-[12.5px] text-text"
                  />
                  <span className="text-[12px] text-text-faint">min</span>
                </div>
              </div>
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
            onClick={async () => {
              if (settings && !settings.source && chosenSource) await update({ source: chosenSource });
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

/** A numbered setup step; the number turns into a green check once done. */
function Step({
  n,
  title,
  hint,
  done = false,
  last = false,
  children,
}: {
  n: number;
  title: string;
  hint?: string;
  done?: boolean;
  last?: boolean;
  children: React.ReactNode;
}) {
  return (
    <section className={`flex gap-3 ${last ? "" : "border-b border-border pb-5"}`}>
      <span
        aria-hidden
        className={`mt-px flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold ${
          done ? "bg-accent text-white" : "border border-border text-text-muted"
        }`}
      >
        {done ? "✓" : n}
      </span>
      <div className="min-w-0 flex-1">
        <h3 className="m-0 text-[13.5px] font-semibold text-text">{title}</h3>
        {hint && <p className="m-0 mt-0.5 text-[12px] text-text-faint">{hint}</p>}
        <div className="mt-2.5">{children}</div>
      </div>
    </section>
  );
}

function SourceCard({
  selected,
  onSelect,
  title,
  badge,
  body,
}: {
  selected: boolean;
  onSelect: () => void;
  title: string;
  badge: React.ReactNode;
  body: string;
}) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={selected}
      onClick={onSelect}
      className={`rounded-xl border p-3 text-left transition-colors ${
        selected ? "border-accent bg-accent-tint/40" : "border-border hover:border-text-muted"
      }`}
    >
      <div className="flex items-center gap-2">
        <span
          aria-hidden
          className={`flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full border ${
            selected ? "border-accent" : "border-text-faint"
          }`}
        >
          {selected && <span className="h-1.5 w-1.5 rounded-full bg-accent" />}
        </span>
        <span className="text-[13.5px] font-medium text-text">{title}</span>
        <span className="ml-auto">{badge}</span>
      </div>
      <p className="m-0 mt-1.5 pl-[22px] text-[12px] leading-relaxed text-text-faint">{body}</p>
    </button>
  );
}

/** Green = good for you, amber = a trade-off to know about, grey = plain fact. */
function Badge({ tone, children }: { tone: "ok" | "warn" | "info"; children: React.ReactNode }) {
  const cls =
    tone === "ok"
      ? "bg-accent-tint text-accent"
      : tone === "warn"
        ? "bg-warn-tint text-warn"
        : "border border-border text-text-faint";
  return <span className={`rounded-full px-2 py-0.5 text-[10.5px] font-medium ${cls}`}>{children}</span>;
}

function Segmented({
  value,
  options,
  onChange,
}: {
  value: string;
  options: { value: string; label: string }[];
  onChange: (v: string) => void;
}) {
  return (
    <div role="radiogroup" className="inline-flex rounded-lg border border-border bg-surface-sunken p-0.5">
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          onClick={() => onChange(o.value)}
          className={`rounded-md px-3 py-1 text-[12.5px] transition-colors ${
            value === o.value ? "bg-bg font-medium text-text shadow-xs" : "text-text-muted hover:text-text"
          }`}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

/** Choose the microphone for local voice; warns about Bluetooth call-quality audio. */
function MicPicker({ usedLabel }: { usedLabel: string | null }) {
  const [mics, setMics] = useState<MicInfo[]>([]);
  const [chosen, setChosen] = useState<string>(() => getMicDeviceId() ?? "");

  const refresh = useCallback(async () => {
    try {
      setMics(await listMicrophones());
    } catch {
      setMics([]);
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sets state after an await
    void refresh();
    navigator.mediaDevices?.addEventListener?.("devicechange", refresh);
    return () => navigator.mediaDevices?.removeEventListener?.("devicechange", refresh);
  }, [refresh]);

  // A label is known after a recording (or permission); refresh to show names.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sets state after an await
    if (usedLabel) void refresh();
  }, [usedLabel, refresh]);

  const namesHidden = mics.length > 0 && mics.every((m) => /^Microphone \d+$/.test(m.label));
  const options = ["", ...mics.filter((m) => m.deviceId !== "default").map((m) => m.deviceId)];
  const labels: Record<string, string> = { "": "System default" };
  for (const m of mics) labels[m.deviceId] = m.label;
  const current = usedLabel ?? (chosen ? labels[chosen] : null);

  return (
    <div className="mb-3">
      <div className="flex flex-wrap items-center gap-2">
        <Dropdown
          value={options.includes(chosen) ? chosen : ""}
          options={options}
          labels={labels}
          onChange={(v) => {
            setChosen(v);
            setMicDeviceId(v || null);
          }}
          triggerClassName="max-w-[340px] truncate border border-border bg-surface-sunken px-3 py-1.5 text-left text-text"
        />
        {namesHidden && (
          <button
            type="button"
            onClick={async () => {
              try {
                const s = await navigator.mediaDevices.getUserMedia({ audio: true });
                s.getTracks().forEach((t) => t.stop());
              } catch {
                // denied: names stay hidden
              }
              void refresh();
            }}
            className="text-[12px] text-text-muted underline hover:text-text"
          >
            Show mic names
          </button>
        )}
      </div>
      {current && isBluetoothMic(current) && (
        <div className="mt-2 rounded-lg border border-warn/40 bg-warn-tint px-3 py-2 text-[12px] text-text">
          <span className="font-medium">{current}</span> is a Bluetooth headset. Using its mic switches it to call
          quality, which hurts accuracy. A laptop or USB mic works much better.
        </div>
      )}
    </div>
  );
}

/** Plays back the exact 16 kHz clip that was sent to the model. */
function ClipPlayer({ clip }: { clip: Blob }) {
  const url = useMemo(() => URL.createObjectURL(clip), [clip]);
  useEffect(() => () => URL.revokeObjectURL(url), [url]);
  return (
    <div className="mt-2 flex items-center gap-2">
      <span className="shrink-0 text-[11.5px] text-text-faint">What the model heard</span>
      <audio controls src={url} className="h-8 w-full max-w-[320px]" />
    </div>
  );
}

import { API_URL } from "./config";

export type VoiceSource = "local" | "browser" | null;
export type VoiceDevicePref = "auto" | "cpu" | "gpu";
export type VoiceMode = "clean" | "verbatim";
export type VoiceTurnWait = "fast" | "normal" | "patient";

export interface VoiceSettings {
  source: VoiceSource;
  model: string;
  /** Model size (quantization, e.g. "Q4_K_M"); null means the model's default. */
  quant: string | null;
  device: VoiceDevicePref;
  language: string;
  mode: VoiceMode;
  keep_recordings: boolean;
  /** Hands-free voice mode settings. */
  live_model?: string | null;
  live_quant?: string | null;
  speak_replies?: boolean;
  turn_wait?: VoiceTurnWait;
  idle_minutes?: number;
  fast_answers?: boolean;
}

export interface VoiceLiveAsset {
  id: string;
  name: string;
  repo: string;
  file: string;
  size: number;
  sha256: string;
  license: string;
}

export interface VoiceLiveStatus {
  models: VoiceLiveAsset[];
  installed: Record<string, boolean>;
  ready: boolean;
}

export interface VoiceDevice {
  id: string;
  name: string;
  /** The model name, e.g. "NVIDIA GeForce RTX 4060 Laptop GPU". */
  label?: string;
  type: "cpu" | "gpu";
  backend: string;
  integrated?: boolean;
  memory_free_bytes?: number | null;
  memory_total_bytes?: number | null;
}

export interface VoiceModelInfo {
  id: string;
  label: string;
  runtime: string;
  repo: string;
  file: string;
  size_bytes: number;
  vram_estimate_bytes?: number;
  sha256: string;
  languages: string[];
  license: string;
  installed: boolean;
  path: string;
  quant?: string;
}

export type ModelTier = "low" | "mid" | "high" | "very_high";

export interface ModelVariant {
  quant: string;
  file: string;
  size_bytes: number;
  sha256: string;
  installed: boolean;
}

/** One model in the catalog, with every size it comes in. */
export interface CatalogModel {
  id: string;
  label: string;
  family: string;
  languages: string[];
  license: string;
  license_custom?: boolean;
  streaming: boolean;
  roles: ("draft" | "final")[];
  tier: ModelTier;
  notes: string;
  default_quant: string;
  variants: ModelVariant[];
}

export async function fetchVoiceModels(): Promise<CatalogModel[]> {
  const res = await fetch(`${API_URL}/voice/models`);
  if (!res.ok) throw new Error(`Failed to load voice models (${res.status})`);
  return res.json();
}

/** Which model and size a download or delete is for; omitted means the selected one. */
export interface ModelTarget {
  modelId: string;
  quant: string;
}

function targetQuery(t?: ModelTarget): string {
  return t ? `?model_id=${encodeURIComponent(t.modelId)}&quant=${encodeURIComponent(t.quant)}` : "";
}

export interface VoiceRecordingsStats {
  folder: string;
  count: number;
  size_bytes: number;
}

export interface VoiceStatus {
  extra_installed: boolean;
  install_commands: {
    uv: string;
    uv_tool: string;
    pip: string;
  };
  devices: VoiceDevice[];
  model: VoiceModelInfo;
  recordings: VoiceRecordingsStats;
}

export interface DownloadProgress {
  status: "downloading" | "verifying" | "done" | "error";
  downloaded_bytes?: number;
  total_bytes?: number;
  percent?: number;
  path?: string;
  error?: string;
}

export interface TranscribeResult {
  text: string;
  seconds: number;
  duration_seconds: number;
  device: string;
  /** True when the clip had no speech-level sound; `peak_db` is its loudest moment. */
  silent?: boolean;
  peak_db?: number;
}

export const LANGUAGE_LABELS: Record<string, string> = {
  en: "English",
  fr: "French",
  de: "German",
  it: "Italian",
  es: "Spanish",
  pt: "Portuguese",
  el: "Greek",
  nl: "Dutch",
  pl: "Polish",
  zh: "Chinese",
  ja: "Japanese",
  ko: "Korean",
  vi: "Vietnamese",
  ar: "Arabic",
  auto: "Auto-detect",
};

export function hasBrowserSpeechRecognition(): boolean {
  if (typeof window === "undefined") return false;
  const w = window as unknown as Record<string, unknown>;
  return Boolean(w.SpeechRecognition || w.webkitSpeechRecognition);
}

export async function fetchVoiceSettings(): Promise<VoiceSettings> {
  const res = await fetch(`${API_URL}/voice/settings`);
  if (!res.ok) throw new Error(`Failed to load voice settings (${res.status})`);
  return res.json();
}

export async function fetchVoiceLiveStatus(): Promise<VoiceLiveStatus> {
  const res = await fetch(`${API_URL}/voice/live/status`);
  if (!res.ok) throw new Error(`Failed to load listening model status (${res.status})`);
  return res.json();
}

export async function downloadVoiceLiveAsset(
  id: string,
  onProgress: (p: DownloadProgress) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(`${API_URL}/voice/live/download`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id }),
    signal,
  });
  await readDownloadStream(res, onProgress);
}

export async function saveVoiceSettings(patch: Partial<VoiceSettings>): Promise<VoiceSettings> {
  const res = await fetch(`${API_URL}/voice/settings`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Failed to save voice settings (${res.status})`);
  }
  return res.json();
}

export async function fetchVoiceStatus(): Promise<VoiceStatus> {
  const res = await fetch(`${API_URL}/voice/status`);
  if (!res.ok) throw new Error(`Failed to load voice status (${res.status})`);
  return res.json();
}

export async function downloadVoiceModel(
  onProgress: (p: DownloadProgress) => void,
  signal?: AbortSignal,
  target?: ModelTarget,
): Promise<void> {
  const res = await fetch(`${API_URL}/voice/model/download${targetQuery(target)}`, { method: "POST", signal });
  await readDownloadStream(res, onProgress);
}

/** Reads a model download's SSE progress until it ends; throws its error. */
export async function readDownloadStream(res: Response, onProgress: (p: DownloadProgress) => void): Promise<void> {
  if (!res.ok || !res.body) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Download failed (${res.status})`);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx: number;
    while ((idx = buf.indexOf("\n\n")) !== -1) {
      const frame = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      const dataLine = frame
        .split("\n")
        .find((l) => l.startsWith("data:"))
        ?.slice(5)
        .trim();
      if (!dataLine) continue;
      let parsed: DownloadProgress;
      try {
        parsed = JSON.parse(dataLine);
      } catch {
        continue;
      }
      onProgress(parsed);
      if (parsed.status === "error") {
        throw new Error(parsed.error || "Model download failed.");
      }
    }
  }
}

export async function deleteVoiceModel(target?: ModelTarget): Promise<void> {
  const res = await fetch(`${API_URL}/voice/model${targetQuery(target)}`, { method: "DELETE" });
  if (!res.ok) throw new Error(`Failed to delete model (${res.status})`);
}

export async function deleteVoiceRecordings(): Promise<{ deleted: number; recordings: VoiceRecordingsStats }> {
  const res = await fetch(`${API_URL}/voice/recordings`, { method: "DELETE" });
  if (!res.ok) throw new Error(`Failed to delete recordings (${res.status})`);
  return res.json();
}

export async function transcribeAudio(
  wavBlob: Blob,
  opts?: { language?: string; mode?: VoiceMode; device?: VoiceDevicePref; test?: boolean; signal?: AbortSignal },
): Promise<TranscribeResult> {
  const params = new URLSearchParams();
  if (opts?.language) params.set("language", opts.language);
  if (opts?.mode) params.set("mode", opts.mode);
  if (opts?.device) params.set("device", opts.device);
  if (opts?.test) params.set("test", "1");
  const qs = params.toString() ? `?${params.toString()}` : "";

  const form = new FormData();
  form.append("file", wavBlob, "recording.wav");

  const res = await fetch(`${API_URL}/voice/transcribe${qs}`, {
    method: "POST",
    body: form,
    signal: opts?.signal,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Transcription failed (${res.status})`);
  }
  return res.json();
}

/** Linearly resamples mono float32 PCM from `fromRate` to 16 kHz. */
export function resampleTo16k(input: Float32Array, fromRate: number): Float32Array {
  const targetRate = 16000;
  if (fromRate === targetRate || input.length === 0) return input;
  const ratio = fromRate / targetRate;
  const outLen = Math.max(1, Math.round(input.length / ratio));
  const out = new Float32Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const pos = i * ratio;
    const i0 = Math.floor(pos);
    const i1 = Math.min(i0 + 1, input.length - 1);
    const frac = pos - i0;
    out[i] = input[i0] * (1 - frac) + input[i1] * frac;
  }
  return out;
}

/** Encodes mono float32 PCM [-1, 1] as a standard 16-bit PCM WAV Blob. */
export function encodePcm16Wav(samples: Float32Array, sampleRate = 16000): Blob {
  const numBytes = samples.length * 2;
  const buffer = new ArrayBuffer(44 + numBytes);
  const view = new DataView(buffer);

  const writeStr = (offset: number, s: string) => {
    for (let i = 0; i < s.length; i++) view.setUint8(offset + i, s.charCodeAt(i));
  };

  writeStr(0, "RIFF");
  view.setUint32(4, 36 + numBytes, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true); // PCM chunk size
  view.setUint16(20, 1, true); // PCM format
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true); // byte rate
  view.setUint16(32, 2, true); // block align
  view.setUint16(34, 16, true); // bits per sample
  writeStr(36, "data");
  view.setUint32(40, numBytes, true);

  let offset = 44;
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    offset += 2;
  }
  return new Blob([buffer], { type: "audio/wav" });
}

/** Download and disk sizes in decimal units, as Hugging Face and file managers show them. */
export function formatBytes(bytes: number): string {
  if (bytes < 1000) return `${bytes} B`;
  if (bytes < 1000 ** 2) return `${(bytes / 1000).toFixed(0)} KB`;
  if (bytes < 1000 ** 3) return `${(bytes / 1000 ** 2).toFixed(0)} MB`;
  return `${(bytes / 1000 ** 3).toFixed(2)} GB`;
}

// The chosen microphone. Device ids are per browser and per site, so this
// lives in the browser (localStorage), not in pos's voice.json.
const MIC_KEY = "pos.voice.micDeviceId";

export function getMicDeviceId(): string | null {
  try {
    return localStorage.getItem(MIC_KEY) || null;
  } catch {
    return null;
  }
}

export function setMicDeviceId(id: string | null): void {
  try {
    if (id) localStorage.setItem(MIC_KEY, id);
    else localStorage.removeItem(MIC_KEY);
  } catch {
    // private mode: the choice just isn't remembered
  }
}

/** Audio constraints for the chosen mic, falling back to the system default. */
export function micConstraints(): MediaTrackConstraints | true {
  const id = getMicDeviceId();
  return id ? { deviceId: { ideal: id } } : true;
}

export interface MicInfo {
  deviceId: string;
  label: string;
}

/** Microphones the browser can see. Labels are empty until mic permission is granted once. */
export async function listMicrophones(): Promise<MicInfo[]> {
  if (!navigator.mediaDevices?.enumerateDevices) return [];
  const all = await navigator.mediaDevices.enumerateDevices();
  return all
    .filter((d) => d.kind === "audioinput" && d.deviceId !== "communications")
    .map((d, i) => ({ deviceId: d.deviceId, label: d.label || `Microphone ${i + 1}` }));
}

/** Bluetooth headsets drop to a low-quality call mode when their mic is used. */
export function isBluetoothMic(label: string): boolean {
  return /bluetooth|bluez|airpods|buds|wh-1000|wf-1000|headset|hands-?free/i.test(label);
}

/**
 * Resamples to 16 kHz with the browser's own resampler, which filters out
 * frequencies above 8 kHz first. Plain interpolation folds them back in as
 * noise the speech model then mishears.
 */
export async function resampleTo16kHQ(input: Float32Array, fromRate: number): Promise<Float32Array> {
  if (fromRate === 16000 || input.length === 0) return input;
  const outLen = Math.max(1, Math.round((input.length * 16000) / fromRate));
  try {
    const ctx = new OfflineAudioContext(1, outLen, 16000);
    const buf = ctx.createBuffer(1, input.length, fromRate);
    buf.copyToChannel(new Float32Array(input), 0);
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(ctx.destination);
    src.start();
    const rendered = await ctx.startRendering();
    return rendered.getChannelData(0).slice();
  } catch {
    return resampleTo16k(input, fromRate);
  }
}

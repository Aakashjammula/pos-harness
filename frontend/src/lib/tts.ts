import { useSyncExternalStore } from "react";
import { API_URL } from "./config";
import { readDownloadStream, type DownloadProgress } from "./voice";

/** Read aloud (local text-to-speech): API helpers and the shared player. */

export interface TtsVariant {
  quant: string;
  size_bytes: number;
  installed: boolean;
}

export interface TtsModel {
  id: string;
  label: string;
  engine: string;
  languages: string[];
  license: string;
  license_custom: boolean;
  gated: boolean;
  repo: string;
  streaming: boolean;
  recommended?: boolean;
  speed_control: boolean;
  notes: string;
  default_quant: string;
  default_voice: string | null;
  sample_rate: number;
  variants: TtsVariant[];
}

export interface TtsVoice {
  id: string;
  label: string;
  locale?: string;
  gender?: string;
  description?: string;
}

export interface TtsSettings {
  model: string | null;
  quant: string | null;
  voice: string | null;
  speed: number;
  language: string;
}

export interface TtsStatus {
  installed: boolean;
  install_command: string;
  model: TtsModel & { quant: string; ready: boolean };
  settings: TtsSettings;
}

async function json<T>(res: Response, what: string): Promise<T> {
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `${what} (${res.status})`);
  }
  return res.json();
}

export const fetchTtsStatus = async () => json<TtsStatus>(await fetch(`${API_URL}/tts/status`), "Could not load read aloud");
export const fetchTtsModels = async () => json<TtsModel[]>(await fetch(`${API_URL}/tts/models`), "Could not load models");

export async function fetchTtsVoices(modelId: string): Promise<{ default_voice: string | null; voices: TtsVoice[] }> {
  return json(await fetch(`${API_URL}/tts/voices?model_id=${encodeURIComponent(modelId)}`), "Could not load voices");
}

export async function saveTtsSettings(patch: Partial<TtsSettings>): Promise<TtsSettings> {
  return json(
    await fetch(`${API_URL}/tts/settings`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    }),
    "Could not save",
  );
}

const target = (modelId: string, quant: string) =>
  `?model_id=${encodeURIComponent(modelId)}&quant=${encodeURIComponent(quant)}`;

export async function downloadTtsModel(
  modelId: string,
  quant: string,
  onProgress: (p: DownloadProgress) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(`${API_URL}/tts/model/download${target(modelId, quant)}`, { method: "POST", signal });
  await readDownloadStream(res, onProgress);
}

export async function deleteTtsModel(modelId: string, quant: string): Promise<void> {
  await json(await fetch(`${API_URL}/tts/model${target(modelId, quant)}`, { method: "DELETE" }), "Could not delete");
}

// --- the player -------------------------------------------------------------

export type ReadAloudState = "idle" | "loading" | "playing" | "error";

interface PlayerSnapshot {
  /** Which message is being read (the caller's key), if any. */
  key: string | null;
  state: ReadAloudState;
  error: string | null;
}

/** Seconds of audio buffered before the first piece plays: smooths gaps between pieces. */
const LEAD_IN = 0.15;

class ReadAloudPlayer {
  private snap: PlayerSnapshot = { key: null, state: "idle", error: null };
  private listeners = new Set<() => void>();
  private ws: WebSocket | null = null;
  private ctx: AudioContext | null = null;
  private sampleRate = 24000;
  private nextTime = 0;
  private sources = new Set<AudioBufferSourceNode>();
  private serverDone = false;

  subscribe = (fn: () => void) => {
    this.listeners.add(fn);
    return () => {
      this.listeners.delete(fn);
    };
  };

  getSnapshot = () => this.snap;

  private set(next: Partial<PlayerSnapshot>) {
    this.snap = { ...this.snap, ...next };
    for (const fn of this.listeners) fn();
  }

  /** Opens a live streaming TTS session so sentences can be pushed as the LLM writes them. */
  openStream(key: string): { push: (text: string) => void; end: () => void; stop: () => void } {
    this.stop();
    const ctx = new AudioContext();
    if (ctx.state === "suspended") void ctx.resume().catch(() => {});
    this.ctx = ctx;
    this.nextTime = 0;
    this.serverDone = false;
    this.set({ key, state: "loading", error: null });

    const base = (API_URL || window.location.origin).replace(/^http/, "ws");
    const ws = new WebSocket(`${base}/tts/stream`);
    ws.binaryType = "arraybuffer";
    this.ws = ws;

    const pending: string[] = [];
    let ended = false;

    const flush = () => {
      if (this.ws !== ws || ws.readyState !== WebSocket.OPEN) return;
      while (pending.length) {
        ws.send(JSON.stringify({ type: "text", text: pending.shift() }));
      }
      if (ended) {
        ws.send(JSON.stringify({ type: "end" }));
      }
    };

    ws.onopen = () => {
      ws.send(JSON.stringify({ type: "start" }));
      flush();
    };
    ws.onmessage = (ev) => {
      if (this.ws !== ws) return;
      if (typeof ev.data === "string") {
        const msg = JSON.parse(ev.data);
        if (msg.type === "meta") this.sampleRate = msg.sample_rate;
        else if (msg.type === "done") {
          this.serverDone = true;
          this.finishIfDrained();
        } else if (msg.type === "error") this.fail(msg.error || "Read aloud failed.");
        return;
      }
      this.enqueue(new Int16Array(ev.data as ArrayBuffer));
    };
    ws.onerror = () => {
      if (this.ws === ws) this.fail("Could not reach pos to read aloud.");
    };
    ws.onclose = (ev) => {
      if (this.ws !== ws) return;
      if (ev.code === 4401) this.fail("Not signed in to pos. Reload the page.");
      else if (!this.serverDone && this.snap.state !== "error") this.fail("Read aloud stopped unexpectedly.");
    };

    return {
      push: (text: string) => {
        if (this.ws !== ws || ended || !text.trim()) return;
        pending.push(text);
        flush();
      },
      end: () => {
        if (this.ws !== ws || ended) return;
        ended = true;
        flush();
      },
      stop: () => {
        if (this.ws === ws) this.stop();
      },
    };
  }

  /** Reads `text` aloud; stops whatever was playing. Call from a click (audio needs a user gesture). */
  play(key: string, text: string) {
    const stream = this.openStream(key);
    stream.push(text);
    stream.end();
  }

  private enqueue(pcm: Int16Array) {
    const ctx = this.ctx;
    if (!ctx || pcm.length === 0) return;
    if (ctx.state === "suspended") void ctx.resume().catch(() => {});
    const buf = ctx.createBuffer(1, pcm.length, this.sampleRate);
    const ch = buf.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 32768;
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(ctx.destination);
    const startAt = Math.max(this.nextTime, ctx.currentTime + (this.nextTime === 0 ? LEAD_IN : 0.02));
    src.start(startAt);
    this.nextTime = startAt + buf.duration;
    this.sources.add(src);
    src.onended = () => {
      this.sources.delete(src);
      this.finishIfDrained();
    };
    if (this.snap.state === "loading") this.set({ state: "playing" });
  }

  private finishIfDrained() {
    if (this.serverDone && this.sources.size === 0 && this.snap.state !== "error") this.reset("idle");
  }

  private fail(message: string) {
    this.teardown();
    this.set({ state: "error", error: message });
  }

  private teardown() {
    const ws = this.ws;
    this.ws = null;
    if (ws) {
      try {
        if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "cancel" }));
        ws.close();
      } catch {
        // already closed
      }
    }
    for (const s of this.sources) {
      try {
        s.stop();
      } catch {
        // not started
      }
    }
    this.sources.clear();
    void this.ctx?.close().catch(() => {});
    this.ctx = null;
  }

  private reset(state: ReadAloudState) {
    this.teardown();
    this.set({ key: null, state, error: null });
  }

  stop() {
    if (this.ws || this.ctx) this.reset("idle");
  }

  dismissError() {
    if (this.snap.state === "error") this.set({ key: null, state: "idle", error: null });
  }
}

export const readAloud = new ReadAloudPlayer();

let speakSeq = 0;

/** Speak `text` through the shared ReadAloudPlayer, with start/end callbacks and instant stop. */
export function speakText(
  text: string,
  callbacks?: { onStart?: () => void; onEnd?: () => void },
): { stop: () => void } {
  const stream = speakStream(callbacks);
  stream.push(text);
  stream.end();
  return { stop: stream.stop };
}

/** Stream sentences into the shared ReadAloudPlayer as the LLM generates them. */
export function speakStream(
  callbacks?: { onStart?: () => void; onEnd?: () => void },
): { push: (text: string) => void; end: () => void; stop: () => void } {
  const key = `voice-mode-${++speakSeq}`;
  let started = false;
  let finished = false;
  let unsub: (() => void) | null = null;

  const finish = () => {
    if (finished) return;
    finished = true;
    unsub?.();
    unsub = null;
    callbacks?.onEnd?.();
  };

  const handle = readAloud.openStream(key);

  unsub = readAloud.subscribe(() => {
    const snap = readAloud.getSnapshot();
    if (snap.key === key) {
      if (snap.state === "playing" && !started) {
        started = true;
        callbacks?.onStart?.();
      } else if (snap.state === "error" || snap.state === "idle") {
        finish();
      }
    } else {
      finish();
    }
  });

  return {
    push: (text: string) => {
      if (!finished) handle.push(text);
    },
    end: () => {
      if (!finished) handle.end();
    },
    stop: () => {
      handle.stop();
      finish();
    },
  };
}

/** The player's state as it applies to the message `key`. */
export function useReadAloud(key: string): { state: ReadAloudState; error: string | null } {
  const snap = useSyncExternalStore(readAloud.subscribe, readAloud.getSnapshot, readAloud.getSnapshot);
  if (snap.key !== key) return { state: "idle", error: null };
  return { state: snap.state, error: snap.error };
}

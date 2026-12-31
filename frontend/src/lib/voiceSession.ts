import { useCallback, useEffect, useRef, useState } from "react";
import { API_URL } from "./config";

export type VoiceState =
  | "off"
  | "starting"
  | "listening"
  | "hearing"
  | "thinking"
  | "working"
  | "speaking";

export type VoiceCommandName = "stop" | "stop_listening" | "yes" | "no";

export type VoiceEvent =
  | { type: "ready"; stt_kind: "batch" | "stream"; model: string }
  | { type: "speech_start" }
  | { type: "partial"; text: string }
  | { type: "segment"; text: string }
  | { type: "turn"; text: string; speech_end_ms?: number }
  | { type: "barge_in" }
  | { type: "command"; name: VoiceCommandName }
  | { type: "level"; db: number }
  | { type: "error"; message: string }
  | { type: "state"; state: VoiceState }
  | { type: "clipping" }
  | { type: "closed"; reason?: string };

export interface VoiceStartOptions {
  model?: string;
  quant?: string;
  wait?: string;
  idleMinutes?: number;
}

function wsUrl(path: string): string {
  if (API_URL) {
    const u = new URL(API_URL);
    u.protocol = u.protocol === "https:" ? "wss:" : "ws:";
    return `${u.origin}${path}`;
  }
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}${path}`;
}

/** Extract the first paragraph (before the first blank line), cut cleanly at a sentence end <= maxChars. */
export function spokenPart(markdown: string, maxChars = 400): string {
  const trimmed = markdown.trim();
  if (!trimmed) return "";
  const firstPara = trimmed.split(/\n\s*\n/)[0].replace(/\s+/g, " ").trim();
  if (firstPara.length <= maxChars) return firstPara;

  const slice = firstPara.slice(0, maxChars);
  let bestEnd = -1;
  const re = /[.!?](?:\s|$)/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(slice)) !== null) {
    bestEnd = m.index + 1;
  }
  if (bestEnd > 0) {
    return slice.slice(0, bestEnd).trim();
  }
  const lastSpace = slice.lastIndexOf(" ");
  return (lastSpace > 40 ? slice.slice(0, lastSpace) : slice).trim();
}

export function playChime(): void {
  try {
    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;

    const playNote = (freq: number, start: number, dur: number) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, start);
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime(0.08, start + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + dur);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(start);
      osc.stop(start + dur + 0.01);
    };

    // Two soft ascending notes, ~150 ms total.
    playNote(587.33, now, 0.075); // D5
    playNote(880.0, now + 0.07, 0.085); // A5
    window.setTimeout(() => void ctx.close().catch(() => {}), 300);
  } catch {
    // Audio playback blocked or unavailable; ignore.
  }
}

export class VoiceSession {
  private handlers = new Set<(ev: VoiceEvent) => void>();
  private ws: WebSocket | null = null;
  private stream: MediaStream | null = null;
  private ctx: AudioContext | null = null;
  private workletNode: AudioWorkletNode | null = null;
  private sourceNode: MediaStreamAudioSourceNode | null = null;
  private state: VoiceState = "off";
  private idleTimer: number | null = null;
  private idleMs = 5 * 60_000;
  // Monotonic token incremented on every start() and cleanup() so an in-flight
  // startup that is stopped/cancelled mid-await immediately releases its
  // resources and never flips state back to active.
  private startGen = 0;
  private startAbort: AbortController | null = null;
  private cancelPendingStart: (() => void) | null = null;

  get isActive(): boolean {
    return this.state !== "off";
  }

  on(handler: (ev: VoiceEvent) => void): () => void {
    this.handlers.add(handler);
    return () => {
      this.handlers.delete(handler);
    };
  }

  private emit(ev: VoiceEvent): void {
    for (const h of this.handlers) {
      try {
        h(ev);
      } catch {
        // Isolate subscriber errors.
      }
    }
  }

  private setState(next: VoiceState): void {
    if (this.state === next) return;
    this.state = next;
    this.emit({ type: "state", state: next });
  }

  private resetIdleTimer(): void {
    if (this.idleTimer !== null) {
      window.clearTimeout(this.idleTimer);
    }
    this.idleTimer = window.setTimeout(() => {
      this.stop("idle");
    }, this.idleMs);
  }

  async start(opts: VoiceStartOptions = {}): Promise<void> {
    if (this.state !== "off") return;
    const gen = ++this.startGen;
    const abort = new AbortController();
    this.startAbort = abort;
    this.idleMs = Math.max(1, opts.idleMinutes ?? 5) * 60_000;
    this.setState("starting");

    const isCancelled = () => this.startGen !== gen || abort.signal.aborted;
    let localStream: MediaStream | null = null;
    let localWs: WebSocket | null = null;
    let localCtx: AudioContext | null = null;

    const disposeLocal = () => {
      if (localCtx) {
        if (this.ctx === localCtx) this.ctx = null;
        void localCtx.close().catch(() => {});
        localCtx = null;
      }
      if (localStream) {
        if (this.stream === localStream) this.stream = null;
        for (const t of localStream.getTracks()) {
          try {
            t.stop();
          } catch {
            // Ignore.
          }
        }
        localStream = null;
      }
      if (localWs) {
        if (this.ws === localWs) this.ws = null;
        try {
          localWs.onopen = null;
          localWs.onmessage = null;
          localWs.onerror = null;
          localWs.onclose = null;
          localWs.close();
        } catch {
          // Ignore.
        }
        localWs = null;
      }
    };

    try {
      const statusRes = await fetch(`${API_URL}/voice/live/status`, { signal: abort.signal });
      if (isCancelled()) return;
      if (statusRes.ok) {
        const status = (await statusRes.json()) as { ready?: boolean };
        if (isCancelled()) return;
        if (!status.ready) {
          throw new Error("Install the listening models in Settings → Voice input.");
        }
      }

      let stream: MediaStream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: false,
            channelCount: 1,
          },
        });
      } catch (err) {
        if (isCancelled()) return;
        const name = err instanceof Error ? err.name : "";
        if (name === "NotAllowedError" || name === "PermissionDeniedError") {
          throw new Error("Allow the microphone to use voice mode.");
        }
        throw new Error(err instanceof Error ? err.message : "Could not access microphone.");
      }
      localStream = stream;
      if (isCancelled()) {
        disposeLocal();
        return;
      }
      this.stream = stream;

      const ws = new WebSocket(wsUrl("/voice/session"));
      ws.binaryType = "arraybuffer";
      localWs = ws;
      this.ws = ws;

      await new Promise<void>((resolve, reject) => {
        let settled = false;
        const fail = (msg: string) => {
          if (settled) return;
          settled = true;
          reject(new Error(msg));
        };
        this.cancelPendingStart = () => {
          if (settled) return;
          settled = true;
          resolve();
        };

        ws.onopen = () => {
          if (isCancelled() || this.ws !== ws) {
            try {
              ws.close();
            } catch {
              // Ignore.
            }
            return;
          }
          ws.send(
            JSON.stringify({
              type: "start",
              ...(opts.model ? { model: opts.model } : {}),
              ...(opts.quant ? { quant: opts.quant } : {}),
              ...(opts.wait ? { wait: opts.wait } : {}),
            }),
          );
        };

        ws.onerror = () => {
          if (isCancelled() || this.ws !== ws) return;
          fail("Voice session connection failed.");
        };
        ws.onclose = () => {
          if (isCancelled() || this.ws !== ws) return;
          if (!settled) {
            fail("Voice session closed before becoming ready.");
          } else if (this.state !== "off") {
            this.cleanup("socket_closed");
          }
        };

        ws.onmessage = (event) => {
          if (isCancelled() || this.ws !== ws) return;
          if (typeof event.data !== "string") return;
          let msg: VoiceEvent;
          try {
            msg = JSON.parse(event.data) as VoiceEvent;
          } catch {
            return;
          }
          if (!settled) {
            if (msg.type === "ready") {
              settled = true;
              this.emit(msg);
              resolve();
              return;
            }
            if (msg.type === "error") {
              fail(msg.message || "Could not start voice session.");
              return;
            }
          }
          if (msg.type === "speech_start") {
            this.resetIdleTimer();
            this.setState("hearing");
          } else if (msg.type === "turn") {
            this.resetIdleTimer();
          } else if (msg.type === "error") {
            this.emit(msg);
            this.stop("error");
            return;
          }
          this.emit(msg);
        };
      });
      this.cancelPendingStart = null;
      if (isCancelled()) {
        disposeLocal();
        return;
      }

      const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      const ctx = new AudioCtx();
      localCtx = ctx;
      this.ctx = ctx;
      await ctx.audioWorklet.addModule("/voice-capture-worklet.js");
      if (isCancelled()) {
        disposeLocal();
        return;
      }

      const source = ctx.createMediaStreamSource(stream);
      const node = new AudioWorkletNode(ctx, "voice-capture-processor");
      this.sourceNode = source;
      this.workletNode = node;

      node.port.onmessage = (ev: MessageEvent<{ type: string; pcm?: ArrayBuffer }>) => {
        if (this.startGen !== gen) return;
        const data = ev.data;
        if (!data) return;
        if (data.type === "clipping") {
          this.emit({ type: "clipping" });
          return;
        }
        if (data.type === "frame" && data.pcm && this.ws?.readyState === WebSocket.OPEN) {
          this.ws.send(data.pcm);
        }
      };

      // Connect through a silent gain node so the worklet stays active without echoing mic audio.
      const silent = ctx.createGain();
      silent.gain.value = 0;
      source.connect(node);
      node.connect(silent);
      silent.connect(ctx.destination);

      this.setState("listening");
      this.resetIdleTimer();
    } catch (err) {
      this.cancelPendingStart = null;
      if (isCancelled()) {
        disposeLocal();
        return;
      }
      const message = err instanceof Error ? err.message : "Could not start voice mode.";
      this.cleanup("error");
      this.emit({ type: "error", message });
      throw err;
    } finally {
      if (this.startAbort === abort) {
        this.startAbort = null;
      }
    }
  }

  setBusy(on: boolean): void {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type: "busy", on }));
    }
  }

  setSpeaking(on: boolean, text = ""): void {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type: "speaking", on, text }));
    }
  }

  stop(reason?: string): void {
    if (this.ws?.readyState === WebSocket.OPEN) {
      try {
        this.ws.send(JSON.stringify({ type: "end" }));
      } catch {
        // Ignore send errors on shutdown.
      }
    }
    this.cleanup(reason);
  }

  private cleanup(reason?: string): void {
    this.startGen += 1;
    this.startAbort?.abort();
    this.startAbort = null;
    const wake = this.cancelPendingStart;
    this.cancelPendingStart = null;
    wake?.();
    if (this.idleTimer !== null) {
      window.clearTimeout(this.idleTimer);
      this.idleTimer = null;
    }
    if (this.workletNode) {
      try {
        this.workletNode.port.onmessage = null;
        this.workletNode.disconnect();
      } catch {
        // Ignore.
      }
      this.workletNode = null;
    }
    if (this.sourceNode) {
      try {
        this.sourceNode.disconnect();
      } catch {
        // Ignore.
      }
      this.sourceNode = null;
    }
    if (this.ctx) {
      void this.ctx.close().catch(() => {});
      this.ctx = null;
    }
    if (this.stream) {
      for (const t of this.stream.getTracks()) {
        try {
          t.stop();
        } catch {
          // Ignore.
        }
      }
      this.stream = null;
    }
    if (this.ws) {
      try {
        this.ws.onclose = null;
        this.ws.close();
      } catch {
        // Ignore.
      }
      this.ws = null;
    }
    const wasActive = this.state !== "off";
    this.setState("off");
    if (wasActive) {
      this.emit({ type: "closed", reason });
    }
  }
}

export interface UseVoiceSessionOptions {
  onTurn: (text: string, speechEndMs?: number) => void;
  onCommand?: (name: VoiceCommandName) => void;
  onBargeIn?: () => void;
  replying: boolean;
  activity: string | null;
}

export function useVoiceSession(
  threadId: string | null | undefined,
  opts: UseVoiceSessionOptions,
) {
  const sessionRef = useRef<VoiceSession | null>(null);
  const unsubRef = useRef<(() => void) | null>(null);
  const [state, setState] = useState<VoiceState>("off");
  const [liveText, setLiveText] = useState("");
  const [levelDb, setLevelDb] = useState(-60);
  const [error, setError] = useState<string | null>(null);
  const [clipping, setClipping] = useState(false);

  const optsRef = useRef(opts);
  useEffect(() => {
    optsRef.current = opts;
  }, [opts]);

  const stop = useCallback((reason?: string) => {
    sessionRef.current?.stop(reason);
    setLiveText("");
    setClipping(false);
  }, []);

  const start = useCallback(async (startOpts?: VoiceStartOptions) => {
    if (!sessionRef.current) {
      sessionRef.current = new VoiceSession();
    }
    const session = sessionRef.current;
    if (session.isActive) return;
    setError(null);
    setLiveText("");
    setClipping(false);
    unsubRef.current?.();
    const unsub = session.on((ev) => {
      if (ev.type === "state") {
        setState(ev.state);
      } else if (ev.type === "speech_start") {
        setLiveText("");
      } else if (ev.type === "partial") {
        setLiveText(ev.text);
      } else if (ev.type === "segment") {
        setLiveText((prev) => (prev ? `${prev} ${ev.text}` : ev.text));
      } else if (ev.type === "level") {
        setLevelDb(ev.db);
      } else if (ev.type === "clipping") {
        setClipping(true);
      } else if (ev.type === "turn") {
        setLiveText("");
        setState("thinking");
        optsRef.current.onTurn(ev.text, ev.speech_end_ms);
      } else if (ev.type === "barge_in") {
        optsRef.current.onBargeIn?.();
      } else if (ev.type === "command") {
        setLiveText("");
        if (ev.name === "stop_listening") {
          session.stop("command");
        } else {
          optsRef.current.onCommand?.(ev.name);
        }
      } else if (ev.type === "error") {
        setError(ev.message);
      } else if (ev.type === "closed") {
        if (unsubRef.current === unsub) unsubRef.current = null;
        unsub();
        setLiveText("");
      }
    });
    unsubRef.current = unsub;

    try {
      await session.start(startOpts);
    } catch {
      if (unsubRef.current === unsub) unsubRef.current = null;
      unsub();
    }
  }, []);

  // Keep server informed of busy state.
  useEffect(() => {
    const session = sessionRef.current;
    if (!session || state === "off" || state === "starting") return;
    session.setBusy(opts.replying);
  }, [opts.replying, state]);

  const effectiveState: VoiceState =
    state === "off" || state === "starting" || state === "speaking" || state === "hearing"
      ? state
      : opts.replying
        ? opts.activity
          ? "working"
          : "thinking"
        : "listening";

  // Stop cleanly if the user switches chats or unmounts.
  const prevThreadRef = useRef(threadId);
  useEffect(() => {
    if (prevThreadRef.current !== threadId && prevThreadRef.current !== null) {
      stop("thread_change");
    }
    prevThreadRef.current = threadId;
  }, [threadId, stop]);

  useEffect(() => {
    const onUnload = () => sessionRef.current?.stop("unload");
    window.addEventListener("beforeunload", onUnload);
    return () => {
      window.removeEventListener("beforeunload", onUnload);
      sessionRef.current?.stop("unmount");
    };
  }, []);

  const setSpeaking = useCallback((on: boolean, text = "") => {
    sessionRef.current?.setSpeaking(on, text);
    setState((curr) => {
      if (curr === "off" || curr === "starting") return curr;
      return on ? "speaking" : "listening";
    });
  }, []);

  const dismissError = useCallback(() => setError(null), []);

  return {
    state: effectiveState,
    active: effectiveState !== "off",
    liveText,
    levelDb,
    error,
    clipping,
    start,
    stop,
    setSpeaking,
    dismissError,
  };
}

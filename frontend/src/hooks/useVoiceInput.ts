import { useCallback, useEffect, useRef, useState } from "react";
import {
  encodePcm16Wav,
  fetchVoiceSettings,
  fetchVoiceStatus,
  hasBrowserSpeechRecognition,
  micConstraints,
  resampleTo16kHQ,
  transcribeAudio,
  type TranscribeResult,
  type VoiceDevicePref,
  type VoiceMode,
  type VoiceSettings,
} from "@/lib/voice";

/** "starting" covers the settings/status fetches and the mic permission prompt. */
export type VoiceState = "idle" | "starting" | "recording" | "transcribing" | "error";

interface UseVoiceInputOptions {
  onTranscript: (text: string, meta?: TranscribeResult) => void;
  onNeedsSetup?: (reason?: string) => void;
  /** Override settings (used by VoiceSetup's "Test microphone" button). */
  overrideSettings?: Partial<VoiceSettings>;
  /** When true, sends test=1 so recordings aren't saved. */
  isTest?: boolean;
}

interface SpeechRecognitionLike {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((ev: { resultIndex: number; results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }> }) => void) | null;
  onerror: ((ev: { error: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}

function micErrorMessage(err: unknown): string {
  if (typeof window !== "undefined" && !window.isSecureContext) {
    return "Microphone access needs localhost or HTTPS (not plain http:// from another device).";
  }
  const name = err instanceof Error ? err.name : "";
  if (name === "NotAllowedError" || name === "PermissionDeniedError") {
    return "Microphone permission was blocked. Allow microphone access in your browser and try again.";
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return "No microphone was found on this device.";
  }
  return err instanceof Error ? err.message : "Could not access microphone.";
}

export function useVoiceInput({ onTranscript, onNeedsSetup, overrideSettings, isTest = false }: UseVoiceInputOptions) {
  const [state, setState] = useState<VoiceState>("idle");
  const [elapsedSec, setElapsedSec] = useState(0);
  const [level, setLevel] = useState(0);
  const [partialText, setPartialText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [failedClip, setFailedClip] = useState<Blob | null>(null);
  // The mic the last recording used, and (test only) the exact audio sent.
  const [micLabel, setMicLabel] = useState<string | null>(null);
  const [lastClip, setLastClip] = useState<Blob | null>(null);

  const streamRef = useRef<MediaStream | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const processorRef = useRef<ScriptProcessorNode | null>(null);
  const chunksRef = useRef<Float32Array[]>([]);
  const sampleRateRef = useRef<number>(16000);
  const timerRef = useRef<number | null>(null);
  const startedAtRef = useRef<number>(0);
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const browserFinalRef = useRef<string>("");
  const cancelledRef = useRef(false);
  // Monotonic generation token bumped on every start/cancel/unmount/retry so an
  // in-flight startup or transcription cannot leak a mic or flip state after a
  // cancel or chat switch.
  const sessionGenRef = useRef(0);
  // Set by stop() for the recording it is sending; cleared when a new one starts.
  const stoppingRef = useRef(false);
  // Set by the browser recognizer's onerror, so the onend that always follows keeps that message.
  const browserErroredRef = useRef(false);
  // Blocks a second start() while one is still awaiting fetches or mic permission.
  const startingRef = useRef(false);
  const mountedRef = useRef(true);
  const activeSettingsRef = useRef<VoiceSettings | null>(null);
  const stopRef = useRef<() => Promise<void>>(async () => {});

  const cleanupAudio = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    try {
      processorRef.current?.disconnect();
    } catch {
      // ignore
    }
    processorRef.current = null;
    if (audioCtxRef.current) {
      void audioCtxRef.current.close().catch(() => {});
      audioCtxRef.current = null;
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
    setLevel(0);
  }, []);

  const isStale = useCallback(
    (gen: number) => !mountedRef.current || cancelledRef.current || sessionGenRef.current !== gen,
    [],
  );

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      sessionGenRef.current += 1;
      mountedRef.current = false;
      cancelledRef.current = true;
      startingRef.current = false;
      cleanupAudio();
      try {
        recognitionRef.current?.abort();
      } catch {
        // ignore
      }
    };
  }, [cleanupAudio]);

  const sendClip = useCallback(
    async (wavBlob: Blob, cfg: VoiceSettings | null, gen: number) => {
      setState("transcribing");
      setError(null);
      try {
        const res = await transcribeAudio(wavBlob, {
          language: overrideSettings?.language ?? cfg?.language,
          mode: (overrideSettings?.mode ?? cfg?.mode) as VoiceMode | undefined,
          device: (overrideSettings?.device ?? cfg?.device) as VoiceDevicePref | undefined,
          test: isTest,
        });
        // Cancelled while the server worked: don't put the text in.
        if (isStale(gen)) return;
        const text = res.text.trim();
        if (!text) {
          setFailedClip(null);
          setState("error");
          setError(
            res.silent
              ? `The mic was almost silent (loudest moment ${res.peak_db ?? "?"} dB). Check that the right mic is chosen and not muted.`
              : "Didn't catch anything.",
          );
          return;
        }
        setFailedClip(null);
        setState("idle");
        onTranscript(text, res);
      } catch (e) {
        if (isStale(gen)) return;
        setFailedClip(wavBlob);
        setState("error");
        setError(e instanceof Error ? e.message : "Transcription failed.");
      }
    },
    [isStale, isTest, onTranscript, overrideSettings],
  );

  const startLocal = useCallback(
    async (cfg: VoiceSettings, gen: number) => {
      if (typeof window !== "undefined" && !window.isSecureContext) {
        setState("error");
        setError("Microphone access needs localhost or HTTPS (not plain http:// from another device).");
        return;
      }
      if (!navigator.mediaDevices?.getUserMedia) {
        setState("error");
        setError("This browser does not support microphone recording.");
        return;
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: micConstraints() });
        // Cancelled, superseded, or unmounted while the permission prompt was open: close this mic now.
        if (isStale(gen)) {
          stream.getTracks().forEach((t) => t.stop());
          return;
        }
        streamRef.current = stream;
        setMicLabel(stream.getAudioTracks()[0]?.label || null);
        const ctx = new AudioContext();
        audioCtxRef.current = ctx;
        sampleRateRef.current = ctx.sampleRate;
        chunksRef.current = [];
        activeSettingsRef.current = cfg;

        const source = ctx.createMediaStreamSource(stream);
        const processor = ctx.createScriptProcessor(4096, 1, 1);
        processorRef.current = processor;

        processor.onaudioprocess = (ev) => {
          if (sessionGenRef.current !== gen) return;
          const input = ev.inputBuffer.getChannelData(0);
          chunksRef.current.push(new Float32Array(input));
          let sum = 0;
          for (let i = 0; i < input.length; i++) sum += input[i] * input[i];
          const rms = Math.sqrt(sum / input.length);
          setLevel(Math.min(1, rms * 6));
        };

        source.connect(processor);
        processor.connect(ctx.destination);

        startedAtRef.current = Date.now();
        setElapsedSec(0);
        setError(null);
        setFailedClip(null);
        setState("recording");

        timerRef.current = window.setInterval(() => {
          const sec = Math.floor((Date.now() - startedAtRef.current) / 1000);
          setElapsedSec(sec);
          // Auto-stop right before the ~2 minute backend cap
          if (sec >= 118) {
            void stopRef.current();
          }
        }, 250);
      } catch (e) {
        if (isStale(gen)) return;
        cleanupAudio();
        setState("error");
        setError(micErrorMessage(e));
      }
    },
    [cleanupAudio, isStale],
  );

  const startBrowser = useCallback(
    (cfg: VoiceSettings) => {
      if (!hasBrowserSpeechRecognition()) {
        setState("error");
        setError("Browser speech recognition is not supported here. Switch to local model in Voice settings.");
        return;
      }
      const w = window as unknown as Record<string, new () => SpeechRecognitionLike>;
      const Ctor = w.SpeechRecognition || w.webkitSpeechRecognition;
      const rec = new Ctor();
      rec.continuous = true;
      rec.interimResults = true;
      const lang = overrideSettings?.language ?? cfg.language;
      if (lang && lang !== "auto") rec.lang = lang;

      browserErroredRef.current = false;
      browserFinalRef.current = "";
      setPartialText("");
      setError(null);
      setFailedClip(null);
      startedAtRef.current = Date.now();
      setElapsedSec(0);

      // Events from an earlier recognizer (cancelled, and a new one started
      // before its abort finished) must not touch the current session.
      const stale = () => recognitionRef.current !== rec;

      rec.onresult = (ev) => {
        if (stale()) return;
        let interim = "";
        for (let i = ev.resultIndex; i < ev.results.length; i++) {
          const r = ev.results[i];
          const transcript = r[0]?.transcript ?? "";
          if (r.isFinal) browserFinalRef.current += transcript + " ";
          else interim += transcript;
        }
        setPartialText((browserFinalRef.current + interim).trim());
      };

      rec.onerror = (ev) => {
        if (stale() || cancelledRef.current) return;
        browserErroredRef.current = true;
        cleanupAudio();
        recognitionRef.current = null; // onend will now see itself as stale
        setPartialText("");
        setState("error");
        if (ev.error === "not-allowed" || ev.error === "service-not-allowed") {
          setError("Microphone permission was blocked. Allow microphone access and try again.");
        } else if (ev.error === "no-speech") {
          setError("Didn't catch anything.");
        } else {
          setError(`Browser speech error: ${ev.error}`);
        }
      };

      rec.onend = () => {
        if (stale()) return;
        cleanupAudio();
        recognitionRef.current = null;
        if (cancelledRef.current) {
          setPartialText("");
          setState("idle");
          return;
        }
        if (browserErroredRef.current) {
          // onerror already set a specific message; keep it.
          setPartialText("");
          return;
        }
        const final = browserFinalRef.current.trim();
        setPartialText("");
        if (!final) {
          setState("error");
          setError("Didn't catch anything.");
          return;
        }
        setState("idle");
        onTranscript(final);
      };

      recognitionRef.current = rec;
      setState("recording");
      timerRef.current = window.setInterval(() => {
        setElapsedSec(Math.floor((Date.now() - startedAtRef.current) / 1000));
      }, 250);
      try {
        rec.start();
      } catch (e) {
        cleanupAudio();
        recognitionRef.current = null;
        setState("error");
        setError(micErrorMessage(e));
      }
    },
    [cleanupAudio, onTranscript, overrideSettings?.language],
  );

  const startInner = useCallback(async (gen: number) => {
    let cfg: VoiceSettings;
    try {
      cfg = await fetchVoiceSettings();
    } catch (e) {
      if (isStale(gen)) return;
      setState("error");
      setError(e instanceof Error ? e.message : "Could not load voice settings.");
      return;
    }
    if (isStale(gen)) return;

    const effectiveSource = overrideSettings?.source !== undefined ? overrideSettings.source : cfg.source;
    if (!effectiveSource) {
      setState("idle");
      onNeedsSetup?.();
      return;
    }

    if (effectiveSource === "browser") {
      startBrowser(cfg);
      return;
    }

    // Local mode: verify extra + model are installed before recording.
    try {
      const st = await fetchVoiceStatus();
      if (isStale(gen)) return;
      if (!st.extra_installed) {
        setState("idle");
        onNeedsSetup?.("Install the voice extra to use local transcription.");
        return;
      }
      if (!st.model.installed) {
        setState("idle");
        onNeedsSetup?.("Download the local speech model to get started.");
        return;
      }
    } catch (e) {
      if (isStale(gen)) return;
      setState("error");
      setError(e instanceof Error ? e.message : "Could not check voice status.");
      return;
    }

    if (isStale(gen)) return;
    await startLocal(cfg, gen);
  }, [isStale, onNeedsSetup, overrideSettings, startBrowser, startLocal]);

  const start = useCallback(async () => {
    if (startingRef.current || recognitionRef.current || streamRef.current) return;
    const gen = ++sessionGenRef.current;
    startingRef.current = true;
    cancelledRef.current = false;
    stoppingRef.current = false;
    setError(null);
    setState("starting");
    try {
      await startInner(gen);
    } finally {
      if (sessionGenRef.current === gen) {
        startingRef.current = false;
      }
    }
  }, [startInner]);

  const cancel = useCallback(() => {
    sessionGenRef.current += 1;
    cancelledRef.current = true;
    startingRef.current = false;
    if (recognitionRef.current) {
      try {
        recognitionRef.current.abort();
      } catch {
        // ignore
      }
      recognitionRef.current = null;
    }
    cleanupAudio();
    chunksRef.current = [];
    setPartialText("");
    setError(null);
    setState("idle");
  }, [cleanupAudio]);

  const stop = useCallback(async () => {
    if (startingRef.current) {
      cancel();
      return;
    }
    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch {
        // ignore
      }
      return;
    }
    // Claimed at once (state only changes on the next render): a second click,
    // or Stop then Cancel during the resample, must not send the clip again.
    if (state !== "recording" || stoppingRef.current) return;
    const gen = sessionGenRef.current;
    stoppingRef.current = true;
    const chunks = chunksRef.current;
    chunksRef.current = [];
    const rate = sampleRateRef.current;
    const cfg = activeSettingsRef.current;
    cleanupAudio();

    if (isStale(gen)) {
      if (mountedRef.current && sessionGenRef.current === gen) setState("idle");
      return;
    }

    const totalLen = chunks.reduce((acc, c) => acc + c.length, 0);
    if (totalLen === 0) {
      setState("error");
      setError("Didn't catch anything.");
      return;
    }
    const merged = new Float32Array(totalLen);
    let offset = 0;
    for (const c of chunks) {
      merged.set(c, offset);
      offset += c.length;
    }
    setState("transcribing");
    const pcm16k = await resampleTo16kHQ(merged, rate);
    // Cancelled (or closed) while resampling: drop the clip.
    if (isStale(gen)) return;
    const wav = encodePcm16Wav(pcm16k, 16000);
    if (isTest) setLastClip(wav);
    await sendClip(wav, cfg, gen);
  }, [cancel, cleanupAudio, isStale, isTest, sendClip, state]);

  useEffect(() => {
    stopRef.current = stop;
  }, [stop]);

  const retry = useCallback(async () => {
    if (!failedClip) return;
    const gen = ++sessionGenRef.current;
    cancelledRef.current = false; // a retry is a fresh request
    await sendClip(failedClip, activeSettingsRef.current, gen);
  }, [failedClip, sendClip]);

  const dismissError = useCallback(() => {
    setError(null);
    setFailedClip(null);
    setState("idle");
  }, []);

  return {
    micLabel,
    lastClip,
    state,
    elapsedSec,
    level,
    partialText,
    error,
    failedClip,
    start,
    stop,
    cancel,
    retry,
    dismissError,
  };
}

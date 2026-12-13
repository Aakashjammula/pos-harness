import { useCallback, useEffect, useRef, useState } from "react";
import {
  encodePcm16Wav,
  fetchVoiceSettings,
  fetchVoiceStatus,
  hasBrowserSpeechRecognition,
  resampleTo16k,
  transcribeAudio,
  type TranscribeResult,
  type VoiceDevicePref,
  type VoiceMode,
  type VoiceSettings,
} from "@/lib/voice";

export type VoiceState = "idle" | "recording" | "transcribing" | "error";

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

  useEffect(() => {
    return () => {
      cleanupAudio();
      try {
        recognitionRef.current?.abort();
      } catch {
        // ignore
      }
    };
  }, [cleanupAudio]);

  const sendClip = useCallback(
    async (wavBlob: Blob, cfg: VoiceSettings | null) => {
      setState("transcribing");
      setError(null);
      try {
        const res = await transcribeAudio(wavBlob, {
          language: overrideSettings?.language ?? cfg?.language,
          mode: (overrideSettings?.mode ?? cfg?.mode) as VoiceMode | undefined,
          device: (overrideSettings?.device ?? cfg?.device) as VoiceDevicePref | undefined,
          test: isTest,
        });
        const text = res.text.trim();
        if (!text) {
          setFailedClip(null);
          setState("error");
          setError("Didn't catch anything.");
          return;
        }
        setFailedClip(null);
        setState("idle");
        onTranscript(text, res);
      } catch (e) {
        setFailedClip(wavBlob);
        setState("error");
        setError(e instanceof Error ? e.message : "Transcription failed.");
      }
    },
    [isTest, onTranscript, overrideSettings],
  );

  const startLocal = useCallback(
    async (cfg: VoiceSettings) => {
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
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        streamRef.current = stream;
        const ctx = new AudioContext();
        audioCtxRef.current = ctx;
        sampleRateRef.current = ctx.sampleRate;
        chunksRef.current = [];
        cancelledRef.current = false;
        activeSettingsRef.current = cfg;

        const source = ctx.createMediaStreamSource(stream);
        const processor = ctx.createScriptProcessor(4096, 1, 1);
        processorRef.current = processor;

        processor.onaudioprocess = (ev) => {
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
        cleanupAudio();
        setState("error");
        setError(micErrorMessage(e));
      }
    },
    [cleanupAudio],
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

      cancelledRef.current = false;
      browserFinalRef.current = "";
      setPartialText("");
      setError(null);
      setFailedClip(null);
      startedAtRef.current = Date.now();
      setElapsedSec(0);

      rec.onresult = (ev) => {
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
        if (cancelledRef.current) return;
        cleanupAudio();
        recognitionRef.current = null;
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
        cleanupAudio();
        recognitionRef.current = null;
        if (cancelledRef.current) {
          setPartialText("");
          setState("idle");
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

  const start = useCallback(async () => {
    setError(null);
    let cfg: VoiceSettings;
    try {
      cfg = await fetchVoiceSettings();
    } catch (e) {
      setState("error");
      setError(e instanceof Error ? e.message : "Could not load voice settings.");
      return;
    }

    const effectiveSource = overrideSettings?.source !== undefined ? overrideSettings.source : cfg.source;
    if (!effectiveSource) {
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
      if (!st.extra_installed) {
        onNeedsSetup?.("Install the voice extra to use local transcription.");
        return;
      }
      if (!st.model.installed) {
        onNeedsSetup?.("Download the local speech model to get started.");
        return;
      }
    } catch (e) {
      setState("error");
      setError(e instanceof Error ? e.message : "Could not check voice status.");
      return;
    }

    await startLocal(cfg);
  }, [onNeedsSetup, overrideSettings, startBrowser, startLocal]);

  const stop = useCallback(async () => {
    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch {
        // ignore
      }
      return;
    }
    if (state !== "recording") return;
    const chunks = chunksRef.current;
    const rate = sampleRateRef.current;
    const cfg = activeSettingsRef.current;
    cleanupAudio();

    if (cancelledRef.current) {
      setState("idle");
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
    const pcm16k = resampleTo16k(merged, rate);
    const wav = encodePcm16Wav(pcm16k, 16000);
    await sendClip(wav, cfg);
  }, [cleanupAudio, sendClip, state]);

  useEffect(() => {
    stopRef.current = stop;
  }, [stop]);

  const cancel = useCallback(() => {
    cancelledRef.current = true;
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

  const retry = useCallback(async () => {
    if (!failedClip) return;
    await sendClip(failedClip, activeSettingsRef.current);
  }, [failedClip, sendClip]);

  const dismissError = useCallback(() => {
    setError(null);
    setFailedClip(null);
    setState("idle");
  }, []);

  return {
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

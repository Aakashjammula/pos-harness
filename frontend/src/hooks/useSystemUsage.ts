import { useEffect, useState, useSyncExternalStore } from "react";
import { fetchSystemUsage, type SystemUsage } from "@/lib/system";

// Live usage on or off (Settings -> System). Kept per browser: it only decides
// what this window asks the server for.
const LIVE_KEY = "pos.liveUsage";
const listeners = new Set<() => void>();
// Used when localStorage is blocked: the choice then lasts until a reload.
let fallback = true;

function readLive(): boolean {
  try {
    return localStorage.getItem(LIVE_KEY) !== "off";
  } catch {
    return fallback;
  }
}

export function setLiveUsage(on: boolean) {
  fallback = on;
  try {
    localStorage.setItem(LIVE_KEY, on ? "on" : "off");
  } catch {
    // blocked storage: see `fallback`
  }
  listeners.forEach((l) => l());
}

function subscribe(l: () => void) {
  listeners.add(l);
  window.addEventListener("storage", l); // changed in another tab
  return () => {
    listeners.delete(l);
    window.removeEventListener("storage", l);
  };
}

export function useLiveUsage(): boolean {
  return useSyncExternalStore(subscribe, readLive);
}

/** Polls /system/usage every `intervalMs` while the tab is visible.
 * `gpu: false` asks the server not to query the GPUs (CPU and RAM only), for
 * always-on views: polling a laptop GPU keeps it from going to sleep.
 * With live usage switched off nothing is polled and this is null, except with
 * `once`: views that need free memory to give advice then read it one time. */
export function useSystemUsage(intervalMs = 2000, enabled = true, gpu = true, once = false): SystemUsage | null {
  const live = useLiveUsage();
  const [usage, setUsage] = useState<SystemUsage | null>(null);

  useEffect(() => {
    if (!enabled || (!live && !once)) return;
    let timer: number | null = null;
    let controller: AbortController | null = null;
    let disposed = false;

    const poll = async () => {
      if (disposed || document.visibilityState !== "visible") return;
      controller?.abort();
      controller = new AbortController();
      try {
        const data = await fetchSystemUsage(controller.signal, gpu);
        if (!disposed) setUsage(data);
      } catch {
        // Transient network error or abort: keep last known reading.
      }
    };

    const start = () => {
      if (timer !== null) return;
      void poll();
      if (live) timer = window.setInterval(() => void poll(), intervalMs);
    };

    const stop = () => {
      if (timer !== null) {
        window.clearInterval(timer);
        timer = null;
      }
      controller?.abort();
      controller = null;
    };

    const onVisibility = () => {
      if (document.visibilityState === "visible") start();
      else stop();
    };

    if (document.visibilityState === "visible") start();
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      disposed = true;
      stop();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [intervalMs, enabled, gpu, live, once]);

  return live || once ? usage : null;
}

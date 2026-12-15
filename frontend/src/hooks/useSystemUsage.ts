import { useEffect, useState } from "react";
import { fetchSystemUsage, type SystemUsage } from "@/lib/system";

/** Polls /system/usage every `intervalMs` while the tab is visible.
 * `gpu: false` asks the server not to query the GPUs (CPU and RAM only), for
 * always-on views: polling a laptop GPU keeps it from going to sleep. */
export function useSystemUsage(intervalMs = 2000, enabled = true, gpu = true): SystemUsage | null {
  const [usage, setUsage] = useState<SystemUsage | null>(null);

  useEffect(() => {
    if (!enabled) return;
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
      timer = window.setInterval(() => void poll(), intervalMs);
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
  }, [intervalMs, enabled, gpu]);

  return usage;
}

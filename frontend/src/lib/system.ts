import { API_URL } from "./config";

export interface CpuHardware {
  model: string;
  cores: number | null;
  threads: number | null;
  avx2: boolean | null;
  avx512: boolean | null;
}

export interface GpuHardware {
  index: number;
  name: string;
  vendor: "nvidia" | "amd" | "intel" | "apple" | "unknown";
  vram_bytes: number | null;
  driver: string | null;
  backend: string;
}

export interface SystemHardware {
  cpu: CpuHardware;
  ram: { total_bytes: number | null };
  gpus: GpuHardware[];
  backends: string[];
}

export interface GpuProcess {
  pid: number;
  name: string;
  display_name: string;
  memory_bytes: number;
}

export interface GpuUsage {
  index: number;
  name: string;
  vendor: string;
  utilization_percent: number | null;
  /** A laptop GPU powered down while unused; not queried, so it stays asleep. */
  asleep?: boolean;
  memory_used_bytes: number | null;
  memory_total_bytes: number | null;
  memory_free_bytes: number | null;
  processes: GpuProcess[];
}

export interface SystemUsage {
  cpu_percent: number | null;
  ram: {
    used_bytes: number | null;
    total_bytes: number | null;
    percent: number | null;
  };
  gpus: GpuUsage[];
  /** False when the GPUs were not queried (`?gpu=0`): no usage numbers for them. */
  gpu_live?: boolean;
}

export async function fetchSystemHardware(refresh = false): Promise<SystemHardware> {
  const qs = refresh ? "?refresh=1" : "";
  const res = await fetch(`${API_URL}/system/hardware${qs}`);
  if (!res.ok) throw new Error(`Hardware check failed (${res.status})`);
  return res.json();
}

export async function fetchSystemUsage(signal?: AbortSignal, gpu = true): Promise<SystemUsage> {
  const res = await fetch(`${API_URL}/system/usage${gpu ? "" : "?gpu=0"}`, { signal });
  if (!res.ok) throw new Error(`Usage check failed (${res.status})`);
  return res.json();
}

const GIB = 1024 ** 3;

export function formatGiB(bytes: number | null | undefined, digits = 1): string {
  if (bytes == null || !Number.isFinite(bytes)) return "—";
  const gb = bytes / GIB;
  if (gb < 0.1 && bytes > 0) return `${Math.round(bytes / (1024 * 1024))} MB`;
  return `${gb.toFixed(digits)} GB`;
}

export function formatGiBShort(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes)) return "—";
  const gb = bytes / GIB;
  return gb >= 10 ? gb.toFixed(0) : gb.toFixed(1);
}

/** A GPU name short enough for a narrow row: drops the vendor's company
 * words and keeps the marketing name in brackets when there is one
 * ("Intel Corporation Alder Lake-P GT2 [Iris Xe Graphics]" -> "Iris Xe Graphics"). */
export function shortGpuName(name: string): string {
  const bracket = name.match(/\[([^\]]+)\]/);
  if (bracket) return bracket[1].trim();
  return name
    .replace(/^(NVIDIA Corporation|NVIDIA|Advanced Micro Devices, Inc\.|AMD|Intel Corporation|Intel\(R\)|Intel)\s+/i, "")
    .replace(/^GeForce\s+/i, "")
    .trim();
}

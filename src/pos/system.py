"""System hardware detection and live CPU / RAM / GPU utilization.

Every hardware probe is wrapped so a missing driver, unsupported OS, or
permission error degrades to "unknown" / None rather than failing the request.
"""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

try:
    import psutil  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - installed as a core dependency
    psutil = None

try:
    import pynvml as _pynvml  # type: ignore[import-untyped]
except Exception:
    _pynvml = None

_DRM_ROOT = Path("/sys/class/drm")
_PROC_CPUINFO = Path("/proc/cpuinfo")
_PCI_ROOT = Path("/sys/bus/pci/devices")

_VENDOR_IDS = {
    "0x10de": "nvidia",
    "0x1002": "amd",
    "0x8086": "intel",
}

_hw_lock = threading.Lock()
_hw_cache: dict[str, Any] | None = None

_nvml_lock = threading.Lock()
_nvml_ready: bool | None = None

# Prime psutil's non-blocking cpu_percent counter so the first poll isn't 0.0.
if psutil is not None:
    try:
        psutil.cpu_percent(interval=None)
    except Exception:
        pass

# cpu_percent(interval=None) measures since the previous call by anyone, so
# several views polling at once would each see a few-ms window (0 or 100%).
# Readings are shared and refreshed at most once per _CPU_MIN_WINDOW seconds.
_CPU_MIN_WINDOW = 1.0
_cpu_lock = threading.Lock()
_cpu_last: tuple[float, float] | None = None  # (monotonic time, percent)


def _cpu_percent() -> float:
    global _cpu_last
    with _cpu_lock:
        now = time.monotonic()
        if _cpu_last is not None and now - _cpu_last[0] < _CPU_MIN_WINDOW:
            return _cpu_last[1]
        pct = float(psutil.cpu_percent(interval=None))
        _cpu_last = (now, pct)
        return pct


def _ensure_nvml() -> Any | None:
    """Initializes NVML once and returns the module, or None if unavailable."""
    global _nvml_ready
    if _pynvml is None:
        return None
    with _nvml_lock:
        if _nvml_ready is True:
            return _pynvml
        if _nvml_ready is False:
            return None
        try:
            _pynvml.nvmlInit()
            _nvml_ready = True
            return _pynvml
        except Exception:
            _nvml_ready = False
            return None


def _reset_caches() -> None:
    """Clears cached hardware info and NVML state (used by tests and refresh)."""
    global _hw_cache, _nvml_ready, _cpu_last
    with _hw_lock:
        _hw_cache = None
    with _nvml_lock:
        _nvml_ready = None
    with _cpu_lock:
        _cpu_last = None


def _decode_str(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace").strip()
    return str(value).strip()


def _probe_cpu() -> dict[str, Any]:
    model = "unknown"
    avx2: bool | None = None
    avx512: bool | None = None
    cores: int | None = None
    threads: int | None = None

    if psutil is not None:
        try:
            cores = psutil.cpu_count(logical=False)
            threads = psutil.cpu_count(logical=True)
        except Exception:
            pass

    if sys.platform.startswith("linux"):
        try:
            text = _PROC_CPUINFO.read_text(encoding="utf-8", errors="ignore")
            for line in text.splitlines():
                if ":" not in line:
                    continue
                key, val = (p.strip() for p in line.split(":", 1))
                if key == "model name" and model == "unknown" and val:
                    model = val
                elif key == "flags" and avx2 is None:
                    flags = set(val.split())
                    avx2 = "avx2" in flags
                    avx512 = "avx512f" in flags
                if model != "unknown" and avx2 is not None:
                    break
        except Exception:
            pass
    elif sys.platform == "darwin":
        try:
            out = subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                text=True,
                timeout=2,
                stderr=subprocess.DEVNULL,
            ).strip()
            if out:
                model = out
        except Exception:
            pass
        for flag_name, key in (("hw.optional.avx2_0", "avx2"), ("hw.optional.avx512f", "avx512")):
            try:
                out = subprocess.check_output(
                    ["sysctl", "-n", flag_name],
                    text=True,
                    timeout=2,
                    stderr=subprocess.DEVNULL,
                ).strip()
                if key == "avx2":
                    avx2 = out == "1"
                else:
                    avx512 = out == "1"
            except Exception:
                pass

    if model == "unknown":
        try:
            proc = platform.processor()
            if proc:
                model = proc
        except Exception:
            pass

    return {
        "model": model,
        "cores": cores,
        "threads": threads,
        "avx2": avx2,
        "avx512": avx512,
    }


def _probe_ram() -> dict[str, Any]:
    total: int | None = None
    if psutil is not None:
        try:
            total = int(psutil.virtual_memory().total)
        except Exception:
            total = None
    return {"total_bytes": total}


def _probe_nvml_hardware() -> list[dict[str, Any]]:
    nvml = _ensure_nvml()
    if nvml is None:
        return []
    gpus: list[dict[str, Any]] = []
    try:
        driver = _decode_str(nvml.nvmlSystemGetDriverVersion())
    except Exception:
        driver = None
    try:
        count = int(nvml.nvmlDeviceGetCount())
    except Exception:
        return []
    for i in range(count):
        try:
            handle = nvml.nvmlDeviceGetHandleByIndex(i)
            name = _decode_str(nvml.nvmlDeviceGetName(handle))
            mem = nvml.nvmlDeviceGetMemoryInfo(handle)
            vram = int(mem.total) if getattr(mem, "total", None) is not None else None
            gpus.append({
                "index": i,
                "name": name or f"NVIDIA GPU {i}",
                "vendor": "nvidia",
                "vram_bytes": vram,
                "driver": driver,
                "backend": "cuda",
            })
        except Exception:
            continue
    return gpus


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return None


def _read_int(path: Path) -> int | None:
    raw = _read_text(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _lspci_name(slot: str) -> str | None:
    if not slot:
        return None
    try:
        out = subprocess.check_output(
            ["lspci", "-s", slot],
            text=True,
            timeout=2,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return None
    if not out:
        return None
    # e.g. "00:02.0 VGA compatible controller: Intel Corporation Alder Lake-P Integrated Graphics Controller (rev 0c)"
    parts = out.split(": ", 2)
    name = parts[-1] if parts else out
    name = re.sub(r"\s*\(rev [^)]+\)\s*$", "", name).strip()
    return name or None


def _drm_cards() -> list[tuple[str, Path]]:
    """Sorted list of (card_name, device_dir) under /sys/class/drm."""
    if not _DRM_ROOT.is_dir():
        return []
    out: list[tuple[str, Path]] = []
    try:
        for entry in sorted(_DRM_ROOT.iterdir(), key=lambda p: p.name):
            if not re.fullmatch(r"card\d+", entry.name):
                continue
            dev = entry / "device"
            if dev.is_dir():
                out.append((entry.name, dev))
    except OSError:
        return []
    return out


def _probe_drm_hardware(skip_nvidia: bool, start_index: int) -> list[dict[str, Any]]:
    if not sys.platform.startswith("linux"):
        return []
    gpus: list[dict[str, Any]] = []
    idx = start_index
    for card_name, dev in _drm_cards():
        vendor_hex = (_read_text(dev / "vendor") or "").lower()
        vendor = _VENDOR_IDS.get(vendor_hex, "unknown")
        if vendor == "nvidia" and skip_nvidia:
            continue
        vram = _read_int(dev / "mem_info_vram_total")
        uevent = _read_text(dev / "uevent") or ""
        slot = ""
        driver: str | None = None
        for line in uevent.splitlines():
            if line.startswith("PCI_SLOT_NAME="):
                slot = line.split("=", 1)[1].strip()
            elif line.startswith("DRIVER="):
                driver = line.split("=", 1)[1].strip() or None
        name = (
            _read_text(dev / "product_name")
            or _lspci_name(slot)
            or (f"{vendor.upper()} GPU ({card_name})" if vendor != "unknown" else f"GPU ({card_name})")
        )
        gpus.append({
            "index": idx,
            "name": name,
            "vendor": vendor,
            "vram_bytes": vram,
            "driver": driver,
            "backend": "vulkan" if vendor in ("amd", "intel", "nvidia") else "unknown",
            "_drm_card": card_name,
        })
        idx += 1
    return gpus


def _probe_apple_hardware(start_index: int) -> list[dict[str, Any]]:
    if sys.platform != "darwin":
        return []
    try:
        raw = subprocess.check_output(
            ["system_profiler", "SPDisplaysDataType", "-json"],
            text=True,
            timeout=4,
            stderr=subprocess.DEVNULL,
        )
        data = json.loads(raw)
        displays = data.get("SPDisplaysDataType") or []
    except Exception:
        return []
    gpus: list[dict[str, Any]] = []
    idx = start_index
    for item in displays:
        name = str(item.get("sppci_model") or item.get("_name") or "Apple GPU").strip()
        lower = name.lower()
        vendor = "apple" if "apple" in lower else ("amd" if "amd" in lower or "radeon" in lower else ("intel" if "intel" in lower else "unknown"))
        vram_bytes: int | None = None
        if vendor == "apple":
            vram_bytes = _probe_ram().get("total_bytes")
        gpus.append({
            "index": idx,
            "name": name,
            "vendor": vendor,
            "vram_bytes": vram_bytes,
            "driver": None,
            "backend": "metal",
        })
        idx += 1
    return gpus


def _probe_windows_hardware(skip_nvidia: bool, start_index: int) -> list[dict[str, Any]]:
    if sys.platform != "win32":
        return []
    try:
        raw = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM,DriverVersion | ConvertTo-Json -Compress",
            ],
            text=True,
            timeout=4,
            stderr=subprocess.DEVNULL,
        ).strip()
        if not raw:
            return []
        parsed = json.loads(raw)
        items = parsed if isinstance(parsed, list) else [parsed]
    except Exception:
        return []
    gpus: list[dict[str, Any]] = []
    idx = start_index
    for item in items:
        name = str(item.get("Name") or "GPU").strip()
        lower = name.lower()
        vendor = (
            "nvidia" if "nvidia" in lower
            else "amd" if ("amd" in lower or "radeon" in lower)
            else "intel" if "intel" in lower
            else "unknown"
        )
        if vendor == "nvidia" and skip_nvidia:
            continue
        ram_val = item.get("AdapterRAM")
        vram = int(ram_val) if isinstance(ram_val, (int, float)) and ram_val > 0 else None
        gpus.append({
            "index": idx,
            "name": name,
            "vendor": vendor,
            "vram_bytes": vram,
            "driver": str(item.get("DriverVersion") or "") or None,
            "backend": "vulkan",
        })
        idx += 1
    return gpus


def _probe_backends(gpus: list[dict[str, Any]]) -> list[str]:
    """Compute backends this machine can likely use, inferred from its GPUs
    and installed drivers. transcribe_cpp.backends() is deliberately not
    called here: enumerating CUDA/Vulkan devices opens the GPU driver in this
    process, which can wake a sleeping laptop GPU and keep it awake. Voice asks
    the runtime itself, only when voice is used."""
    found: list[str] = ["cpu"]
    for gpu in gpus:
        vendor = gpu.get("vendor")
        if vendor == "nvidia" and "cuda" not in found:
            found.append("cuda")
        if vendor == "apple" and "metal" not in found:
            found.append("metal")
        if vendor in ("nvidia", "amd", "intel"):
            if sys.platform.startswith("linux"):
                icd_dirs = (Path("/usr/share/vulkan/icd.d"), Path("/etc/vulkan/icd.d"))
                if any(d.is_dir() and any(d.glob("*.json")) for d in icd_dirs):
                    if "vulkan" not in found:
                        found.append("vulkan")
            elif sys.platform == "win32" and "vulkan" not in found:
                found.append("vulkan")
    return found


def _public_gpu_hw(gpu: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in gpu.items() if not k.startswith("_")}


def hardware(refresh: bool = False) -> dict[str, Any]:
    """Detects CPU, RAM, GPUs, and available compute backends (cached)."""
    global _hw_cache
    with _hw_lock:
        if _hw_cache is not None and not refresh:
            return {
                "cpu": dict(_hw_cache["cpu"]),
                "ram": dict(_hw_cache["ram"]),
                "gpus": [_public_gpu_hw(g) for g in _hw_cache["gpus"]],
                "backends": list(_hw_cache["backends"]),
            }

    cpu = _probe_cpu()
    ram = _probe_ram()
    nvml_gpus = _probe_nvml_hardware()
    has_nvml = len(nvml_gpus) > 0

    other_gpus: list[dict[str, Any]] = []
    if sys.platform.startswith("linux"):
        other_gpus = _probe_drm_hardware(skip_nvidia=has_nvml, start_index=len(nvml_gpus))
    elif sys.platform == "darwin":
        other_gpus = _probe_apple_hardware(start_index=len(nvml_gpus))
    elif sys.platform == "win32":
        other_gpus = _probe_windows_hardware(skip_nvidia=has_nvml, start_index=len(nvml_gpus))

    all_gpus = nvml_gpus + other_gpus
    backends = _probe_backends(all_gpus)
    snapshot = {
        "cpu": cpu,
        "ram": ram,
        "gpus": all_gpus,
        "backends": backends,
    }
    with _hw_lock:
        _hw_cache = snapshot
    return {
        "cpu": dict(cpu),
        "ram": dict(ram),
        "gpus": [_public_gpu_hw(g) for g in all_gpus],
        "backends": list(backends),
    }


def _short_process_name(pid: int) -> tuple[str, str]:
    """Returns (raw_name, friendly_display_name) for a PID."""
    if psutil is None:
        return f"pid-{pid}", f"pid-{pid}"
    try:
        proc = psutil.Process(pid)
        name = proc.name() or f"pid-{pid}"
        try:
            exe = proc.exe() or ""
        except Exception:
            exe = ""
        try:
            cmdline = " ".join(proc.cmdline())
        except Exception:
            cmdline = ""
    except Exception:
        return f"pid-{pid}", f"pid-{pid}"

    haystack = f"{exe} {cmdline}".lower()
    if "lmstudio" in haystack or "lm-studio" in haystack or "lm studio" in haystack:
        return name, f"{name} (LM Studio)" if "lm" not in name.lower() else name
    if "ollama" in haystack and "ollama" not in name.lower():
        return name, f"{name} (Ollama)"
    if "vllm" in haystack and "vllm" not in name.lower():
        return name, f"{name} (vLLM)"
    return name, name


def _nvml_gpu_processes(nvml: Any, handle: Any) -> list[dict[str, Any]]:
    by_pid: dict[int, int] = {}
    for fn_name in ("nvmlDeviceGetComputeRunningProcesses", "nvmlDeviceGetGraphicsRunningProcesses"):
        fn = getattr(nvml, fn_name, None)
        if fn is None:
            continue
        try:
            procs = fn(handle)
        except Exception:
            continue
        for p in procs:
            pid = getattr(p, "pid", None)
            mem = getattr(p, "usedGpuMemory", None)
            if pid is None:
                continue
            mem_int = int(mem) if isinstance(mem, int) and mem > 0 else 0
            by_pid[int(pid)] = max(by_pid.get(int(pid), 0), mem_int)
    out: list[dict[str, Any]] = []
    for pid, mem_bytes in sorted(by_pid.items(), key=lambda kv: kv[1], reverse=True):
        raw_name, display_name = _short_process_name(pid)
        out.append({
            "pid": pid,
            "name": raw_name,
            "display_name": display_name,
            "memory_bytes": mem_bytes,
        })
    return out


def _probe_nvml_usage() -> list[dict[str, Any]]:
    nvml = _ensure_nvml()
    if nvml is None:
        return []
    out: list[dict[str, Any]] = []
    try:
        count = int(nvml.nvmlDeviceGetCount())
    except Exception:
        return []
    for i in range(count):
        try:
            handle = nvml.nvmlDeviceGetHandleByIndex(i)
            name = _decode_str(nvml.nvmlDeviceGetName(handle)) or f"NVIDIA GPU {i}"
            try:
                util = nvml.nvmlDeviceGetUtilizationRates(handle)
                util_pct: float | None = float(util.gpu)
            except Exception:
                util_pct = None
            try:
                mem = nvml.nvmlDeviceGetMemoryInfo(handle)
                used = int(mem.used)
                total = int(mem.total)
                free = int(mem.free) if getattr(mem, "free", None) is not None else max(0, total - used)
            except Exception:
                used = total = free = None
            procs = _nvml_gpu_processes(nvml, handle)
            out.append({
                "index": i,
                "name": name,
                "vendor": "nvidia",
                "utilization_percent": util_pct,
                "memory_used_bytes": used,
                "memory_total_bytes": total,
                "memory_free_bytes": free,
                "processes": procs,
            })
        except Exception:
            continue
    return out


def _probe_drm_usage(gpu_hw: dict[str, Any]) -> dict[str, Any]:
    card = gpu_hw.get("_drm_card")
    vendor = gpu_hw.get("vendor", "unknown")
    util_pct: float | None = None
    used: int | None = None
    total: int | None = gpu_hw.get("vram_bytes")
    free: int | None = None

    if card and vendor == "amd":
        dev = _DRM_ROOT / card / "device"
        busy = _read_int(dev / "gpu_busy_percent")
        if busy is not None:
            util_pct = float(busy)
        vram_used = _read_int(dev / "mem_info_vram_used")
        vram_total = _read_int(dev / "mem_info_vram_total") or total
        if vram_used is not None:
            used = vram_used
        if vram_total is not None:
            total = vram_total
        if used is not None and total is not None:
            free = max(0, total - used)

    return {
        "index": gpu_hw["index"],
        "name": gpu_hw["name"],
        "vendor": vendor,
        "utilization_percent": util_pct,
        "memory_used_bytes": used,
        "memory_total_bytes": total,
        "memory_free_bytes": free,
        "processes": [],
    }


def _nvidia_gpus_asleep() -> bool:
    """Whether every NVIDIA display card is runtime-suspended (a laptop dGPU
    powered down while unused). Querying it through NVML would wake it every
    poll and drain the battery. Reading the power state from sysfs does not."""
    states: list[str] = []
    try:
        devices = list(_PCI_ROOT.iterdir())
    except OSError:
        return False
    for dev in devices:
        try:
            if (dev / "vendor").read_text().strip().lower() != "0x10de":
                continue
            if not (dev / "class").read_text().strip().startswith("0x03"):  # display controller
                continue
            states.append((dev / "power" / "runtime_status").read_text().strip())
        except OSError:
            continue
    return bool(states) and all(st == "suspended" for st in states)


def _gpu_unqueried(gpu_hw: dict[str, Any]) -> dict[str, Any]:
    """A GPU as known from the hardware scan, without asking it anything."""
    return {
        "index": gpu_hw["index"],
        "name": gpu_hw["name"],
        "vendor": gpu_hw.get("vendor", "unknown"),
        "utilization_percent": None,
        "memory_used_bytes": None,
        "memory_total_bytes": gpu_hw.get("vram_bytes"),
        "memory_free_bytes": None,
        "processes": [],
    }


def usage(gpu: bool = True) -> dict[str, Any]:
    """Live CPU %, RAM usage, and per-GPU utilization/memory/processes.

    `gpu=False` asks the GPUs nothing (no NVML, no sysfs counters): their
    names and sizes come from the cached hardware scan. The always-visible
    sidebar polls that way, so a laptop GPU isn't kept awake by a 2 s poll;
    the full reading is for views the user opened.
    """
    cpu_pct: float | None = None
    ram_used: int | None = None
    ram_total: int | None = None
    ram_pct: float | None = None

    if psutil is not None:
        try:
            cpu_pct = round(_cpu_percent(), 1)
        except Exception:
            cpu_pct = None
        try:
            vm = psutil.virtual_memory()
            ram_used = int(vm.used)
            ram_total = int(vm.total)
            ram_pct = round(float(vm.percent), 1)
        except Exception:
            pass

    # Ensure hardware cache is populated so we know non-NVML GPUs too.
    if _hw_cache is None:
        hardware()
    with _hw_lock:
        cached_gpus = list(_hw_cache["gpus"]) if _hw_cache else []

    asleep = _nvidia_gpus_asleep()
    if not gpu:
        gpus_light = [_gpu_unqueried(g) for g in cached_gpus]
        for entry in gpus_light:
            if asleep and entry["vendor"] == "nvidia":
                entry["asleep"] = True
        gpus_light.sort(key=lambda g: g["index"])
        return {
            "cpu_percent": cpu_pct,
            "ram": {"used_bytes": ram_used, "total_bytes": ram_total, "percent": ram_pct},
            "gpus": gpus_light,
            "gpu_live": False,
        }
    nvml_usage = [] if asleep else _probe_nvml_usage()
    nvml_indices = {g["index"] for g in nvml_usage}
    gpus = list(nvml_usage)

    for hw_gpu in cached_gpus:
        if hw_gpu["vendor"] == "nvidia" and hw_gpu["index"] in nvml_indices:
            continue
        entry = _probe_drm_usage(hw_gpu)
        if asleep and hw_gpu["vendor"] == "nvidia":
            # Powered down: idle, and nothing is using its memory.
            entry["asleep"] = True
            entry["utilization_percent"] = 0.0
        gpus.append(entry)

    gpus.sort(key=lambda g: g["index"])

    return {
        "cpu_percent": cpu_pct,
        "ram": {
            "used_bytes": ram_used,
            "total_bytes": ram_total,
            "percent": ram_pct,
        },
        "gpus": gpus,
        "gpu_live": True,
    }

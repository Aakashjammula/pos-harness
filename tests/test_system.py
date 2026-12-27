"""Tests for system hardware detection, live usage, and /system routes."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from pos import system
from pos.app import app


@pytest.fixture(autouse=True)
def _clean_system_caches():
    system._reset_caches()
    yield
    system._reset_caches()


def _fake_nvml(
    *,
    name: str = "NVIDIA GeForce RTX 4060 Laptop GPU",
    driver: str = "560.35.03",
    total: int = 8 * 1024**3,
    used: int = 6 * 1024**3,
    util: int = 15,
    procs: list[tuple[int, int]] | None = None,
):
    handle = object()
    proc_objs = [SimpleNamespace(pid=pid, usedGpuMemory=mem) for pid, mem in (procs or [])]

    return SimpleNamespace(
        nvmlInit=lambda: None,
        nvmlSystemGetDriverVersion=lambda: driver.encode("utf-8"),
        nvmlDeviceGetCount=lambda: 1,
        nvmlDeviceGetHandleByIndex=lambda i: handle,
        nvmlDeviceGetName=lambda h: name.encode("utf-8"),
        nvmlDeviceGetMemoryInfo=lambda h: SimpleNamespace(total=total, used=used, free=total - used),
        nvmlDeviceGetUtilizationRates=lambda h: SimpleNamespace(gpu=util, memory=75),
        nvmlDeviceGetComputeRunningProcesses=lambda h: proc_objs,
        nvmlDeviceGetGraphicsRunningProcesses=lambda h: [],
    )


def _fake_psutil(
    *,
    cores: int = 8,
    threads: int = 16,
    cpu_pct: float = 23.4,
    ram_total: int = 16 * 1024**3,
    ram_used: int = 6 * 1024**3,
    ram_pct: float = 37.5,
    processes: dict[int, tuple[str, str, list[str]]] | None = None,
):
    procs = processes or {}

    class _FakeProc:
        def __init__(self, pid: int):
            if pid not in procs:
                raise OSError("no such process")
            self._name, self._exe, self._cmd = procs[pid]

        def name(self):
            return self._name

        def exe(self):
            return self._exe

        def cmdline(self):
            return self._cmd

    return SimpleNamespace(
        cpu_count=lambda logical=True: threads if logical else cores,
        cpu_percent=lambda interval=None: cpu_pct,
        virtual_memory=lambda: SimpleNamespace(total=ram_total, used=ram_used, percent=ram_pct),
        Process=_FakeProc,
    )


def test_hardware_and_usage_with_fake_nvml_and_psutil(monkeypatch, tmp_path: Path):
    cpuinfo = tmp_path / "cpuinfo"
    cpuinfo.write_text("model name\t: Test Core i7\nflags\t\t: fpu avx2 sse\n", encoding="utf-8")
    drm = tmp_path / "drm"
    drm.mkdir()

    monkeypatch.setattr(system, "_PROC_CPUINFO", cpuinfo)
    monkeypatch.setattr(system, "_DRM_ROOT", drm)
    # Not this machine's own card: a laptop's may be asleep, which reads as 0%.
    monkeypatch.setattr(system, "_PCI_ROOT", tmp_path / "pci")
    monkeypatch.setattr(system.sys, "platform", "linux")
    monkeypatch.setattr(system, "psutil", _fake_psutil(
        processes={4242: ("llama-server", "/home/user/.lmstudio/bin/llama-server", ["--model", "qwen"])}
    ))
    monkeypatch.setattr(system, "_pynvml", _fake_nvml(procs=[(4242, 6 * 1024**3)]))

    hw = system.hardware(refresh=True)
    assert hw["cpu"]["model"] == "Test Core i7"
    assert hw["cpu"]["cores"] == 8
    assert hw["cpu"]["threads"] == 16
    assert hw["cpu"]["avx2"] is True
    assert hw["cpu"]["avx512"] is False
    assert hw["ram"]["total_bytes"] == 16 * 1024**3
    assert len(hw["gpus"]) == 1
    assert hw["gpus"][0]["vendor"] == "nvidia"
    assert hw["gpus"][0]["driver"] == "560.35.03"
    assert "cpu" in hw["backends"]
    assert "cuda" in hw["backends"]

    u = system.usage()
    assert u["cpu_percent"] == 23.4
    assert u["ram"]["used_bytes"] == 6 * 1024**3
    assert len(u["gpus"]) == 1
    gpu = u["gpus"][0]
    assert gpu["utilization_percent"] == 15.0
    assert gpu["memory_free_bytes"] == 2 * 1024**3
    assert len(gpu["processes"]) == 1
    assert gpu["processes"][0]["display_name"] == "llama-server (LM Studio)"


def test_amd_sysfs_hardware_and_usage(monkeypatch, tmp_path: Path):
    drm = tmp_path / "drm"
    dev = drm / "card0" / "device"
    dev.mkdir(parents=True)
    (dev / "vendor").write_text("0x1002\n", encoding="utf-8")
    (dev / "product_name").write_text("AMD Radeon RX 7800 XT\n", encoding="utf-8")
    (dev / "mem_info_vram_total").write_text(str(16 * 1024**3), encoding="utf-8")
    (dev / "mem_info_vram_used").write_text(str(4 * 1024**3), encoding="utf-8")
    (dev / "gpu_busy_percent").write_text("42\n", encoding="utf-8")
    (dev / "uevent").write_text("DRIVER=amdgpu\n", encoding="utf-8")

    monkeypatch.setattr(system, "_DRM_ROOT", drm)
    monkeypatch.setattr(system, "_pynvml", None)
    monkeypatch.setattr(system, "psutil", _fake_psutil())
    monkeypatch.setattr(system.sys, "platform", "linux")

    hw = system.hardware(refresh=True)
    assert len(hw["gpus"]) == 1
    assert hw["gpus"][0]["vendor"] == "amd"
    assert hw["gpus"][0]["name"] == "AMD Radeon RX 7800 XT"
    assert hw["gpus"][0]["driver"] == "amdgpu"

    u = system.usage()
    assert len(u["gpus"]) == 1
    assert u["gpus"][0]["utilization_percent"] == 42.0
    assert u["gpus"][0]["memory_used_bytes"] == 4 * 1024**3
    assert u["gpus"][0]["memory_free_bytes"] == 12 * 1024**3


def test_no_gpu_machine(monkeypatch, tmp_path: Path):
    drm = tmp_path / "drm"
    drm.mkdir()
    monkeypatch.setattr(system, "_DRM_ROOT", drm)
    monkeypatch.setattr(system, "_pynvml", None)
    monkeypatch.setattr(system, "psutil", _fake_psutil())
    monkeypatch.setattr(system.sys, "platform", "linux")

    hw = system.hardware(refresh=True)
    assert hw["gpus"] == []
    assert "cpu" in hw["backends"]

    u = system.usage()
    assert u["gpus"] == []
    assert u["cpu_percent"] == 23.4


def test_failing_probes_degrade_to_unknown(monkeypatch):
    def boom(*_a, **_kw):
        raise RuntimeError("probe exploded")

    broken_psutil = SimpleNamespace(
        cpu_count=boom,
        cpu_percent=boom,
        virtual_memory=boom,
        Process=boom,
    )
    broken_nvml = SimpleNamespace(nvmlInit=boom)

    monkeypatch.setattr(system, "psutil", broken_psutil)
    monkeypatch.setattr(system, "_pynvml", broken_nvml)
    monkeypatch.setattr(system, "_PROC_CPUINFO", Path("/nonexistent/cpuinfo"))
    monkeypatch.setattr(system, "_DRM_ROOT", Path("/nonexistent/drm"))
    monkeypatch.setattr(system.sys, "platform", "linux")
    monkeypatch.setattr(system.platform, "processor", boom)

    hw = system.hardware(refresh=True)
    assert hw["cpu"]["model"] == "unknown"
    assert hw["cpu"]["cores"] is None
    assert hw["ram"]["total_bytes"] is None
    assert hw["gpus"] == []

    u = system.usage()
    assert u["cpu_percent"] is None
    assert u["ram"]["used_bytes"] is None
    assert u["gpus"] == []


def test_routes_require_auth_and_return_shapes(monkeypatch, tmp_path: Path):
    drm = tmp_path / "drm"
    drm.mkdir()
    monkeypatch.setattr(system, "_DRM_ROOT", drm)
    monkeypatch.setattr(system, "_pynvml", _fake_nvml())
    monkeypatch.setattr(system, "psutil", _fake_psutil())

    client = TestClient(app)
    r_hw = client.get("/system/hardware")
    assert r_hw.status_code == 200
    assert "cpu" in r_hw.json()
    assert "gpus" in r_hw.json()

    r_hw_refresh = client.get("/system/hardware?refresh=1")
    assert r_hw_refresh.status_code == 200

    r_usage = client.get("/system/usage")
    assert r_usage.status_code == 200
    assert r_usage.json()["cpu_percent"] == 23.4

    # Without auth cookie -> 401
    stranger = TestClient(app)
    stranger.cookies.clear()
    assert stranger.get("/system/hardware").status_code == 401
    assert stranger.get("/system/usage").status_code == 401


@pytest.mark.skipif(sys.platform == "win32", reason="Linux sysfs PCI slot names contain colons")
def test_sleeping_nvidia_gpu_is_not_woken(tmp_path, monkeypatch):
    """A runtime-suspended laptop dGPU is reported asleep without NVML calls,
    which would wake it every poll."""
    def pci(slot: str, vendor: str, cls: str, status: str) -> None:
        d = tmp_path / slot
        (d / "power").mkdir(parents=True)
        (d / "vendor").write_text(vendor + "\n")
        (d / "class").write_text(cls + "\n")
        (d / "power" / "runtime_status").write_text(status + "\n")

    pci("0000:01:00.0", "0x10de", "0x030000", "suspended")
    pci("0000:01:00.1", "0x10de", "0x040300", "active")  # its HDMI audio: ignored
    pci("0000:00:02.0", "0x8086", "0x030000", "active")  # the iGPU: not NVIDIA
    monkeypatch.setattr(system, "_PCI_ROOT", tmp_path)
    assert system._nvidia_gpus_asleep() is True

    called: list[int] = []
    monkeypatch.setattr(system, "_probe_nvml_usage", lambda: called.append(1) or [])
    monkeypatch.setattr(system, "_hw_cache", {"gpus": [
        {"index": 0, "name": "RTX 4060", "vendor": "nvidia", "vram_bytes": 8 * 1024**3},
    ]})
    gpu = system.usage()["gpus"][0]
    assert called == []
    assert gpu["asleep"] is True and gpu["utilization_percent"] == 0.0

    (tmp_path / "0000:01:00.0" / "power" / "runtime_status").write_text("active\n")
    assert system._nvidia_gpus_asleep() is False


def test_light_usage_does_not_query_gpus(monkeypatch):
    """The always-on sidebar polls with gpu=0: no NVML and no sysfs GPU reads."""
    monkeypatch.setattr(system, "_hw_cache", {"gpus": [
        {"index": 0, "name": "RTX 4060", "vendor": "nvidia", "vram_bytes": 8 * 1024**3},
    ]})
    monkeypatch.setattr(system, "_nvidia_gpus_asleep", lambda: False)

    def boom(*_a, **_k):
        raise AssertionError("GPU queried")

    monkeypatch.setattr(system, "_probe_nvml_usage", boom)
    monkeypatch.setattr(system, "_probe_drm_usage", boom)
    u = system.usage(gpu=False)
    assert u["gpu_live"] is False
    assert u["gpus"][0]["memory_total_bytes"] == 8 * 1024**3
    assert u["gpus"][0]["utilization_percent"] is None

    r = TestClient(app).get("/system/usage?gpu=0")
    assert r.status_code == 200 and r.json()["gpu_live"] is False


def test_hardware_scan_does_not_enumerate_voice_backends(monkeypatch):
    """transcribe_cpp.backends() opens the GPU driver; the scan must not call it."""
    import sys
    from types import SimpleNamespace as NS

    calls: list[int] = []
    monkeypatch.setitem(sys.modules, "transcribe_cpp", NS(backends=lambda: calls.append(1) or []))
    found = system._probe_backends([{"vendor": "nvidia"}])
    assert calls == []
    assert "cpu" in found and "cuda" in found

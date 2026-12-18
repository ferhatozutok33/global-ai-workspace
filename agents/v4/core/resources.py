"""Laptop resource management, idle detection, hysteresis, mid-run guard, and single-concurrency lock."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

V4_ROOT = Path(__file__).resolve().parent.parent
LOCK_FILE = V4_ROOT / "state" / "v4_inference.lock"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


class ResourceBusyError(RuntimeError):
    """Raised when single-concurrency lock or laptop resource limits block execution."""


class _SystemPowerStatus(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_byte),
        ("BatteryFlag", ctypes.c_byte),
        ("BatteryLifePercent", ctypes.c_byte),
        ("SystemStatusFlag", ctypes.c_byte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _LastInputInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def get_idle_seconds() -> float:
    """Return Windows user input idle duration in seconds."""
    if os.name != "nt":
        return 9999.0
    lii = _LastInputInfo()
    lii.cbSize = ctypes.sizeof(_LastInputInfo)
    if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
        tick = ctypes.windll.kernel32.GetTickCount()
        elapsed_ms = (tick - lii.dwTime) & 0xFFFFFFFF
        return round(elapsed_ms / 1000.0, 1)
    return 0.0


def get_power_status() -> dict[str, Any]:
    if os.name != "nt":
        return {"ac_online": True, "battery_pct": 100}
    status = _SystemPowerStatus()
    if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        ac = True if status.ACLineStatus == 1 else (False if status.ACLineStatus == 0 else None)
        pct = None if status.BatteryLifePercent == 255 else int(status.BatteryLifePercent)
        return {"ac_online": ac, "battery_pct": pct}
    return {"ac_online": None, "battery_pct": None}


def get_ram_status() -> dict[str, Any]:
    if os.name != "nt":
        return {"total_mb": 16384, "avail_mb": 8192}
    mem = _MemoryStatusEx()
    mem.dwLength = ctypes.sizeof(_MemoryStatusEx)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
        return {
            "total_mb": int(mem.ullTotalPhys // (1024 * 1024)),
            "avail_mb": int(mem.ullAvailPhys // (1024 * 1024)),
        }
    return {"total_mb": 0, "avail_mb": 0}


def get_running_blocked_apps(blocked_names: list[str]) -> list[str]:
    """Detect running games or heavy engineering apps via tasklist."""
    if os.name != "nt" or not blocked_names:
        return []
    try:
        out = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
        )
        low_out = out.lower()
        return [b for b in blocked_names if b.lower() in low_out]
    except Exception:
        return []


def get_gpu_status() -> dict[str, Any]:
    """Query nvidia-smi and separate Ollama's own VRAM from external GPU usage."""
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=memory.free,memory.total,temperature.gpu,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
        ).strip()
        parts = [int(float(x.strip())) for x in out.splitlines()[0].split(",")]
        apps_out = subprocess.check_output(
            ["nvidia-smi", "--query-compute-apps=process_name,used_memory", "--format=csv,noheader,nounits"],
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
        ).strip()
        ollama_vram = 0
        external_vram = 0
        apps: list[str] = []
        for line in apps_out.splitlines():
            if not line.strip():
                continue
            cols = [c.strip() for c in line.split(",")]
            name = cols[0]
            mem = int(float(cols[1])) if len(cols) > 1 and cols[1].replace(".", "", 1).isdigit() else 0
            apps.append(name)
            if "ollama" in name.lower():
                ollama_vram += mem
            else:
                external_vram += mem
        return {
            "available": True,
            "free_vram_mb": parts[0],
            "total_vram_mb": parts[1],
            "temp_c": parts[2],
            "util_pct": parts[3],
            "ollama_vram_mb": ollama_vram,
            "external_vram_mb": external_vram,
            "compute_apps": apps,
        }
    except Exception as exc:
        return {"available": False, "error": str(exc), "compute_apps": [], "ollama_vram_mb": 0, "external_vram_mb": 0}


def check_resources(
    cfg: dict[str, Any],
    autonomous: bool = False,
    mid_run: bool = False,
    ignore_idle: bool = False,
) -> dict[str, Any]:
    """Evaluate laptop resources with start/mid-run hysteresis so thresholds don't thrash."""
    res_cfg = cfg.get("resources", {})
    sched_cfg = cfg.get("scheduler", {})
    power = get_power_status()
    ram = get_ram_status()
    gpu = get_gpu_status()
    idle_sec = get_idle_seconds()
    blocked_apps = get_running_blocked_apps(res_cfg.get("blocked_processes", []))
    reasons: list[str] = []

    if autonomous:
        if res_cfg.get("require_ac_power_for_autonomous", True) and power["ac_online"] is False:
            reasons.append("on_battery_power")
        idle_req = float(sched_cfg.get("idle_threshold_sec", 600))
        if not ignore_idle:
            if mid_run and idle_sec < 10.0:
                reasons.append(f"user_active_mid_run:{idle_sec}s")
            elif not mid_run and idle_sec < idle_req:
                reasons.append(f"user_not_idle:{idle_sec}s<{idle_req}s")

    if autonomous:
        min_ram = int(res_cfg.get("mid_run_pause_ram_mb", 1536) if mid_run else res_cfg.get("autonomous_min_free_ram_mb", 2048))
    else:
        min_ram = int(res_cfg.get("min_free_ram_mb", 1024))
    avail_ram = ram.get("avail_mb")
    total_ram = ram.get("total_mb", 0)
    if avail_ram is None or total_ram <= 0:
        reasons.append("ram_status_unavailable")
    elif avail_ram < min_ram:
        reasons.append(f"low_ram:{avail_ram}MB<{min_ram}MB")

    if blocked_apps:
        reasons.append(f"blocked_app:{','.join(blocked_apps)}")

    if gpu.get("available"):
        max_temp = int(res_cfg.get("max_gpu_temp_c", 80))
        if gpu["temp_c"] >= max_temp:
            reasons.append(f"high_gpu_temp:{gpu['temp_c']}C>={max_temp}C")
        max_ext_vram = int(res_cfg.get("max_external_gpu_vram_mb", 1200))
        if autonomous and gpu.get("external_vram_mb", 0) > max_ext_vram:
            reasons.append(f"external_gpu_busy:{gpu['external_vram_mb']}MB>{max_ext_vram}MB")

    return {
        "ok": len(reasons) == 0,
        "reasons": reasons,
        "idle_sec": idle_sec,
        "power": power,
        "ram": ram,
        "gpu": gpu,
    }


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return bool(ok and code.value == 259)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def get_lock_owner() -> dict[str, Any] | None:
    """Return active lock info if v4_inference.lock is held by a live process."""
    if not LOCK_FILE.exists():
        return None
    try:
        info = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
        pid = int(info.get("pid", 0))
        if _pid_alive(pid):
            return info
        LOCK_FILE.unlink(missing_ok=True)
    except Exception:
        try:
            if time.time() - LOCK_FILE.stat().st_mtime > 2.0:
                LOCK_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        return None
    return None


@contextmanager
def single_concurrency_lock(timeout_sec: float = 0.0, mode: str = "manual", owner_id: str = "") -> Iterator[None]:
    """Enforce max_concurrent=1 across processes via exclusive lock file."""
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, timeout_sec)
    token = f"{os.getpid()}:{time.time_ns()}"
    while True:
        try:
            fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, json.dumps({"pid": os.getpid(), "mode": mode, "owner_id": owner_id, "token": token, "ts": time.time()}).encode("utf-8"))
            finally:
                os.close(fd)
            break
        except FileExistsError:
            if get_lock_owner() is None:
                continue
            if time.monotonic() >= deadline:
                raise ResourceBusyError("Local worker concurrency limit (max_concurrent=1) active")
            time.sleep(0.1)
    try:
        yield
    finally:
        try:
            if LOCK_FILE.exists() and json.loads(LOCK_FILE.read_text(encoding="utf-8")).get("token") == token:
                LOCK_FILE.unlink(missing_ok=True)
        except Exception:
            pass


def unload_ollama_model(endpoint: str, model: str) -> bool:
    req = urllib.request.Request(
        f"{endpoint.rstrip('/')}/api/generate",
        data=json.dumps({"model": model, "keep_alive": 0}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status == 200
    except Exception:
        return False


def unload_if_unowned(endpoint: str, model: str, owner_id: str = "") -> tuple[bool, str | None]:
    """Atomically verify no other worker owns v4_inference.lock before unloading Ollama (eliminates TOCTOU race)."""
    current = get_lock_owner()
    if current and current.get("owner_id") not in ("", owner_id):
        return False, f"active_lock_owned_by:{current.get('owner_id')}"
    try:
        with single_concurrency_lock(timeout_sec=0.0, mode="unload", owner_id=owner_id):
            ok = unload_ollama_model(endpoint, model)
            return ok, None
    except ResourceBusyError:
        owner_now = get_lock_owner() or {}
        return False, f"active_lock_owned_by:{owner_now.get('owner_id', 'unknown')}"

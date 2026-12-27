"""Laptop resource management, idle detection, hysteresis, mid-run guard, and single-concurrency lock."""
from __future__ import annotations

import ctypes
import http.client
import json
import os
import re
import shlex
import sqlite3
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


def _resident_model_mb(provider: dict[str, Any]) -> int:
    """WDDM may omit per-process usage. Credit only the intended local model."""
    if not provider.get("model"):
        return 0
    conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=0.5)
    try:
        conn.request("GET", "/api/ps")
        response = conn.getresponse()
        if response.status != 200:
            return 0
        models = json.loads(response.read(262144))["models"]
        for item in models:
            if item.get("model", item.get("name")) == provider["model"]:
                return max(0, int(item["size_vram"]) // (1024 * 1024))
    except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return 0
    finally:
        conn.close()
    return 0


def check_resources(
    cfg: dict[str, Any],
    autonomous: bool = False,
    mid_run: bool = False,
    ignore_idle: bool = False,
    for_inference: bool = True,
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
        provider = cfg.get("provider", {})
        minimum = int(res_cfg.get("min_free_vram_mb", 0))
        free = gpu.get("free_vram_mb")
        if (for_inference and not mid_run and isinstance(free, int) and free < minimum
                and provider.get("type") == "ollama"
                and provider.get("endpoint", "").rstrip("/") in {"http://localhost:11434", "http://127.0.0.1:11434"}):
            resident = _resident_model_mb(provider)
            if free + resident < minimum:
                reasons.append(f"low_vram:{free}MB+{resident}MB<{minimum}MB")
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


def _list_opencode_processes_windows() -> list[dict[str, Any]]:
    """Return running opencode* processes with PID, PPID, parent info, CommandLine, and WorkingSetMB."""
    if os.name != "nt":
        return []
    ps = (
        "$procs = Get-CimInstance Win32_Process -Filter \"Name LIKE 'opencode%'\"; "
        "$procs | ForEach-Object { "
        "$p = Get-CimInstance Win32_Process -Filter \"ProcessId=$($_.ParentProcessId)\" -ErrorAction SilentlyContinue; "
        "[PSCustomObject]@{Name=$_.Name;ProcessId=$_.ProcessId;ParentProcessId=$_.ParentProcessId;"
        "CreationDate=if($_.CreationDate){$_.CreationDate.ToString('o')}else{''};"
        "ParentName=if($p){$p.Name}else{''};ParentCmd=if($p){$p.CommandLine}else{''};"
        "CommandLine=$_.CommandLine;WorkingSetSize=$_.WorkingSetSize} } | ConvertTo-Json -Compress"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True,
        text=True,
        timeout=8,
        creationflags=_NO_WINDOW,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return []
    raw = json.loads(res.stdout)
    items = raw if isinstance(raw, list) else [raw]
    out: list[dict[str, Any]] = []
    for it in items:
        if isinstance(it, dict) and it.get("ProcessId"):
            out.append({
                "name": str(it.get("Name") or ""),
                "pid": int(it["ProcessId"]),
                "ppid": int(it.get("ParentProcessId") or 0),
                "creation_date": str(it.get("CreationDate") or ""),
                "parent_name": str(it.get("ParentName") or ""),
                "parent_cmdline": str(it.get("ParentCmd") or ""),
                "cmdline": str(it.get("CommandLine") or ""),
                "ram_mb": round(float(it.get("WorkingSetSize") or 0) / (1024 * 1024), 1),
            })
    return out


def has_active_opencode_t3_run(t3_db_path: Path | None = None) -> bool:
    """Fail-closed check: True if statev2.sqlite is missing/unreadable or shows an active OpenCode run."""
    db = t3_db_path or (Path.home() / ".t3" / "userdata" / "statev2.sqlite")
    if not db.exists():
        return True
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=2.0)
        try:
            runs_row = conn.execute(
                "SELECT COUNT(*) FROM orchestration_v2_projection_runs "
                "WHERE (provider_instance_id = 'opencode' OR provider = 'opencode') "
                "AND status IN ('running', 'pending', 'queued')"
            ).fetchone()
            return bool(runs_row and runs_row[0] > 0)
        finally:
            conn.close()
    except Exception:
        return True


def is_t3_managed_opencode_server(proc: dict[str, Any]) -> bool:
    """Strictly match headless `opencode.exe serve --hostname=127.0.0.1 --port=<N>` owned by T3 Code."""
    name = str(proc.get("name") or "").lower()
    if name not in ("opencode.exe", "opencode"):
        return False
    parent_name = str(proc.get("parent_name") or "").lower()
    parent_cmd = str(proc.get("parent_cmdline") or "").lower()
    t3_parent = ("t3 code" in parent_name) or ("t3code" in parent_cmd) or ("server.asar" in parent_cmd)
    if not t3_parent:
        return False
    try:
        tokens = shlex.split(str(proc.get("cmdline") or ""), posix=False)
    except ValueError:
        return False
    if len(tokens) < 4:
        return False
    exe_name = Path(tokens[0].strip('"')).name.lower()
    if exe_name not in ("opencode.exe", "opencode") or tokens[1].lower() != "serve":
        return False
    flags = [t.strip('"').lower() for t in tokens[2:]]
    has_host = "--hostname=127.0.0.1" in flags
    has_port = any(re.fullmatch(r"--port=\d{2,5}", f) for f in flags)
    return has_host and has_port


def cleanup_idle_opencode_processes(
    t3_db_path: Path | None = None,
    dry_run: bool = False,
    process_lister: Any = None,
    active_checker: Any = None,
    killer: Any = None,
) -> dict[str, Any]:
    """Safely terminate idle T3-managed OpenCode server trees without touching user TUI or active runs."""
    lister = process_lister or _list_opencode_processes_windows
    checker = active_checker or (lambda: has_active_opencode_t3_run(t3_db_path))
    procs = lister()
    active_run = bool(checker())
    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    terminated: list[int] = []
    failed_pids: list[int] = []

    for p in procs:
        if not is_t3_managed_opencode_server(p):
            skipped.append({"pid": p.get("pid"), "name": p.get("name"), "reason": "not_t3_managed_serve"})
            continue
        if active_run:
            skipped.append({"pid": p.get("pid"), "name": p.get("name"), "reason": "active_opencode_run_detected"})
            continue
        candidates.append(p)
        if not dry_run:
            # Re-verify active run and PID identity (PID reuse guard) immediately before kill
            if checker():
                active_run = True
                skipped.append({"pid": p.get("pid"), "name": p.get("name"), "reason": "active_opencode_run_started_before_kill"})
                continue
            pid = int(p["pid"])
            live_matches = [lp for lp in lister() if int(lp.get("pid") or 0) == pid]
            if not live_matches:
                skipped.append({"pid": pid, "name": p.get("name"), "reason": "pid_already_exited"})
                continue
            if process_lister is None and (not p.get("creation_date") or not live_matches[0].get("creation_date")):
                skipped.append({"pid": pid, "name": p.get("name"), "reason": "missing_creation_date"})
                continue
            if p.get("creation_date") and live_matches[0].get("creation_date") != p.get("creation_date"):
                skipped.append({"pid": pid, "name": p.get("name"), "reason": "pid_reused_creation_date_mismatch"})
                continue
            if not is_t3_managed_opencode_server(live_matches[0]):
                skipped.append({"pid": pid, "name": p.get("name"), "reason": "pid_reused_identity_mismatch"})
                continue
            if killer is not None:
                ok_kill = bool(killer(pid))
            elif os.name == "nt":
                # Graceful tree close first, verify exit, force only if still alive after brief wait
                try:
                    subprocess.run(
                        ["taskkill", "/T", "/PID", str(pid)],
                        capture_output=True,
                        text=True,
                        timeout=5,
                        creationflags=_NO_WINDOW,
                    )
                except subprocess.TimeoutExpired:
                    pass
                if not _pid_alive(pid):
                    ok_kill = True
                else:
                    time.sleep(0.5)
                    if not _pid_alive(pid):
                        ok_kill = True
                    else:
                        try:
                            res_f = subprocess.run(
                                ["taskkill", "/F", "/T", "/PID", str(pid)],
                                capture_output=True,
                                text=True,
                                timeout=8,
                                creationflags=_NO_WINDOW,
                            )
                            ok_kill = res_f.returncode == 0 or not _pid_alive(pid)
                        except subprocess.TimeoutExpired:
                            ok_kill = not _pid_alive(pid)
            else:
                ok_kill = False
            if ok_kill:
                terminated.append(pid)
            else:
                failed_pids.append(pid)

    return {
        "ok": len(failed_pids) == 0,
        "dry_run": dry_run,
        "active_run_detected": active_run,
        "checked_count": len(procs),
        "candidates": candidates,
        "terminated_pids": terminated,
        "failed_pids": failed_pids,
        "skipped": skipped,
        "estimated_freed_mb": round(sum(float(c.get("ram_mb") or 0.0) for c in candidates if dry_run or int(c["pid"]) in terminated), 1),
    }

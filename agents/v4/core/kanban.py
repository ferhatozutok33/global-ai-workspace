"""Persistent Global & Project Kanban with task fingerprinting and deduplication."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

VALID_STATES = {
    "Pending",
    "Assigned",
    "Running",
    "Needs Review",
    "Verified",
    "Rejected",
    "Completed",
    "Blocked",
}

MAX_COMPLETED_DISPATCHES = 500
VALID_DISPATCH_OUTCOMES = {"succeeded", "failed", "deferred", "cancelled"}
_RECOVERED_OUTCOMES = {"orphaned_recovered", "timed_out_recovered"}


def _prune_completed_dispatches(completed: dict[str, Any]) -> None:
    if len(completed) <= MAX_COMPLETED_DISPATCHES:
        return
    ordered = sorted(completed.items(), key=lambda kv: float(kv[1].get("ts", 0.0)))
    for did, _ in ordered[: len(completed) - MAX_COMPLETED_DISPATCHES]:
        completed.pop(did, None)


def compute_fingerprint(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(str(p).encode("utf-8"))
        h.update(b"|")
    return h.hexdigest()[:16]


_LOCK_REGISTRY_GUARD = threading.Lock()
_LOCK_REGISTRY: dict[str, threading.Lock] = {}


def _get_lock_for_path(lock_path: Path) -> threading.Lock:
    key = os.path.normcase(str(lock_path.resolve()))
    with _LOCK_REGISTRY_GUARD:
        lk = _LOCK_REGISTRY.get(key)
        if lk is None:
            lk = threading.Lock()
            _LOCK_REGISTRY[key] = lk
        return lk


@contextmanager
def file_lock(
    lock_path: Path,
    timeout_sec: float = 5.0,
    stale_sec: float = 10.0,
    thread_lock: threading.Lock | None = None,
) -> Iterator[None]:
    """Serialize in-process and cross-process updates using an NTFS-safe exclusive lock file."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    ctx = thread_lock if thread_lock is not None else _get_lock_for_path(lock_path)
    with ctx:
        deadline = time.monotonic() + max(0.1, timeout_sec)
        token = f"{os.getpid()}|{threading.get_ident()}|{time.time_ns()}"
        while True:
            try:
                fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, token.encode("utf-8"))
                finally:
                    os.close(fd)
                break
            except (FileExistsError, PermissionError):
                try:
                    if time.time() - lock_path.stat().st_mtime > stale_sec:
                        lock_path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for lock: {lock_path}")
                time.sleep(0.02)
        try:
            yield
        finally:
            try:
                if lock_path.exists() and lock_path.read_text(encoding="utf-8") == token:
                    lock_path.unlink(missing_ok=True)
            except OSError:
                pass


class KanbanStore:
    """JSON-backed persistent task queue & finding deduplication store."""

    _thread_lock = threading.Lock()

    def __init__(self, state_path: Path):
        self.state_path = state_path
        self.lock_path = state_path.with_suffix(".lock")
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.state_path.exists():
            self._save({"tasks": [], "seen_task_fingerprints": {}, "seen_finding_fingerprints": {}})

    @contextmanager
    def _file_lock(self, timeout_sec: float = 5.0) -> Iterator[None]:
        """Serialize in-process and cross-process Kanban read-modify-write updates."""
        with file_lock(self.lock_path, timeout_sec=timeout_sec, thread_lock=self._thread_lock):
            yield

    def _load(self) -> dict[str, Any]:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def _save(self, data: dict[str, Any]) -> None:
        tmp = self.state_path.with_name(f"{self.state_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.state_path)
        finally:
            tmp.unlink(missing_ok=True)

    def enqueue(
        self,
        project_id: str,
        profile: str,
        title: str,
        prompt: str,
        fingerprint: str,
        priority: int = 5,
    ) -> dict[str, Any]:
        with self._file_lock():
            data = self._load()
            if fingerprint in data["seen_task_fingerprints"]:
                existing_id = data["seen_task_fingerprints"][fingerprint]
                return {"enqueued": False, "duplicate": True, "task_id": existing_id}
            task = {
                "id": str(uuid.uuid4())[:8],
                "project_id": project_id,
                "profile": profile,
                "title": title,
                "prompt": prompt,
                "fingerprint": fingerprint,
                "priority": priority,
                "state": "Pending",
                "created_at": time.time(),
                "updated_at": time.time(),
                "report_path": None,
                "review_note": None,
            }
            data["tasks"].append(task)
            data["seen_task_fingerprints"][fingerprint] = task["id"]
            self._save(data)
            return {"enqueued": True, "duplicate": False, "task": task}

    def transition(self, task_id: str, new_state: str, **fields: Any) -> dict[str, Any]:
        if new_state not in VALID_STATES:
            raise ValueError(f"Invalid Kanban state: {new_state}")
        with self._file_lock():
            data = self._load()
            for t in data["tasks"]:
                if t["id"] == task_id:
                    t["state"] = new_state
                    t["updated_at"] = time.time()
                    t.update(fields)
                    self._save(data)
                    return t
        raise KeyError(f"Task not found: {task_id}")

    def claim_task(
        self,
        task_id: str,
        owner_pid: int | None = None,
        owner_tag: str = "",
    ) -> dict[str, Any] | None:
        """Atomically transition a Pending task to Running; return None if already claimed or not Pending."""
        with self._file_lock():
            data = self._load()
            for t in data["tasks"]:
                if t["id"] == task_id:
                    if t.get("state") != "Pending":
                        return None
                    now = time.time()
                    completed = data.get("completed_dispatches", {})
                    active_ids = {item.get("dispatch_id") for item in data["tasks"] if item.get("dispatch_id")}
                    dispatch_id = f"dsp_{uuid.uuid4().hex[:16]}"
                    while dispatch_id in completed or dispatch_id in active_ids:
                        dispatch_id = f"dsp_{uuid.uuid4().hex[:16]}"
                    t["state"] = "Running"
                    t["updated_at"] = now
                    t["claimed_by_pid"] = int(owner_pid if owner_pid is not None else os.getpid())
                    t["claimed_owner"] = owner_tag
                    t["claimed_at"] = now
                    t["dispatch_id"] = dispatch_id
                    t["dispatch_attempt"] = int(t.get("dispatch_attempt", 0)) + 1
                    self._save(data)
                    return dict(t)
        return None

    def release_claim(
        self,
        task_id: str,
        target_state: str,
        *,
        dispatch_id: str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """Transition a claimed/Running task to target_state and clear ownership metadata."""
        if target_state not in VALID_STATES:
            raise ValueError(f"Invalid Kanban state: {target_state}")
        with self._file_lock():
            data = self._load()
            for t in data["tasks"]:
                if t["id"] == task_id:
                    if dispatch_id is not None and (
                        t.get("state") != "Running" or t.get("dispatch_id") != dispatch_id
                    ):
                        raise ValueError(
                            f"Stale or mismatched dispatch_id for task {task_id}: "
                            f"got={dispatch_id!r}, active={t.get('dispatch_id')!r}, state={t.get('state')!r}"
                        )
                    t["state"] = target_state
                    t["updated_at"] = time.time()
                    t.pop("claimed_by_pid", None)
                    t.pop("claimed_owner", None)
                    t.pop("claimed_at", None)
                    t.pop("dispatch_id", None)
                    t.update(fields)
                    self._save(data)
                    return dict(t)
        raise KeyError(f"Task not found: {task_id}")

    def complete_dispatch(
        self,
        task_id: str,
        dispatch_id: str,
        target_state: str,
        *,
        outcome: str = "succeeded",
        **fields: Any,
    ) -> dict[str, Any]:
        """Idempotently settle a dispatched attempt; duplicate/stale completions never mutate state."""
        if target_state not in VALID_STATES:
            raise ValueError(f"Invalid Kanban state: {target_state}")
        if outcome not in VALID_DISPATCH_OUTCOMES:
            raise ValueError(f"Invalid dispatch outcome: {outcome}")
        did = str(dispatch_id or "").strip()
        if not did:
            raise ValueError("dispatch_id must be a non-empty string")
        with self._file_lock():
            data = self._load()
            completed = data.setdefault("completed_dispatches", {})
            target = next((t for t in data["tasks"] if t["id"] == task_id), None)
            if target is None:
                raise KeyError(f"Task not found: {task_id}")
            prev = completed.get(did)
            if isinstance(prev, dict):
                if prev.get("task_id") != task_id:
                    return {
                        "accepted": False,
                        "duplicate": False,
                        "stale": True,
                        "status": "dispatch_task_mismatch",
                        "dispatch_id": did,
                        "active_dispatch_id": target.get("dispatch_id"),
                        "task": dict(target),
                    }
                if prev.get("outcome") in _RECOVERED_OUTCOMES:
                    return {
                        "accepted": False,
                        "duplicate": False,
                        "stale": True,
                        "status": "stale_dispatch_recovered",
                        "dispatch_id": did,
                        "active_dispatch_id": target.get("dispatch_id"),
                        "task": dict(target),
                    }
                return {
                    "accepted": False,
                    "duplicate": True,
                    "stale": False,
                    "status": "duplicate_ignored",
                    "dispatch_id": did,
                    "active_dispatch_id": target.get("dispatch_id"),
                    "task": dict(target),
                }
            if target.get("state") != "Running" or target.get("dispatch_id") != did:
                return {
                    "accepted": False,
                    "duplicate": False,
                    "stale": True,
                    "status": "stale_dispatch_rejected",
                    "dispatch_id": did,
                    "active_dispatch_id": target.get("dispatch_id"),
                    "task": dict(target),
                }
            now = time.time()
            target["state"] = target_state
            target["updated_at"] = now
            target["last_dispatch_id"] = did
            target["last_outcome"] = outcome
            target.pop("claimed_by_pid", None)
            target.pop("claimed_owner", None)
            target.pop("claimed_at", None)
            target.pop("dispatch_id", None)
            target.update(fields)
            completed[did] = {
                "task_id": task_id,
                "outcome": outcome,
                "target_state": target_state,
                "ts": now,
            }
            _prune_completed_dispatches(completed)
            self._save(data)
            return {
                "accepted": True,
                "duplicate": False,
                "stale": False,
                "status": "accepted",
                "dispatch_id": did,
                "active_dispatch_id": None,
                "task": dict(target),
            }

    def recover_orphaned_running(
        self,
        is_pid_alive: Callable[[int], bool],
        lock_owner: dict[str, Any] | None = None,
        max_unowned_age_sec: float = 30.0,
        max_run_age_sec: float | None = None,
    ) -> list[str]:
        """Revert orphaned or timed-out Running tasks to Pending and invalidate stale dispatch IDs."""
        recovered: list[str] = []
        now = time.time()
        lock_pid = int(lock_owner.get("pid", 0)) if isinstance(lock_owner, dict) else 0
        with self._file_lock():
            data = self._load()
            completed = data.setdefault("completed_dispatches", {})
            changed = False
            for t in data["tasks"]:
                if t.get("state") != "Running":
                    continue
                cpid = t.get("claimed_by_pid")
                started_at = float(t.get("claimed_at") or t.get("updated_at") or 0)
                timed_out = max_run_age_sec is not None and (now - started_at) > max_run_age_sec
                if not timed_out:
                    if isinstance(cpid, int) and cpid > 0:
                        if is_pid_alive(cpid):
                            continue
                    else:
                        # Legacy Running entry without claimed_by_pid: preserve if inference lock is actively held.
                        if lock_pid > 0 and is_pid_alive(lock_pid):
                            continue
                        if now - float(t.get("updated_at", 0)) < max_unowned_age_sec:
                            continue
                old_did = t.get("dispatch_id")
                reason = "timed_out_recovered" if timed_out else "orphaned_recovered"
                if old_did:
                    completed[str(old_did)] = {
                        "task_id": t["id"],
                        "outcome": reason,
                        "target_state": "Pending",
                        "ts": now,
                    }
                t["state"] = "Pending"
                t["updated_at"] = now
                t.pop("claimed_by_pid", None)
                t.pop("claimed_owner", None)
                t.pop("claimed_at", None)
                t.pop("dispatch_id", None)
                t["review_note"] = (
                    "recovered_timed_out_running_exceeded_max_duration"
                    if timed_out
                    else "recovered_orphaned_running_no_active_owner"
                )
                recovered.append(t["id"])
                changed = True
            if changed:
                _prune_completed_dispatches(completed)
                self._save(data)
        return recovered

    def record_finding_fingerprint(self, fp: str, task_id: str) -> bool:
        """Return True if finding fingerprint is new; False if duplicate."""
        with self._file_lock():
            data = self._load()
            if fp in data["seen_finding_fingerprints"]:
                return False
            data["seen_finding_fingerprints"][fp] = task_id
            self._save(data)
            return True

    def list_tasks(self, state: str | None = None, project_id: str | None = None) -> list[dict[str, Any]]:
        data = self._load()
        out = data["tasks"]
        if state:
            out = [t for t in out if t["state"] == state]
        if project_id:
            out = [t for t in out if t["project_id"] == project_id]
        return sorted(out, key=lambda x: (x.get("priority", 5), x.get("created_at", 0)))

    def dashboard_summary(self) -> dict[str, Any]:
        data = self._load()
        counts = {s: 0 for s in sorted(VALID_STATES)}
        for t in data["tasks"]:
            counts[t["state"]] = counts.get(t["state"], 0) + 1
        return {
            "total_tasks": len(data["tasks"]),
            "by_state": counts,
            "unique_task_fingerprints": len(data["seen_task_fingerprints"]),
            "unique_finding_fingerprints": len(data["seen_finding_fingerprints"]),
            "completed_dispatches_count": len(data.get("completed_dispatches", {})),
            "active_running_dispatches": sum(
                1 for t in data["tasks"] if t.get("state") == "Running" and t.get("dispatch_id")
            ),
        }

"""Persistent Global & Project Kanban with task fingerprinting and deduplication."""
from __future__ import annotations

import hashlib
import json
import os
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


def compute_fingerprint(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(str(p).encode("utf-8"))
        h.update(b"|")
    return h.hexdigest()[:16]


class KanbanStore:
    """JSON-backed persistent task queue & finding deduplication store."""

    def __init__(self, state_path: Path):
        self.state_path = state_path
        self.lock_path = state_path.with_suffix(".lock")
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.state_path.exists():
            self._save({"tasks": [], "seen_task_fingerprints": {}, "seen_finding_fingerprints": {}})

    @contextmanager
    def _file_lock(self, timeout_sec: float = 5.0) -> Iterator[None]:
        """Serialize cross-process Kanban read-modify-write updates."""
        deadline = time.monotonic() + max(0.1, timeout_sec)
        token = f"{os.getpid()}|{time.time_ns()}"
        while True:
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, token.encode("utf-8"))
                finally:
                    os.close(fd)
                break
            except FileExistsError:
                try:
                    if time.time() - self.lock_path.stat().st_mtime > 10.0:
                        self.lock_path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for Kanban lock: {self.lock_path}")
                time.sleep(0.02)
        try:
            yield
        finally:
            try:
                if self.lock_path.exists() and self.lock_path.read_text(encoding="utf-8") == token:
                    self.lock_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _load(self) -> dict[str, Any]:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def _save(self, data: dict[str, Any]) -> None:
        tmp = self.state_path.with_name(f"{self.state_path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.state_path)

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
                    t["state"] = "Running"
                    t["updated_at"] = now
                    t["claimed_by_pid"] = int(owner_pid if owner_pid is not None else os.getpid())
                    t["claimed_owner"] = owner_tag
                    t["claimed_at"] = now
                    self._save(data)
                    return dict(t)
        return None

    def release_claim(self, task_id: str, target_state: str, **fields: Any) -> dict[str, Any]:
        """Transition a claimed/Running task to target_state and clear ownership metadata."""
        if target_state not in VALID_STATES:
            raise ValueError(f"Invalid Kanban state: {target_state}")
        with self._file_lock():
            data = self._load()
            for t in data["tasks"]:
                if t["id"] == task_id:
                    t["state"] = target_state
                    t["updated_at"] = time.time()
                    t.pop("claimed_by_pid", None)
                    t.pop("claimed_owner", None)
                    t.pop("claimed_at", None)
                    t.update(fields)
                    self._save(data)
                    return dict(t)
        raise KeyError(f"Task not found: {task_id}")

    def recover_orphaned_running(
        self,
        is_pid_alive: Callable[[int], bool],
        lock_owner: dict[str, Any] | None = None,
        max_unowned_age_sec: float = 30.0,
    ) -> list[str]:
        """Revert orphaned Running tasks to Pending while preserving tasks owned by live processes."""
        recovered: list[str] = []
        now = time.time()
        lock_pid = int(lock_owner.get("pid", 0)) if isinstance(lock_owner, dict) else 0
        with self._file_lock():
            data = self._load()
            changed = False
            for t in data["tasks"]:
                if t.get("state") != "Running":
                    continue
                cpid = t.get("claimed_by_pid")
                if isinstance(cpid, int) and cpid > 0:
                    if is_pid_alive(cpid):
                        continue
                else:
                    # Legacy Running entry without claimed_by_pid: preserve if inference lock is actively held.
                    if lock_pid > 0 and is_pid_alive(lock_pid):
                        continue
                    if now - float(t.get("updated_at", 0)) < max_unowned_age_sec:
                        continue
                t["state"] = "Pending"
                t["updated_at"] = now
                t.pop("claimed_by_pid", None)
                t.pop("claimed_owner", None)
                t.pop("claimed_at", None)
                t["review_note"] = "recovered_orphaned_running_no_active_owner"
                recovered.append(t["id"])
                changed = True
            if changed:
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
        }

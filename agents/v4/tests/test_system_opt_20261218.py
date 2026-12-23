"""Targeted unit tests for 2026-12-18 system-wide optimization fixes."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from core.kanban import KanbanStore
from core.resources import (
    cleanup_idle_opencode_processes,
    has_active_opencode_t3_run,
    is_t3_managed_opencode_server,
)
from core.reviewer import ReviewCache
from core.scheduler import check_ollama_available, run_autonomous_cycle


def _base_cfg() -> dict:
    return json.loads((Path(__file__).resolve().parent.parent / "config" / "v4_config.json").read_text(encoding="utf-8"))


def test_scheduler_ollama_preflight_pauses_without_claiming_or_blocking(monkeypatch, tmp_path: Path):
    from core import scheduler as sched_mod

    v4_root = tmp_path / "v4"
    (v4_root / "state").mkdir(parents=True)
    (v4_root / "profiles").mkdir(parents=True)
    (v4_root / "reports").mkdir(parents=True)
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    (proj_dir / "main.py").write_text("print('hi')\n", encoding="utf-8")

    kb = KanbanStore(v4_root / "state" / "kanban.json")
    enq = kb.enqueue("proj", "bug_hunter", "Bug hunt", "Prompt", "fp-1")
    tid = enq["task"]["id"]

    cfg = _base_cfg()
    projects_cfg = {"projects": [{"id": "proj", "root_path": str(proj_dir), "enabled": True, "priority": 1}]}

    monkeypatch.setattr(sched_mod, "check_resources", lambda *a, **kw: {"ok": True, "reasons": []})
    monkeypatch.setattr(sched_mod, "check_ollama_available", lambda endpoint, timeout_sec=2.0: (False, "ollama_unavailable:ConnectionRefusedError"))
    monkeypatch.setattr(sched_mod, "run_worker_task", lambda **kw: (_ for _ in ()).throw(AssertionError("worker must not run when Ollama unreachable")))

    out = run_autonomous_cycle(v4_root, cfg, projects_cfg, ignore_idle=True)
    assert out["status"] == "PAUSED"
    assert out["reasons"] == ["ollama_unavailable:ConnectionRefusedError"]
    assert out["executed"] == []
    # Task remains Pending (NOT Blocked or Failed)
    pending_ids = {t["id"] for t in kb.list_tasks(state="Pending")}
    assert tid in pending_ids
    assert kb.list_tasks(state="Blocked") == []


def test_check_ollama_available_fails_closed_on_unreachable_port():
    ok, reason = check_ollama_available("http://127.0.0.1:59999", timeout_sec=0.3)
    assert ok is False
    assert reason.startswith("ollama_unavailable:")
    ok_bad, reason_bad = check_ollama_available("localhost:11434", timeout_sec=0.3)
    assert ok_bad is False and reason_bad.startswith("ollama_unavailable:")


def test_review_cache_dedup_and_invalidation(tmp_path: Path):
    rc = ReviewCache(tmp_path / "review_cache.json")
    miss = rc.check_valid(base_revision="e58131f", diff_hash="aaa111", scope=["core/scheduler.py"], policy_version="4.5.0")
    assert miss["hit"] is False

    rc.record(
        base_revision="e58131f",
        diff_hash="aaa111",
        scope=["core/scheduler.py"],
        policy_version="4.5.0",
        verdict="PASS",
        findings_count=0,
    )

    hit = rc.check_valid(base_revision="e58131f", diff_hash="aaa111", scope=["core/scheduler.py"], policy_version="4.5.0")
    assert hit["hit"] is True and hit["entry"]["verdict"] == "PASS"

    # Must invalidate on diff, scope, revision, or policy change
    assert rc.check_valid(base_revision="e58131f", diff_hash="bbb222", scope=["core/scheduler.py"], policy_version="4.5.0")["hit"] is False
    assert rc.check_valid(base_revision="e58131f", diff_hash="aaa111", scope=["core/reviewer.py"], policy_version="4.5.0")["hit"] is False
    assert rc.check_valid(base_revision="e58131f", diff_hash="aaa111", scope=["core/scheduler.py"], policy_version="4.6.0")["hit"] is False
    assert rc.check_valid(base_revision="9999999", diff_hash="aaa111", scope=["core/scheduler.py"], policy_version="4.5.0")["hit"] is False

    with pytest.raises(ValueError):
        rc.record(
            base_revision="e58131f",
            diff_hash="ccc333",
            scope=["core/a.py"],
            policy_version="4.5.0",
            verdict="PASS",
            findings_count=0,
            paid_fallback_used=True,
        )


def test_opencode_cleanup_respects_ownership_and_active_runs(tmp_path: Path):
    procs = [
        {"name": "opencode.exe", "pid": 1001, "ppid": 500, "parent_name": "T3 Code (Beta).exe", "parent_cmdline": "T3 Code --bootstrap-fd 3", "cmdline": "C:\\bin\\opencode.exe serve --hostname=127.0.0.1 --port=59954", "ram_mb": 295.0},
        {"name": "opencode.exe", "pid": 1002, "ppid": 501, "parent_name": "WindowsTerminal.exe", "parent_cmdline": "pwsh.exe", "cmdline": "C:\\bin\\opencode.exe serve --hostname=127.0.0.1 --port=4096", "ram_mb": 120.0},
        {"name": "opencode.exe", "pid": 1004, "ppid": 500, "parent_name": "T3 Code (Beta).exe", "parent_cmdline": "T3 Code", "cmdline": "C:\\bin\\opencode.exe run serve --hostname=127.0.0.10 --port=4096", "ram_mb": 80.0},
        {"name": "opencode-pty.exe", "pid": 1003, "ppid": 1001, "parent_name": "opencode.exe", "parent_cmdline": "", "cmdline": "opencode-pty.exe daemon", "ram_mb": 9.0},
    ]
    assert is_t3_managed_opencode_server(procs[0]) is True
    assert is_t3_managed_opencode_server(procs[1]) is False
    assert is_t3_managed_opencode_server(procs[2]) is False
    assert is_t3_managed_opencode_server(procs[3]) is False

    # Active run -> must skip even T3-managed serve
    killed_active: list[int] = []
    res_active = cleanup_idle_opencode_processes(
        dry_run=False,
        process_lister=lambda: procs,
        active_checker=lambda: True,
        killer=lambda pid: killed_active.append(pid) or True,
    )
    assert res_active["terminated_pids"] == [] and killed_active == []

    # Idle -> terminates ONLY T3-managed serve (1001)
    killed_idle: list[int] = []
    res_idle = cleanup_idle_opencode_processes(
        dry_run=False,
        process_lister=lambda: procs,
        active_checker=lambda: False,
        killer=lambda pid: killed_idle.append(pid) or True,
    )
    assert res_idle["ok"] is True and res_idle["terminated_pids"] == [1001]
    assert res_idle["estimated_freed_mb"] == 295.0

    # Kill failure -> ok=False
    res_fail = cleanup_idle_opencode_processes(
        dry_run=False,
        process_lister=lambda: [procs[0]],
        active_checker=lambda: False,
        killer=lambda _pid: False,
    )
    assert res_fail["ok"] is False and res_fail["failed_pids"] == [1001]

    # TOCTOU: active becomes True right before kill
    checks = iter([False, True])
    res_toctou = cleanup_idle_opencode_processes(
        dry_run=False,
        process_lister=lambda: [procs[0]],
        active_checker=lambda: next(checks),
        killer=lambda _pid: (_ for _ in ()).throw(AssertionError("must abort on TOCTOU")),
    )
    assert res_toctou["terminated_pids"] == [] and res_toctou["active_run_detected"] is True

    # Missing DB -> fail-closed (True)
    assert has_active_opencode_t3_run(tmp_path / "missing.sqlite") is True

    # Active run on a non-opencode thread (provider on run row) -> True
    db = tmp_path / "statev2.sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT, provider_instance_id TEXT, deleted_at TEXT, payload_json TEXT)")
    conn.execute("CREATE TABLE orchestration_v2_projection_runs (thread_id TEXT, provider TEXT, provider_instance_id TEXT, status TEXT)")
    conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t1', 'antigravity', NULL, '{}')")
    conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('t1', 'opencode', 'opencode', 'running')")
    conn.commit()
    conn.close()
    assert has_active_opencode_t3_run(db) is True

    # PID reuse guard: CreationDate mismatch skips kill
    snapshot = [{**procs[0], "creation_date": "2026-12-18T10:00:00"}]
    reused = [{**procs[0], "creation_date": "2026-12-18T10:05:00"}]
    calls = [snapshot, reused]
    res_reuse = cleanup_idle_opencode_processes(
        dry_run=False,
        process_lister=lambda: calls.pop(0),
        active_checker=lambda: False,
        killer=lambda _pid: (_ for _ in ()).throw(AssertionError("must skip PID reuse")),
    )
    assert res_reuse["terminated_pids"] == [] and res_reuse["skipped"][0]["reason"] == "pid_reused_creation_date_mismatch"


def test_reviewer_cache_execution_path_and_incomplete_rejection(tmp_path: Path):
    from core.reviewer import SupervisorReviewer

    kb = KanbanStore(tmp_path / "kanban.json")
    rev = SupervisorReviewer(tmp_path / "metrics.json", kb)
    assert rev.check_review_cache(base_revision="157b109", diff_hash="d1", scope=["cli.py"], policy_version="4.5.0")["hit"] is False

    # Incomplete/unverified review must NOT produce a cache hit
    rev.record_review_cache(
        base_revision="157b109",
        diff_hash="d1",
        scope=["cli.py"],
        policy_version="4.5.0",
        verdict="INCOMPLETE",
        findings_count=0,
        verified=False,
    )
    assert rev.check_review_cache(base_revision="157b109", diff_hash="d1", scope=["cli.py"], policy_version="4.5.0")["hit"] is False

    # Verified review -> cache hit, force=True -> miss
    rev.record_review_cache(
        base_revision="157b109",
        diff_hash="d1",
        scope=["cli.py"],
        policy_version="4.5.0",
        verdict="PASS",
        findings_count=0,
        verified=True,
    )
    assert rev.check_review_cache(base_revision="157b109", diff_hash="d1", scope=["cli.py"], policy_version="4.5.0")["hit"] is True
    assert rev.check_review_cache(base_revision="157b109", diff_hash="d1", scope=["cli.py"], policy_version="4.5.0", force=True)["hit"] is False


def test_user_selected_supervisor_runtime_and_opt_in_enforcement(tmp_path: Path):
    from core.routing import CodexQuotaPolicyError, SupervisorRouter

    cfg = _base_cfg()
    assert cfg["routing"]["default_supervisor"] == "user_selected"
    db = tmp_path / "statev2.sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT, provider_instance_id TEXT, payload_json TEXT, deleted_at TEXT, updated_at TEXT)")
    conn.execute(
        "INSERT INTO orchestration_v2_projection_threads VALUES ('t_gem', 'antigravity', ?, NULL, '2026-12-18T10:00:00Z')",
        (json.dumps({"modelSelection": {"instanceId": "antigravity", "model": "gemini-4-hydrogen"}}),),
    )
    conn.commit()
    conn.close()

    kb = KanbanStore(tmp_path / "kanban.json")
    router = SupervisorRouter(tmp_path / "sup_state.json", cfg, kanban=kb, t3_db_path=db)
    # Fail-closed before sync: codex_explicitly_permitted is False
    assert router.get_state()["codex_explicitly_permitted"] is False
    st = router.sync_from_t3_state()
    assert st["active_supervisor"] == "gemini-4-hydrogen"
    assert st["codex_explicitly_permitted"] is False
    with pytest.raises(CodexQuotaPolicyError):
        router.assert_dispatch_allowed(target_provider="codex", target_model="gpt-6.2-sol", role="worker")

    # When user explicitly selects Codex in T3, active_supervisor switches cleanly without silent fallback
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO orchestration_v2_projection_threads VALUES ('t_codex', 'codex', ?, NULL, '2026-12-18T10:05:00Z')",
        (json.dumps({"modelSelection": {"instanceId": "codex", "model": "gpt-6.2-sol"}}),),
    )
    conn.commit()
    conn.close()
    st2 = router.sync_from_t3_state()
    assert st2["active_supervisor"] == "gpt-6.2-sol"
    assert st2["codex_explicitly_permitted"] is True


def test_review_cache_recovers_from_stale_lock(tmp_path: Path):
    import os
    import time
    from core.reviewer import ReviewCache

    cache_path = tmp_path / "review_cache.json"
    lock_path = cache_path.with_suffix(".lock")
    lock_path.write_text("999999:0", encoding="utf-8")
    stale_ts = time.time() - 30.0
    os.utime(lock_path, (stale_ts, stale_ts))

    rc = ReviewCache(cache_path)
    res = rc.check_valid(
        base_revision="abc123",
        diff_hash="h1",
        scope=["core/reviewer.py"],
        policy_version="4.5.0",
    )
    assert res["hit"] is False
    assert not lock_path.exists()


def test_cleanup_opencode_fails_closed_when_creation_date_missing(monkeypatch):
    import core.resources as res_mod

    fake_proc = {
        "name": "opencode.exe",
        "pid": 54321,
        "ppid": 1000,
        "creation_date": "",
        "parent_name": "T3 Code (Beta).exe",
        "parent_cmdline": "",
        "cmdline": "opencode.exe serve --hostname=127.0.0.1 --port=59954",
        "working_set_bytes": 250 * 1024 * 1024,
    }
    monkeypatch.setattr(res_mod, "_list_opencode_processes_windows", lambda: [dict(fake_proc)])
    killed: list[int] = []
    out = res_mod.cleanup_idle_opencode_processes(
        dry_run=False,
        active_checker=lambda: False,
        killer=lambda pid: killed.append(pid) or True,
    )
    assert out["terminated_pids"] == []
    assert killed == []
    assert any(s.get("reason") == "missing_creation_date" for s in out["skipped"])


def test_review_cache_token_mismatch_does_not_unlink_new_holder_lock(tmp_path: Path):
    from core.reviewer import ReviewCache

    cache_path = tmp_path / "review_cache.json"
    rc = ReviewCache(cache_path)
    with rc._cache_lock():
        # Simulate another holder taking over the lock file with a new token
        rc.lock_path.write_text("other_pid:999999999", encoding="utf-8")
    assert rc.lock_path.exists()
    assert rc.lock_path.read_text(encoding="utf-8") == "other_pid:999999999"


def test_cleanup_opencode_handles_taskkill_timeout_expired(monkeypatch):
    import os
    import subprocess
    import core.resources as res_mod

    if os.name != "nt":
        return
    fake_proc = {
        "name": "opencode.exe",
        "pid": 65432,
        "ppid": 1000,
        "creation_date": "2026-12-18T10:00:00.000000+03:00",
        "parent_name": "T3 Code (Beta).exe",
        "parent_cmdline": "",
        "cmdline": "opencode.exe serve --hostname=127.0.0.1 --port=59954",
        "working_set_bytes": 250 * 1024 * 1024,
    }
    monkeypatch.setattr(res_mod, "_pid_alive", lambda pid: True)

    def _raise_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="taskkill", timeout=5)

    monkeypatch.setattr(res_mod.subprocess, "run", _raise_timeout)
    monkeypatch.setattr(res_mod.time, "sleep", lambda s: None)
    out = res_mod.cleanup_idle_opencode_processes(
        dry_run=False,
        process_lister=lambda: [dict(fake_proc)],
        active_checker=lambda: False,
    )
    assert out["terminated_pids"] == []
    assert out["failed_pids"] == [65432]

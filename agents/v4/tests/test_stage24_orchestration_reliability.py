"""Stage 24 tests: idempotent dispatch completion, crash/timeout recovery, concurrency, and decision gates."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from core import scheduler as sched_mod
from core.kanban import KanbanStore, MAX_COMPLETED_DISPATCHES, compute_fingerprint
from core.routing import evaluate_decision_gate


def _enqueue(ks: KanbanStore, tag: str = "t1", profile: str = "doc_auditor") -> str:
    res = ks.enqueue("projA", profile, f"Title {tag}", f"Prompt {tag}", compute_fingerprint("projA", tag))
    assert res["enqueued"] is True
    return res["task"]["id"]


def test_claim_assigns_unique_dispatch_id_and_increments_attempt(tmp_path: Path):
    ks = KanbanStore(tmp_path / "kanban.json")
    tid = _enqueue(ks)

    c1 = ks.claim_task(tid, owner_pid=os.getpid(), owner_tag="w1")
    assert c1 is not None
    assert c1["dispatch_id"].startswith("dsp_")
    assert c1["dispatch_attempt"] == 1

    # Double claim while Running returns None
    assert ks.claim_task(tid, owner_pid=os.getpid(), owner_tag="w2") is None

    # Defer and re-claim produces a distinct dispatch_id and attempt 2
    r1 = ks.complete_dispatch(tid, c1["dispatch_id"], "Pending", outcome="deferred")
    assert r1["accepted"] is True
    c2 = ks.claim_task(tid, owner_pid=os.getpid(), owner_tag="w2")
    assert c2 is not None
    assert c2["dispatch_id"] != c1["dispatch_id"]
    assert c2["dispatch_attempt"] == 2


def test_duplicate_worker_done_is_idempotent_without_mutating_state(tmp_path: Path):
    ks = KanbanStore(tmp_path / "kanban.json")
    tid = _enqueue(ks)
    claimed = ks.claim_task(tid, owner_pid=os.getpid(), owner_tag="w1")
    assert claimed is not None
    did = claimed["dispatch_id"]

    first = ks.complete_dispatch(tid, did, "Needs Review", outcome="succeeded", report_path="rep1.json")
    assert first["accepted"] is True
    assert first["duplicate"] is False
    assert first["stale"] is False
    assert first["status"] == "accepted"
    ts_first = first["task"]["updated_at"]

    time.sleep(0.01)
    dup = ks.complete_dispatch(tid, did, "Blocked", outcome="failed", report_path="rep_evil.json")
    assert dup["accepted"] is False
    assert dup["duplicate"] is True
    assert dup["stale"] is False
    assert dup["status"] == "duplicate_ignored"
    assert dup["task"]["state"] == "Needs Review"
    assert dup["task"]["report_path"] == "rep1.json"
    assert dup["task"]["updated_at"] == ts_first

    # Same dispatch_id used against a different task fails closed
    tid2 = _enqueue(ks, tag="t2")
    mismatch = ks.complete_dispatch(tid2, did, "Needs Review", outcome="succeeded")
    assert mismatch["accepted"] is False
    assert mismatch["stale"] is True
    assert mismatch["status"] == "dispatch_task_mismatch"


def test_crash_recovery_and_timeout_invalidate_stale_dispatch(tmp_path: Path):
    ks = KanbanStore(tmp_path / "kanban.json")
    t_dead = _enqueue(ks, tag="dead")
    t_slow = _enqueue(ks, tag="slow")

    c_dead = ks.claim_task(t_dead, owner_pid=999999, owner_tag="dead_proc")
    c_slow = ks.claim_task(t_slow, owner_pid=os.getpid(), owner_tag="stuck_live")
    assert c_dead is not None and c_slow is not None

    # Age c_slow beyond timeout threshold while PID stays alive
    raw = ks._load()
    for t in raw["tasks"]:
        if t["id"] == t_slow:
            t["claimed_at"] = time.time() - 1200.0
    ks._save(raw)

    recovered = ks.recover_orphaned_running(
        lambda pid: pid == os.getpid(),
        lock_owner=None,
        max_unowned_age_sec=30.0,
        max_run_age_sec=900.0,
    )
    assert set(recovered) == {t_dead, t_slow}

    # Retry claims both tasks with brand-new dispatch IDs
    c_dead_retry = ks.claim_task(t_dead, owner_pid=os.getpid(), owner_tag="retry1")
    c_slow_retry = ks.claim_task(t_slow, owner_pid=os.getpid(), owner_tag="retry2")
    assert c_dead_retry is not None and c_slow_retry is not None

    # Zombie completions from old attempts are rejected and never clobber active retries
    stale_dead = ks.complete_dispatch(t_dead, c_dead["dispatch_id"], "Blocked", outcome="failed")
    stale_slow = ks.complete_dispatch(t_slow, c_slow["dispatch_id"], "Needs Review", outcome="succeeded")
    assert stale_dead["accepted"] is False and stale_dead["stale"] is True
    assert stale_dead["status"] == "stale_dispatch_recovered"
    assert stale_slow["accepted"] is False and stale_slow["stale"] is True
    assert stale_slow["status"] == "stale_dispatch_recovered"

    by_id = {t["id"]: t for t in ks.list_tasks()}
    assert by_id[t_dead]["state"] == "Running"
    assert by_id[t_dead]["dispatch_id"] == c_dead_retry["dispatch_id"]
    assert by_id[t_slow]["state"] == "Running"
    assert by_id[t_slow]["dispatch_id"] == c_slow_retry["dispatch_id"]


def test_release_claim_backwards_compatible_and_fenced(tmp_path: Path):
    ks = KanbanStore(tmp_path / "kanban.json")
    t1 = _enqueue(ks, tag="legacy_rel")
    c1 = ks.claim_task(t1, owner_pid=os.getpid())
    assert c1 is not None

    # Wrong dispatch_id raises ValueError without modifying state
    with pytest.raises(ValueError):
        ks.release_claim(t1, "Blocked", dispatch_id="dsp_wrong")
    assert ks.list_tasks()[0]["state"] == "Running"

    # Legacy release_claim without dispatch_id still works
    rel = ks.release_claim(t1, "Needs Review", report_path="ok.json")
    assert rel["state"] == "Needs Review"
    assert "dispatch_id" not in rel


def test_concurrent_claim_and_complete_dispatch_exactly_once(tmp_path: Path):
    ks = KanbanStore(tmp_path / "kanban.json")
    tid = _enqueue(ks, tag="race")

    # 8 threads race claim_task -> exactly 1 winner
    claim_results: list[dict | None] = []
    b1 = threading.Barrier(8)
    lock = threading.Lock()

    def _claim(i: int) -> None:
        b1.wait()
        r = ks.claim_task(tid, owner_pid=os.getpid(), owner_tag=f"w{i}")
        with lock:
            claim_results.append(r)

    threads = [threading.Thread(target=_claim, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    winners = [r for r in claim_results if r is not None]
    assert len(winners) == 1
    did = winners[0]["dispatch_id"]

    # 8 threads race complete_dispatch with the same dispatch_id -> exactly 1 accepted, 7 duplicate
    done_results: list[dict] = []
    b2 = threading.Barrier(8)

    def _done(i: int) -> None:
        b2.wait()
        r = ks.complete_dispatch(tid, did, "Needs Review", outcome="succeeded", report_path=f"r{i}.json")
        with lock:
            done_results.append(r)

    threads = [threading.Thread(target=_done, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert sum(1 for r in done_results if r["accepted"]) == 1
    assert sum(1 for r in done_results if r["duplicate"]) == 7
    assert sum(1 for r in done_results if r["stale"]) == 0


def test_completed_dispatches_bounded(tmp_path: Path, monkeypatch):
    from core import kanban as kanban_mod

    limit = 5
    monkeypatch.setattr(kanban_mod, "MAX_COMPLETED_DISPATCHES", limit)
    ks = KanbanStore(tmp_path / "kanban.json")
    for i in range(limit + 4):
        tid = ks.enqueue("p", "doc_auditor", f"T{i}", "P", compute_fingerprint("p", str(i)))["task"]["id"]
        c = ks.claim_task(tid, owner_pid=os.getpid())
        assert c is not None
        ks.complete_dispatch(tid, c["dispatch_id"], "Needs Review", outcome="succeeded")
    raw = ks._load()
    assert len(raw["completed_dispatches"]) == limit
    assert MAX_COMPLETED_DISPATCHES == 500


def test_scheduler_uses_dispatch_id_and_skips_metrics_on_stale(tmp_path: Path, monkeypatch):
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    (proj_dir / "README.md").write_text("# Demo\n", encoding="utf-8")
    (tmp_path / "state").mkdir()
    (tmp_path / "reports").mkdir()
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "doc_auditor.json").write_text(
        json.dumps({"name": "doc_auditor", "context_size": 8192, "thinking": False, "forbidden_actions": ["edit_source_code"], "allowed_tools": ["read_file"]}),
        encoding="utf-8",
    )

    ks = KanbanStore(tmp_path / "state" / "kanban.json")
    tid = _enqueue(ks, tag="sched1", profile="doc_auditor")

    cfg = {
        "provider": {"type": "mock", "endpoint": "http://127.0.0.1:1", "model": "mock-model", "default_context": 8192, "unload_on_autonomous_pause": False},
        "scheduler": {"autonomous_enabled": True, "max_tasks_per_run": 1, "max_task_duration_sec": 900},
        "resources": {},
        "security": {"read_only_projects": True},
        "worker": {"enable_learning_hints": False},
    }
    projects_cfg = {"projects": [{"id": "projA", "root_path": str(proj_dir), "enabled": True, "priority": 1}]}

    monkeypatch.setattr(sched_mod, "check_resources", lambda *a, **k: {"ok": True, "reasons": []})
    monkeypatch.setattr(sched_mod, "get_lock_owner", lambda: None)
    monkeypatch.setattr(sched_mod, "run_scheduler_cycle", lambda *a, **k: {"ok": True, "paused": False, "planned": []})

    def _stale_worker(**kwargs):
        # Simulate another supervisor recovering and re-claiming while this attempt was running
        active = next(t for t in ks.list_tasks() if t["id"] == tid)
        ks.recover_orphaned_running(lambda pid: False, lock_owner=None, max_unowned_age_sec=0.0)
        reclaimed = ks.claim_task(tid, owner_pid=os.getpid(), owner_tag="new_attempt")
        assert reclaimed is not None and reclaimed["dispatch_id"] != active["dispatch_id"]
        return {"status": "COMPLETED", "escalate": False, "metrics": {"latency_sec": 1.0, "tokens": 5, "schema_valid": True}}

    monkeypatch.setattr(sched_mod, "run_worker_task", _stale_worker)
    out = sched_mod.run_autonomous_cycle(tmp_path, cfg, projects_cfg, ignore_idle=True)

    assert out["status"] == "COMPLETED"
    assert out["executed"][0]["dispatch_status"] == "stale_dispatch_recovered"
    # Active retry was NOT clobbered
    task_now = next(t for t in ks.list_tasks() if t["id"] == tid)
    assert task_now["state"] == "Running"
    assert task_now["claimed_owner"] == "new_attempt"
    # Metrics and telemetry were NOT polluted by stale completion
    metrics = json.loads((tmp_path / "state" / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["tasks_total"] == 0
    assert not (tmp_path / "state" / "telemetry.jsonl").exists()


def test_decision_gates_deterministic_and_fail_closed():
    # Normal code edit allowed for write-capable worker, denied for read-only worker
    assert evaluate_decision_gate("code_edit", actor_role="worker", is_read_only=False)["allowed"] is True
    ro = evaluate_decision_gate("code_edit", actor_role="worker", is_read_only=True)
    assert ro["allowed"] is False and ro["decision"] == "deny"

    # Test validation requires supervisor evaluation with evidence
    tv_worker = evaluate_decision_gate("test_validation", actor_role="worker", evidence_verified=True)
    assert tv_worker["allowed"] is False and tv_worker["authority"] == "supervisor"
    tv_sup_unver = evaluate_decision_gate("test_validation", actor_role="supervisor", evidence_verified=False)
    assert tv_sup_unver["allowed"] is False
    tv_sup_ok = evaluate_decision_gate("test_validation", actor_role="supervisor", evidence_verified=True)
    assert tv_sup_ok["allowed"] is True and tv_sup_ok["decision"] == "allow"

    # High-impact actions strictly require explicit user grant (bare approved_by="user" is BLOCKED)
    for act in (
        "security_policy_change",
        "git_merge",
        "git_push",
        "production_deploy",
        "force_push",
        "destructive_reset",
        "hardware_actuation",
    ):
        assert evaluate_decision_gate(act, actor_role="worker")["allowed"] is False
        assert evaluate_decision_gate(act, actor_role="supervisor", approved_by="supervisor")["allowed"] is False
        assert evaluate_decision_gate(act, actor_role="supervisor", approved_by="user")["allowed"] is False
        grant = {
            "grant_id": f"s24-{act}",
            "action": act,
            "scope": "test",
            "issued_by": "user",
            "source": "explicit_user",
            "expires_at": time.time() + 30.0,
        }
        ok = evaluate_decision_gate(
            act,
            actor_role="supervisor",
            approval_grant=grant,
            expected_scope="test",
            provenance_verifier=lambda g, a, s: True,
        )
        assert ok["allowed"] is True and ok["authority"] == "user"

    # Strict GPT/Codex Opt-In
    assert evaluate_decision_gate("codex_dispatch", actor_role="supervisor")["allowed"] is False
    assert evaluate_decision_gate("codex_dispatch", actor_role="supervisor", approved_by="user")["allowed"] is False
    assert evaluate_decision_gate("codex_dispatch", actor_role="supervisor", codex_permitted=True)["allowed"] is True
    codex_grant = {
        "grant_id": "s24-codex",
        "action": "codex_dispatch",
        "scope": "test",
        "issued_by": "user",
        "source": "explicit_user",
        "expires_at": time.time() + 30.0,
    }
    assert evaluate_decision_gate(
        "codex_dispatch",
        actor_role="worker",
        approval_grant=codex_grant,
        expected_scope="test",
        provenance_verifier=lambda g, a, s: True,
    )["allowed"] is True

    # Unknown action fails closed
    unk = evaluate_decision_gate("drop_prod_tables", actor_role="supervisor")
    assert unk["allowed"] is False and unk["authority"] == "user" and unk["decision"] == "require_approval"

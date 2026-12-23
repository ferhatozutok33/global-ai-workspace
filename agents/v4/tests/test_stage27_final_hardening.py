"""Stage 27 final hardening tests: persistent grant ledger, expiry, issuer enforcement, concurrency, and dispatch collision safety."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from core import kanban as kanban_mod
from core.kanban import KanbanStore, compute_fingerprint
from core.routing import ApprovalGrantLedger, evaluate_decision_gate

WT_ROOT = Path(__file__).resolve().parent.parent


def test_grant_issuer_override_and_require_grant_fail_closed(tmp_path: Path):
    ledger_path = tmp_path / "used_grants.json"

    # Outer approved_by="user" must NOT rescue a grant missing issued_by (or missing expires_at)!
    res_no_issuer = evaluate_decision_gate(
        "git_push",
        actor_role="supervisor",
        approved_by="user",
        approval_grant={"grant_id": "g-no-issuer", "action": "git_push", "scope": "repo", "source": "explicit_user", "expires_at": time.time() + 30.0},
        expected_scope="repo",
        ledger_path=ledger_path,
    )
    assert res_no_issuer["allowed"] is False
    assert res_no_issuer["decision"] == "deny"
    assert res_no_issuer["reason"] == "missing_user_approval_provenance"

    # require_grant=True blocks bare approved_by="user" without a grant
    res_bare = evaluate_decision_gate(
        "git_push",
        actor_role="supervisor",
        approved_by="user",
        require_grant=True,
        ledger_path=ledger_path,
    )
    assert res_bare["allowed"] is False and res_bare["reason"] == "approval_grant_required"

    # require_grant=True also blocks bare codex_dispatch without grant or codex_permitted
    res_codex = evaluate_decision_gate(
        "codex_dispatch",
        actor_role="supervisor",
        approved_by="user",
        require_grant=True,
        ledger_path=ledger_path,
    )
    assert res_codex["allowed"] is False and res_codex["reason"] == "approval_grant_required"

    # Missing grant_id rejected when persistent ledger is attached
    res_no_id = evaluate_decision_gate(
        "git_push",
        actor_role="supervisor",
        approval_grant={"action": "git_push", "scope": "repo", "issued_by": "user", "source": "explicit_user", "expires_at": time.time() + 30.0},
        expected_scope="repo",
        ledger_path=ledger_path,
    )
    assert res_no_id["allowed"] is False and res_no_id["reason"] == "missing_grant_id"


def test_grant_expiry_validation_and_pruning(tmp_path: Path):
    ledger_path = tmp_path / "used_grants.json"
    ledger = ApprovalGrantLedger(ledger_path)

    # Expired grant rejected
    r_exp = evaluate_decision_gate(
        "git_merge",
        actor_role="supervisor",
        approval_grant={
            "grant_id": "g-expired",
            "action": "git_merge",
            "scope": "repo",
            "issued_by": "user",
            "source": "explicit_user",
            "expires_at": time.time() - 5.0,
        },
        expected_scope="repo",
        grant_ledger=ledger,
    )
    assert r_exp["allowed"] is False and r_exp["reason"] == "approval_expired"

    # Malformed expires_at values fail closed
    for bad_exp in (True, "2099-01-01", float("nan"), float("inf")):
        r_bad = evaluate_decision_gate(
            "git_merge",
            actor_role="supervisor",
            approval_grant={
                "grant_id": "g-bad-exp",
                "action": "git_merge",
                "scope": "repo",
                "issued_by": "user",
                "source": "explicit_user",
                "expires_at": bad_exp,
            },
            expected_scope="repo",
            grant_ledger=ledger,
        )
        assert r_bad["allowed"] is False and r_bad["reason"] == "invalid_grant_expiry"

    # Non-expiring grant and recent expired entry (within 60s skew grace) survive pruning; older expired entry is pruned
    assert ledger.try_consume("g-perm", action="git_merge", scope="repo") is True
    assert ledger.try_consume("g-grace-exp", action="git_merge", scope="repo", expires_at=time.time() - 10.0) is True
    assert ledger.try_consume("g-old-exp", action="git_merge", scope="repo", expires_at=time.time() - 120.0) is True
    assert ledger.try_consume("g-trigger", action="git_merge", scope="repo") is True
    raw = json.loads(ledger_path.read_text(encoding="utf-8"))
    consumed = raw["consumed"]
    assert ApprovalGrantLedger.hash_grant_id("g-perm") in consumed
    assert ApprovalGrantLedger.hash_grant_id("g-grace-exp") in consumed
    assert ApprovalGrantLedger.hash_grant_id("g-trigger") in consumed
    assert ApprovalGrantLedger.hash_grant_id("g-old-exp") not in consumed


def test_persistent_grant_ledger_survives_restart_and_blocks_replay_without_raw_id(tmp_path: Path):
    ledger_path = tmp_path / "used_grants.json"
    raw_secret_gid = "grant-secret-99887766"
    grant = {
        "grant_id": raw_secret_gid,
        "action": "security_policy_change",
        "scope": "profile:bug_hunter",
        "issued_by": "user",
        "source": "explicit_user",
        "expires_at": time.time() + 30.0,
    }

    # Process 1 consumes grant (with explicit test provenance verifier)
    _ok_verifier = lambda g, a, s: True
    r1 = evaluate_decision_gate(
        "security_policy_change",
        actor_role="supervisor",
        approval_grant=grant,
        expected_scope="profile:bug_hunter",
        ledger_path=ledger_path,
        require_grant=True,
        provenance_verifier=_ok_verifier,
    )
    assert r1["allowed"] is True
    disk_text = ledger_path.read_text(encoding="utf-8")
    assert raw_secret_gid not in disk_text
    assert raw_secret_gid not in json.dumps(r1)

    # Simulated restart: fresh ledger instance on same disk file rejects replay
    r2 = evaluate_decision_gate(
        "security_policy_change",
        actor_role="supervisor",
        approval_grant=grant,
        expected_scope="profile:bug_hunter",
        ledger_path=ledger_path,
        require_grant=True,
        provenance_verifier=_ok_verifier,
    )
    assert r2["allowed"] is False and r2["reason"] == "approval_already_consumed"


def test_persistent_grant_ledger_concurrent_consume_exactly_once(tmp_path: Path):
    ledger_path = tmp_path / "used_grants.json"
    grant = {
        "grant_id": "g-race-1",
        "action": "git_push",
        "scope": "repo:v4",
        "issued_by": "user",
        "source": "explicit_user",
        "expires_at": time.time() + 30.0,
    }
    results: list[dict] = []
    barrier = threading.Barrier(8)
    lock = threading.Lock()
    _ok_verifier = lambda g, a, s: True

    def _run() -> None:
        barrier.wait()
        r = evaluate_decision_gate(
            "git_push",
            actor_role="supervisor",
            approval_grant=grant,
            expected_scope="repo:v4",
            ledger_path=ledger_path,
            require_grant=True,
            provenance_verifier=_ok_verifier,
        )
        with lock:
            results.append(r)

    threads = [threading.Thread(target=_run) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert sum(1 for r in results if r["allowed"]) == 1
    assert sum(1 for r in results if not r["allowed"] and r["reason"] == "approval_already_consumed") == 7


def test_cli_gate_persistent_replay_with_isolated_ledger(tmp_path: Path):
    ledger_path = tmp_path / "cli_grants.json"
    # CLI has no hardware/OS provenance verifier: well-formed 30s JSON grant fails closed.
    grant_json = json.dumps({
        "grant_id": "cli-g-1",
        "action": "production_deploy",
        "scope": "svc:api",
        "issued_by": "user",
        "source": "explicit_user",
        "expires_at": time.time() + 30.0,
    })
    cmd = [
        sys.executable, "-B", str(WT_ROOT / "cli.py"), "gate",
        "--action", "production_deploy",
        "--actor-role", "supervisor",
        "--expected-scope", "svc:api",
        "--grant-json", grant_json,
        "--ledger-path", str(ledger_path),
        "--require-grant",
    ]
    r1 = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert r1.returncode == 2 and json.loads(r1.stdout)["reason"] == "unverified_user_provenance"
    # Unverified grant must not even consume the grant ID in the ledger.
    assert json.loads(ledger_path.read_text(encoding="utf-8"))["consumed"] == {}


def test_dispatch_id_collision_avoidance_and_evicted_stale_safety(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(kanban_mod, "MAX_COMPLETED_DISPATCHES", 2)
    ks = KanbanStore(tmp_path / "kanban.json")
    t1 = ks.enqueue("p", "doc_auditor", "T1", "P", compute_fingerprint("p", "1"))["task"]["id"]
    c1 = ks.claim_task(t1, owner_pid=os.getpid())
    assert c1 is not None
    did1 = c1["dispatch_id"]
    assert ks.complete_dispatch(t1, did1, "Needs Review", outcome="succeeded")["accepted"] is True

    # Enqueue t2 first, then force uuid4() on claim_task to collide with did1 once before returning a fresh value
    t2 = ks.enqueue("p", "doc_auditor", "T2", "P", compute_fingerprint("p", "2"))["task"]["id"]
    orig_uuid4 = kanban_mod.uuid.uuid4
    fixed_hex = did1.removeprefix("dsp_")
    seq = iter([uuid.UUID(fixed_hex + "0" * 16), uuid.UUID("1" * 32)])
    monkeypatch.setattr(kanban_mod.uuid, "uuid4", lambda: next(seq))
    c2 = ks.claim_task(t2, owner_pid=os.getpid())
    monkeypatch.setattr(kanban_mod.uuid, "uuid4", orig_uuid4)
    assert c2 is not None and c2["dispatch_id"] != did1

    # Evict did1 from completed_dispatches via subsequent dispatches; stale completion STILL fails closed!
    for i in range(3, 6):
        ti = ks.enqueue("p", "doc_auditor", f"T{i}", "P", compute_fingerprint("p", str(i)))["task"]["id"]
        ci = ks.claim_task(ti, owner_pid=os.getpid())
        assert ci is not None
        ks.complete_dispatch(ti, ci["dispatch_id"], "Needs Review", outcome="succeeded")

    assert did1 not in ks._load()["completed_dispatches"]
    stale = ks.complete_dispatch(t1, did1, "Blocked", outcome="failed")
    assert stale["accepted"] is False and stale["stale"] is True
    assert stale["status"] == "stale_dispatch_rejected"
    assert next(t for t in ks.list_tasks() if t["id"] == t1)["state"] == "Needs Review"

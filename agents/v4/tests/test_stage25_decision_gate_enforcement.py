"""Stage 25 tests: Decision Gate enforcement on real execution paths, anti-replay, secret redaction, and restart fencing."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from core.kanban import KanbanStore, compute_fingerprint
from core.reviewer import ReviewCache, SupervisorReviewer
from core.routing import AdaptiveRouter, CodexQuotaPolicyError, SupervisorRouter, evaluate_decision_gate
from core.skills_loop import SkillImprovementPipeline
from core.telemetry import TelemetryStore
from core.worker import run_worker_task

WT_ROOT = Path(__file__).resolve().parent.parent


def _base_cfg() -> dict:
    return {
        "version": "4.6.0",
        "provider": {
            "type": "ollama",
            "endpoint": "http://127.0.0.1:1",
            "model": "qwen3.5:4b-q4_K_M",
            "default_context": 8192,
            "large_context": 16384,
            "output_token_budget": 256,
            "timeout_sec": 5,
            "max_task_duration_sec": 30,
            "max_retries": 0,
            "max_tool_steps": 1,
            "unload_on_finish": False,
            "unload_on_autonomous_pause": False,
        },
        "resources": {
            "min_free_ram_mb": 1,
            "min_free_vram_mb": 0,
            "max_gpu_temp_c": 120,
            "blocked_processes": [],
        },
        "routing": {
            "default_supervisor": "gemini-helium",
            "strict_codex_quota_preservation": True,
            "allow_background_codex_calls": False,
            "auto_fallback_to_codex": False,
        },
        "security": {"read_only_projects": True},
    }


def test_decision_gate_rejects_model_output_cross_action_scope_and_replay():
    used: set[str] = set()
    grant_merge = {
        "grant_id": "g-001",
        "action": "git_merge",
        "scope": "repo:v4",
        "issued_by": "user",
        "source": "explicit_user",
        "expires_at": time.time() + 30.0,
    }

    # Model/tool output cannot approve even when approved_by="user"
    r_model = evaluate_decision_gate(
        "git_push",
        actor_role="supervisor",
        approved_by="user",
        approval_source="model_output",
    )
    assert r_model["allowed"] is False and r_model["reason"] == "model_output_cannot_approve"

    r_grant_model = evaluate_decision_gate(
        "git_merge",
        actor_role="supervisor",
        approval_grant={**grant_merge, "source": "llm"},
        expected_scope="repo:v4",
    )
    assert r_grant_model["allowed"] is False and r_grant_model["reason"] == "model_output_cannot_approve"

    # Worker cannot escalate itself as approver
    r_worker = evaluate_decision_gate("security_policy_change", actor_role="worker", approved_by="worker")
    assert r_worker["allowed"] is False and r_worker["reason"] == "worker_or_model_cannot_approve"

    # Grant for git_merge CANNOT be reused for git_push
    r_cross_act = evaluate_decision_gate(
        "git_push",
        actor_role="supervisor",
        approval_grant=grant_merge,
        expected_scope="repo:v4",
        used_grant_ids=used,
    )
    assert r_cross_act["allowed"] is False and r_cross_act["reason"] == "approval_action_mismatch"
    assert "g-001" not in used

    # Grant for repo:v4 CANNOT be reused for repo:other
    r_cross_scope = evaluate_decision_gate(
        "git_merge",
        actor_role="supervisor",
        approval_grant=grant_merge,
        expected_scope="repo:other",
        used_grant_ids=used,
    )
    assert r_cross_scope["allowed"] is False and r_cross_scope["reason"] == "approval_scope_mismatch"
    assert "g-001" not in used

    # Exact matching grant succeeds once (with test provenance verifier), then replay is rejected
    _ok_verifier = lambda g, a, s: True
    r_ok = evaluate_decision_gate(
        "git_merge",
        actor_role="supervisor",
        approval_grant=grant_merge,
        expected_scope="repo:v4",
        used_grant_ids=used,
        provenance_verifier=_ok_verifier,
    )
    assert r_ok["allowed"] is True and "g-001" in used

    r_replay = evaluate_decision_gate(
        "git_merge",
        actor_role="supervisor",
        approval_grant=grant_merge,
        expected_scope="repo:v4",
        used_grant_ids=used,
        provenance_verifier=_ok_verifier,
    )
    assert r_replay["allowed"] is False and r_replay["reason"] == "approval_already_consumed"


def test_decision_gate_redacts_secrets_in_records():
    fake_secret = "ghp_" + ("A1" * 18)
    res = evaluate_decision_gate(
        f"unknown_{fake_secret}",
        actor_role="worker",
        expected_scope=f"token={fake_secret}",
    )
    blob = json.dumps(res)
    assert fake_secret not in blob
    assert "[REDACTED_SECRET]" in blob
    assert res["allowed"] is False


def test_worker_execution_path_enforces_code_edit_gate_before_provider(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.py").write_text("x = 1\n", encoding="utf-8")
    reports = tmp_path / "reports"
    reports.mkdir()
    cfg = _base_cfg()
    sup = SupervisorRouter(tmp_path / "sup.json", cfg, t3_db_path=None)
    sup.set_supervisor("gemini-helium")
    router = AdaptiveRouter(sup, health_tracker=None)
    cache = ReviewCache(tmp_path / "rc.json")
    ro_profile = {
        "name": "bug_hunter",
        "role": "Read-only auditor",
        "context_size": 8192,
        "token_budget": 128,
        "allowed_tools": ["read_file"],
        "forbidden_actions": ["edit_source_code"],
    }

    called = False

    class _BoomProvider:
        def chat(self, *args, **kwargs):
            nonlocal called
            called = True
            raise AssertionError("Provider must not be called when decision gate blocks")

    # Even if a caller supplies a valid design review override or forces requires_write=True,
    # a read-only profile is blocked by the code_edit decision gate (Wait: design review gate also blocks
    # missing attestation; pass a benign context where design_review passes OR verify blocked before provider).
    res = run_worker_task(
        cfg=cfg,
        profile=ro_profile,
        project_root=proj,
        reports_dir=reports,
        task_prompt="edit file",
        provider=_BoomProvider(),
        design_review_context={"requires_write": True, "complexity": "low", "risk_level": "low"},
        router=router,
        review_cache=cache,
        trusted_project_id="proj",
    )
    assert res["status"] == "BLOCKED"
    assert res["provider_called"] is False
    assert called is False
    assert res["decision_gate"]["action"] == "code_edit"
    assert res["decision_gate"]["reason"] == "read_only_worker_cannot_edit_code"


def test_reviewer_and_router_execution_paths_enforce_gates(tmp_path: Path):
    cfg = _base_cfg()
    ks = KanbanStore(tmp_path / "kanban.json")
    tid = ks.enqueue("p", "bug_hunter", "T1", "P", compute_fingerprint("p", "t1"))["task"]["id"]
    ks.transition(tid, "Needs Review")
    rev = SupervisorReviewer(tmp_path / "metrics.json", ks)
    sup = SupervisorRouter(tmp_path / "sup.json", cfg, kanban=ks, t3_db_path=None)
    sup.set_supervisor("gemini-helium")

    # Worker cannot self-verify test_validation
    with pytest.raises(PermissionError, match="test_validation"):
        rev.review_task(tid, "true_positive", "self ok", actor_role="worker", evidence_verified=True)

    # Unverified supervisor evidence blocked
    with pytest.raises(PermissionError, match="test_validation"):
        rev.review_task(tid, "true_positive", "no proof", actor_role="supervisor", evidence_verified=False)

    # Model output cannot approve validation
    with pytest.raises(PermissionError, match="model_output_cannot_approve"):
        rev.review_task(tid, "true_positive", "llm said ok", actor_role="supervisor", approval_source="model_output")

    # Strict GPT/Codex Opt-In enforced via decision gate in assert_dispatch_allowed & set_supervisor
    with pytest.raises(CodexQuotaPolicyError):
        sup.assert_dispatch_allowed("codex", "gpt-6.2-sol", role="worker")
    with pytest.raises(CodexQuotaPolicyError):
        sup.set_supervisor("gpt-6.2-sol", explicit_user_switch=False)

    # Authorized supervisor with verified evidence succeeds
    out = rev.review_task(tid, "true_positive", "verified", actor_role="supervisor", evidence_verified=True)
    assert out["task"]["state"] == "Verified"


def test_skills_loop_enforces_hmac_and_decision_gate(tmp_path: Path):
    iso = tmp_path / "v4_iso"
    (iso / "profiles").mkdir(parents=True)
    (iso / "profiles" / "bug_hunter.json").write_text(
        json.dumps({"name": "bug_hunter", "role": "auditor"}, indent=2) + "\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(iso), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(iso), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(iso), "config", "user.email", "t@local"], check=True)
    subprocess.run(["git", "-C", str(iso), "add", "."], check=True)
    subprocess.run(["git", "-C", str(iso), "commit", "-m", "init", "-q"], check=True)

    pipe = SkillImprovementPipeline(iso, provenance_verifier=lambda g, a, s: True)
    tok = pipe.get_supervisor_token()
    exp = time.time() + 30.0

    with pytest.raises(PermissionError):
        pipe.apply_profile_rule("bug_hunter", "evil", supervisor_token="wrong")

    with pytest.raises(PermissionError, match="model_output_cannot_approve"):
        pipe.apply_profile_rule("bug_hunter", "evil", supervisor_token=tok, approval_source="model_output")

    with pytest.raises(PermissionError, match="approval_action_mismatch"):
        pipe.apply_profile_rule(
            "bug_hunter",
            "evil",
            supervisor_token=tok,
            approval_grant={"grant_id": "sl-bad-1", "action": "git_merge", "scope": "profile:bug_hunter", "issued_by": "user", "source": "explicit_user", "expires_at": exp},
        )

    sha1 = pipe.apply_profile_rule(
        "bug_hunter",
        "Check callers first",
        supervisor_token=tok,
        approval_grant={"grant_id": "sl-ok-1", "action": "security_policy_change", "scope": "profile:bug_hunter", "issued_by": "user", "source": "explicit_user", "expires_at": exp},
    )
    assert len(sha1) >= 7
    with pytest.raises(PermissionError, match="approval_action_mismatch"):
        pipe.rollback_last_update(
            supervisor_token=tok,
            approval_grant={"grant_id": "sl-bad-2", "action": "security_policy_change", "scope": "git:HEAD", "issued_by": "user", "source": "explicit_user", "expires_at": exp},
        )
    with pytest.raises(PermissionError, match="approval_grant_required"):
        pipe.rollback_last_update(supervisor_token=tok)
    sha2 = pipe.rollback_last_update(
        supervisor_token=tok,
        approval_grant={"grant_id": "sl-rb-1", "action": "destructive_reset", "scope": "git:HEAD", "issued_by": "user", "source": "explicit_user", "expires_at": exp},
    )
    assert sha2 != sha1


def test_scheduler_restart_preserves_dispatch_fencing_and_no_double_metrics(tmp_path: Path):
    state_dir = tmp_path / "state"
    # Process 1 claims task and crashes before completion
    ks1 = KanbanStore(state_dir / "kanban.json")
    tid = ks1.enqueue("p", "doc_auditor", "RestartTask", "P", compute_fingerprint("p", "restart"))["task"]["id"]
    c1 = ks1.claim_task(tid, owner_pid=999999, owner_tag="proc1")
    assert c1 is not None
    did1 = c1["dispatch_id"]

    # Simulate fresh process restart (brand-new objects reading persisted JSON state)
    ks2 = KanbanStore(state_dir / "kanban.json")
    rev2 = SupervisorReviewer(state_dir / "metrics.json", ks2)
    tel2 = TelemetryStore(state_dir / "telemetry.jsonl")
    recovered = ks2.recover_orphaned_running(lambda pid: pid == os.getpid(), lock_owner=None)
    assert recovered == [tid]

    c2 = ks2.claim_task(tid, owner_pid=os.getpid(), owner_tag="proc2")
    assert c2 is not None and c2["dispatch_id"] != did1
    did2 = c2["dispatch_id"]

    # Pre-restart stale worker returns late -> rejected, no metrics recorded
    late = ks2.complete_dispatch(tid, did1, "Blocked", outcome="failed")
    assert late["accepted"] is False and late["stale"] is True
    assert late["status"] == "stale_dispatch_recovered"

    # Active post-restart worker completes exactly once
    done1 = ks2.complete_dispatch(tid, did2, "Needs Review", outcome="succeeded", report_path="ok.json")
    done2 = ks2.complete_dispatch(tid, did2, "Needs Review", outcome="succeeded", report_path="dup.json")
    assert done1["accepted"] is True
    assert done2["accepted"] is False and done2["duplicate"] is True
    if done1["accepted"]:
        rev2.record_execution({"status": "COMPLETED", "escalate": False, "metrics": {"latency_sec": 1.0, "tokens": 10, "schema_valid": True}})
        tel2.record({"task_id": tid, "dispatch_id": did2, "project_id": "p", "task_category": "doc_auditor", "selected_worker": "qwen3.5:4b-q4_K_M", "model_calls": 1})
    assert rev2._load()["tasks_total"] == 1
    assert len(tel2.load_all()) == 1
    assert ks2.list_tasks()[0]["report_path"] == "ok.json"


def test_cli_gate_command_enforces_exit_codes(tmp_path: Path):
    py = sys.executable
    ledger = tmp_path / "gate_grants.json"
    deny = subprocess.run(
        [py, "-B", str(WT_ROOT / "cli.py"), "gate", "--action", "git_push", "--actor-role", "supervisor", "--ledger-path", str(ledger)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert deny.returncode == 2
    assert json.loads(deny.stdout)["allowed"] is False

    # Bare --approved-by user is now BLOCKED (P0 closure)
    deny_bare = subprocess.run(
        [py, "-B", str(WT_ROOT / "cli.py"), "gate", "--action", "git_push", "--actor-role", "supervisor", "--approved-by", "user", "--ledger-path", str(ledger)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert deny_bare.returncode == 2
    assert json.loads(deny_bare.stdout)["reason"] == "approval_grant_required"

    # CLI has no OS/hardware provenance verifier installed: even a well-formed 30s JSON grant fails closed.
    grant_json = json.dumps({
        "grant_id": "cli-s25-1",
        "action": "git_push",
        "scope": "repo:v4",
        "issued_by": "user",
        "source": "explicit_user",
        "expires_at": time.time() + 30.0,
    })
    blocked_unverified = subprocess.run(
        [py, "-B", str(WT_ROOT / "cli.py"), "gate", "--action", "git_push", "--actor-role", "supervisor", "--expected-scope", "repo:v4", "--grant-json", grant_json, "--ledger-path", str(ledger)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert blocked_unverified.returncode == 2
    assert json.loads(blocked_unverified.stdout)["reason"] == "unverified_user_provenance"

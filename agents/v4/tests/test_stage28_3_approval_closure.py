"""Stage 28.3 adversarial approval-security attack tests (10 vectors + crash recovery)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from core.routing import ApprovalGrantLedger, evaluate_decision_gate
from core.skills_loop import SkillImprovementPipeline

WT_ROOT = Path(__file__).resolve().parent.parent


def _init_iso_v4(base: Path) -> tuple[Path, SkillImprovementPipeline, str]:
    iso = base / "v4_iso"
    (iso / "profiles").mkdir(parents=True, exist_ok=True)
    (iso / "profiles" / "bug_hunter.json").write_text(
        json.dumps({"name": "bug_hunter", "role": "auditor"}, indent=2) + "\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(iso), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(iso), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(iso), "config", "user.email", "t@local"], check=True)
    subprocess.run(["git", "-C", str(iso), "add", "."], check=True)
    subprocess.run(["git", "-C", str(iso), "commit", "-m", "init", "-q"], check=True)
    pipe = SkillImprovementPipeline(iso)
    return iso, pipe, pipe.get_supervisor_token()


def _valid_grant(action: str, scope: str, gid: str, ttl_sec: float = 30.0) -> dict:
    return {
        "grant_id": gid,
        "action": action,
        "scope": scope,
        "issued_by": "user",
        "source": "explicit_user",
        "expires_at": time.time() + ttl_sec,
    }


def test_attack_01_forged_grant_documents_same_user_os_trust_boundary(tmp_path: Path):
    """Stage 28.6 closes unverified dict acceptance: without a provenance_verifier,
    a forged plain dict with explicit_user fields fails closed with unverified_user_provenance.
    """
    forged = _valid_grant("git_push", "repo:v4", "forged-same-user-001")
    res = evaluate_decision_gate(
        "git_push",
        actor_role="worker",
        approval_grant=forged,
        expected_scope="repo:v4",
        ledger_path=tmp_path / "used_grants.json",
    )
    assert res["allowed"] is False and res["reason"] == "unverified_user_provenance"


def test_attack_02_bare_approved_by_user_bypass_blocked_on_api_and_cli(tmp_path: Path):
    ledger = tmp_path / "used_grants.json"
    # Python API default require_grant=True, require_provenance=True
    r1 = evaluate_decision_gate("git_push", actor_role="supervisor", approved_by="user", ledger_path=ledger)
    assert r1["allowed"] is False and r1["reason"] == "approval_grant_required"

    r2 = evaluate_decision_gate(
        "git_push",
        actor_role="supervisor",
        approved_by="user",
        approval_source="explicit_user",
        ledger_path=ledger,
    )
    assert r2["allowed"] is False and r2["reason"] == "approval_grant_required"

    # CLI gate blocks bare --approved-by user even with --approval-source explicit_user
    p_gate = subprocess.run(
        [
            sys.executable, "-B", str(WT_ROOT / "cli.py"), "gate",
            "--action", "git_push", "--actor-role", "worker",
            "--approved-by", "user", "--approval-source", "explicit_user",
            "--ledger-path", str(ledger),
        ],
        capture_output=True, text=True, check=False,
    )
    assert p_gate.returncode == 2
    assert json.loads(p_gate.stdout)["reason"] == "approval_grant_required"

    # CLI rollback blocks bare call without grant
    p_rb = subprocess.run(
        [sys.executable, "-B", str(WT_ROOT / "cli.py"), "rollback", "--approved-by", "user"],
        capture_output=True, text=True, check=False,
    )
    assert p_rb.returncode == 2


def test_attack_03_worker_impersonation_blocked(tmp_path: Path):
    ledger = tmp_path / "used_grants.json"
    for src in ("model", "model_output", "assistant", "worker", "llm", "tool_output", "prompt"):
        g = {**_valid_grant("git_push", "repo:v4", f"imp-{src}"), "source": src}
        res = evaluate_decision_gate("git_push", actor_role="worker", approval_grant=g, expected_scope="repo:v4", ledger_path=ledger)
        assert res["allowed"] is False and res["reason"] == "model_output_cannot_approve"

    g_worker_issuer = {**_valid_grant("git_push", "repo:v4", "imp-issuer"), "issued_by": "worker"}
    r_wi = evaluate_decision_gate("git_push", actor_role="worker", approval_grant=g_worker_issuer, expected_scope="repo:v4", ledger_path=ledger)
    assert r_wi["allowed"] is False and r_wi["reason"] == "worker_or_model_cannot_approve"


def test_attack_04_supervisor_privilege_escalation_blocked(tmp_path: Path):
    _, pipe, tok = _init_iso_v4(tmp_path)
    # Token alone must NOT bypass user approval
    with pytest.raises(PermissionError, match="approval_grant_required"):
        pipe.apply_profile_rule("bug_hunter", "esc-1", supervisor_token=tok)
    with pytest.raises(PermissionError, match="approval_grant_required"):
        pipe.rollback_last_update(supervisor_token=tok)

    # supervisor_token / env / cache / cron / autonomous_scheduler sources blocked
    for src in ("supervisor", "supervisor_token", "autonomous_scheduler", "cron", "cache", "env"):
        g = {**_valid_grant("security_policy_change", "profile:bug_hunter", f"sup-{src}"), "source": src}
        with pytest.raises(PermissionError, match="supervisor_cannot_grant_user_approval"):
            pipe.apply_profile_rule("bug_hunter", f"esc-{src}", supervisor_token=tok, approval_grant=g)


def test_attack_05_missing_grant_id_blocked(tmp_path: Path):
    iso, pipe, tok = _init_iso_v4(tmp_path)
    g = {
        "action": "security_policy_change",
        "scope": "profile:bug_hunter",
        "issued_by": "user",
        "source": "explicit_user",
        "expires_at": time.time() + 30.0,
    }
    with pytest.raises(PermissionError, match="missing_grant_id"):
        pipe.apply_profile_rule("bug_hunter", "no-id", supervisor_token=tok, approval_grant=g)
    assert not (iso / "state" / "used_grants.json").read_text(encoding="utf-8").count("no-id")


def test_attack_06_expired_and_missing_expiry_grant_blocked(tmp_path: Path):
    ledger = tmp_path / "used_grants.json"
    g_exp = _valid_grant("git_push", "repo:v4", "exp-1", ttl_sec=-60.0)
    assert evaluate_decision_gate("git_push", actor_role="supervisor", approval_grant=g_exp, expected_scope="repo:v4", ledger_path=ledger)["reason"] == "approval_expired"

    g_noexp = _valid_grant("git_push", "repo:v4", "noexp-1")
    del g_noexp["expires_at"]
    assert evaluate_decision_gate("git_push", actor_role="supervisor", approval_grant=g_noexp, expected_scope="repo:v4", ledger_path=ledger)["reason"] == "missing_grant_expiry"


def test_attack_07_concurrent_consumption_no_toctou_in_skills_loop(tmp_path: Path):
    iso, _, tok = _init_iso_v4(tmp_path)
    g_race = _valid_grant("security_policy_change", "profile:bug_hunter", "race-s283-1")
    n = 8
    barrier = threading.Barrier(n)
    lock = threading.Lock()
    allowed = 0
    errors: list[str] = []

    def _attempt() -> None:
        nonlocal allowed
        p = SkillImprovementPipeline(iso, provenance_verifier=lambda g, a, s: True)
        barrier.wait()
        try:
            p._enforce_policy_gate("security_policy_change", "profile:bug_hunter", tok, approval_grant=g_race)
            with lock:
                allowed += 1
        except PermissionError:
            pass
        except Exception as exc:
            with lock:
                errors.append(f"{type(exc).__name__}:{exc}")

    threads = [threading.Thread(target=_attempt) for _ in range(n)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert allowed == 1
    assert errors == []


def test_attack_08_restart_replay_blocked_and_no_raw_grant_on_disk(tmp_path: Path):
    iso, _, tok = _init_iso_v4(tmp_path)
    pipe1 = SkillImprovementPipeline(iso, provenance_verifier=lambda g, a, s: True)
    g = _valid_grant("security_policy_change", "profile:bug_hunter", "rst-secret-id-283")
    pipe1.apply_profile_rule("bug_hunter", "rule-1", supervisor_token=tok, approval_grant=g)

    pipe2 = SkillImprovementPipeline(iso, provenance_verifier=lambda g, a, s: True)
    with pytest.raises(PermissionError, match="approval_already_consumed"):
        pipe2.apply_profile_rule("bug_hunter", "rule-2", supervisor_token=tok, approval_grant=g)

    ledger_raw = (iso / "state" / "used_grants.json").read_text(encoding="utf-8")
    assert "rst-secret-id-283" not in ledger_raw
    assert ApprovalGrantLedger.hash_grant_id("rst-secret-id-283") in ledger_raw


def test_attack_09_action_and_scope_mismatch_blocked(tmp_path: Path):
    ledger = tmp_path / "used_grants.json"
    g = _valid_grant("git_merge", "repo:v4", "bind-1")
    r_act = evaluate_decision_gate("git_push", actor_role="supervisor", approval_grant=g, expected_scope="repo:v4", ledger_path=ledger)
    r_scp = evaluate_decision_gate("git_merge", actor_role="supervisor", approval_grant=g, expected_scope="repo:prod", ledger_path=ledger)
    assert r_act["allowed"] is False and r_act["reason"] == "approval_action_mismatch"
    assert r_scp["allowed"] is False and r_scp["reason"] == "approval_scope_mismatch"


def test_attack_10_ledger_crash_stale_lock_recovery_and_corrupt_fail_closed(tmp_path: Path):
    ledger_path = tmp_path / "used_grants.json"
    ledger = ApprovalGrantLedger(ledger_path)
    assert ledger.try_consume("pre-crash-grant", action="git_push", scope="repo:v4") is True

    # Simulate crashed holder leaving stale lock (>10s old) and stray temp file
    ledger.lock_path.write_text("999999|1|0", encoding="utf-8")
    old_ts = time.time() - 30.0
    os.utime(ledger.lock_path, (old_ts, old_ts))
    (tmp_path / "used_grants.json.dead.tmp").write_text("{partial", encoding="utf-8")

    # Recovery acquires stale lock, preserves pre-crash grant, blocks replay
    ledger2 = ApprovalGrantLedger(ledger_path)
    assert ledger2.try_consume("pre-crash-grant", action="git_push", scope="repo:v4") is False
    assert ledger2.try_consume("post-crash-grant", action="git_push", scope="repo:v4") is True

    # Corrupted ledger fails closed (never silently resets to allow replay!)
    ledger_path.write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(PermissionError, match="unreadable"):
        ledger2.try_consume("pre-crash-grant", action="git_push", scope="repo:v4")

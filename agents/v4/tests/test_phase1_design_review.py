"""Targeted tests for Faz 1: Pre-code Independent Design Review."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

V4_ROOT = Path(__file__).resolve().parent.parent
if str(V4_ROOT) not in sys.path:
    sys.path.insert(0, str(V4_ROOT))

from core.kanban import KanbanStore
from core.reviewer import (
    ReviewCache,
    SupervisorReviewer,
    compute_plan_scope_delta,
    compute_review_cache_key,
    evaluate_design_review_gate,
)
from core.routing import AdaptiveRouter, SupervisorRouter


def _make_router(tmp_path: Path, supervisor: str = "gemini-helium") -> AdaptiveRouter:
    cfg = json.loads((V4_ROOT / "config" / "v4_config.json").read_text(encoding="utf-8"))
    sr = SupervisorRouter(tmp_path / "sup_state.json", cfg, t3_db_path=None)
    sr.set_supervisor(supervisor)
    return AdaptiveRouter(sr)


def test_scenario1_simple_and_deterministic_tasks_skip_design_review(tmp_path: Path):
    ar = _make_router(tmp_path)
    det = ar.route_step(task_category="lint", deterministic_capable=True, check_local_resources=False)
    assert det["design_review"]["required"] is False
    assert det["design_review"]["status"] == "SKIPPED_NOT_REQUIRED"

    simple = ar.route_step(
        task_category="coding",
        complexity="low",
        risk_level="low",
        requires_write=True,
        check_local_resources=False,
    )
    assert simple["design_review"]["required"] is False
    assert simple["design_review"]["status"] == "SKIPPED_NOT_REQUIRED"


def test_scenario2_complex_task_requires_deepseek_free_high_pre_code_review(tmp_path: Path):
    ar = _make_router(tmp_path)
    out = ar.route_step(
        task_category="coding",
        complexity="high",
        risk_level="medium",
        requires_write=True,
        check_local_resources=False,
    )
    dr = out["design_review"]
    assert dr["required"] is True
    assert dr["status"] == "DESIGN_REVIEW_REQUIRED"
    assert dr["primary_reviewer"] == "opencode/deepseek-v4.1-flash-free"
    assert dr["reviewer_options"] == {"variant": "high"}
    assert dr["role"] == "review"
    assert dr["interactionMode"] == "plan"
    assert dr["paid_fallback_allowed"] is False
    assert dr["expert_review_required"] is False
    assert dr["post_code_review_unchanged"] is True


def test_scenario3_critical_architectural_change_adds_expert_alongside_deepseek(tmp_path: Path):
    ar = _make_router(tmp_path, supervisor="gemini-helium")
    out = ar.route_step(
        task_category="architecture",
        complexity="high",
        risk_level="critical",
        requires_write=True,
        architectural_change=True,
        check_local_resources=False,
    )
    dr = out["design_review"]
    assert dr["required"] is True
    assert dr["primary_reviewer"] == "opencode/deepseek-v4.1-flash-free"
    assert dr["expert_review_required"] is True
    assert dr["expert_reviewer"] == "gemini-4-neon"
    # Codex/GPT must never be selected under Gemini supervisor.
    assert "gpt" not in str(dr["expert_reviewer"]).lower()
    assert dr["paid_fallback_allowed"] is False


def test_scenario4_deepseek_unavailable_skips_safely_without_paid_fallback(tmp_path: Path):
    ar = _make_router(tmp_path)
    # Non-critical complex task
    out = ar.route_step(
        task_category="coding",
        complexity="high",
        risk_level="medium",
        requires_write=True,
        deepseek_available=False,
        check_local_resources=False,
    )
    dr = out["design_review"]
    assert dr["status"] == "SKIPPED_FREE_UNAVAILABLE"
    assert dr["deepseek_status"] == "SKIPPED_FREE_UNAVAILABLE"
    assert dr["paid_fallback_allowed"] is False

    gate = evaluate_design_review_gate([], deepseek_available=False)
    assert gate["status"] == "SKIPPED_FREE_UNAVAILABLE"
    assert gate["paid_fallback_used"] is False
    assert gate["ready_for_implementation"] is True

    # Critical architectural task must still require expert review even when DeepSeek free is unavailable.
    crit_gate = evaluate_design_review_gate([], deepseek_available=False, expert_review_required=True, expert_review_done=False)
    assert crit_gate["status"] == "EXPERT_REVIEW_REQUIRED"
    assert crit_gate["ready_for_implementation"] is False
    assert crit_gate["paid_fallback_used"] is False


def test_scenario5_unverified_and_blocking_findings_gate_implementation():
    # Pending finding blocks even if deepseek_available=False.
    pending_gate = evaluate_design_review_gate(
        [{"severity": "HIGH", "verified_status": "pending"}],
        deepseek_available=False,
    )
    assert pending_gate["status"] == "NEEDS_SUPERVISOR_VERIFICATION"
    assert pending_gate["ready_for_implementation"] is False
    assert pending_gate["pending_count"] == 1

    # Confirmed BLOCKING requires plan revision.
    blocking_gate = evaluate_design_review_gate(
        [{"severity": "BLOCKING", "verified_status": "confirmed"}]
    )
    assert blocking_gate["status"] == "PLAN_REVISION_REQUIRED"
    assert blocking_gate["ready_for_implementation"] is False
    assert blocking_gate["blocking_confirmed"] == 1

    # False positive & duplicate do not block; MEDIUM/LOW confirmed are non-blocking notes.
    ok_gate = evaluate_design_review_gate(
        [
            {"severity": "BLOCKING", "verified_status": "false_positive"},
            {"severity": "HIGH", "verified_status": "duplicate"},
            {"severity": "MEDIUM", "verified_status": "confirmed"},
            {"severity": "LOW", "verified_status": "confirmed"},
        ]
    )
    assert ok_gate["status"] == "READY_FOR_IMPLEMENTATION"
    assert ok_gate["ready_for_implementation"] is True
    assert ok_gate["false_positives"] == 1
    assert ok_gate["duplicate_findings"] == 1
    assert ok_gate["medium_confirmed"] == 1
    assert ok_gate["low_confirmed"] == 1

    with pytest.raises(ValueError, match="severity"):
        evaluate_design_review_gate([{"severity": "CRITICAL", "verified_status": "confirmed"}])

    with pytest.raises(ValueError, match="verified_status"):
        evaluate_design_review_gate([{"severity": "HIGH", "verified_status": "ignored"}])


def test_scenario6_plan_scope_delta_and_review_cache_separation(tmp_path: Path):
    delta = compute_plan_scope_delta(
        {"core/reviewer.py": "h1", "core/routing.py": "h2", "old.py": "h3"},
        {"core/reviewer.py": "h1", "core/routing.py": "h2-mod", "cli.py": "h4"},
    )
    assert delta["affected_scopes"] == ["cli.py", "core/routing.py"]
    assert delta["unchanged_scopes"] == ["core/reviewer.py"]
    assert delta["removed_scopes"] == ["old.py"]

    # Backwards-compatible legacy SHA-256 key for default artifact_kind="code"
    legacy_payload = json.dumps(
        {
            "base_revision": "46ae212",
            "diff_hash": "abc123",
            "scope": ["core/routing.py"],
            "policy_version": "4.5.0",
            "reviewer_model": "opencode/deepseek-v4.1-flash-free",
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    expected_legacy = hashlib.sha256(legacy_payload.encode("utf-8")).hexdigest()[:24]
    code_key = compute_review_cache_key("46ae212", "abc123", ["core/routing.py"], "4.5.0")
    plan_key = compute_review_cache_key("46ae212", "abc123", ["core/routing.py"], "4.5.0", artifact_kind="design_plan")
    assert code_key == expected_legacy
    assert plan_key != code_key

    rc = ReviewCache(tmp_path / "review_cache.json")
    rc.record(
        base_revision="46ae212",
        diff_hash="plan_h1",
        scope=["core/routing.py"],
        policy_version="4.5.0",
        verdict="PASS",
        findings_count=0,
        artifact_kind="design_plan",
    )
    assert rc.check_valid(
        base_revision="46ae212",
        diff_hash="plan_h1",
        scope=["core/routing.py"],
        policy_version="4.5.0",
        artifact_kind="design_plan",
    )["hit"] is True
    assert rc.check_valid(
        base_revision="46ae212",
        diff_hash="plan_h1",
        scope=["core/routing.py"],
        policy_version="4.5.0",
        artifact_kind="code",
    )["hit"] is False

    # Paid fallback remains strictly prohibited.
    with pytest.raises(ValueError, match="Paid fallback"):
        rc.record(
            base_revision="46ae212",
            diff_hash="plan_h2",
            scope=["cli.py"],
            policy_version="4.5.0",
            verdict="PASS",
            findings_count=0,
            artifact_kind="design_plan",
            paid_fallback_used=True,
        )

    # SupervisorReviewer wrapper passes artifact_kind through cleanly.
    rev = SupervisorReviewer(tmp_path / "metrics.json", KanbanStore(tmp_path / "kanban.json"))
    rev.record_review_cache(
        base_revision="46ae212",
        diff_hash="plan_h3",
        scope=["core/reviewer.py"],
        policy_version="4.5.0",
        verdict="PASS",
        findings_count=0,
        artifact_kind="design_plan",
    )
    assert rev.check_review_cache(
        base_revision="46ae212",
        diff_hash="plan_h3",
        scope=["core/reviewer.py"],
        policy_version="4.5.0",
        artifact_kind="design_plan",
    )["hit"] is True

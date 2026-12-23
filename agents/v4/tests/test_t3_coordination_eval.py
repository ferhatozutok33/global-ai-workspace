"""Offline T3 supervisor-worker coordination regression evals and diff-scoped test selector tests."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from core.coordination import (
    build_revision_handoff,
    evaluate_delegation_delivery,
    is_handoff_stale,
    select_diff_scoped_tests,
)

WT_ROOT = Path(__file__).resolve().parent.parent


def _base_contract() -> dict:
    return {
        "goal": "Harden routing gate",
        "base_rev": "ee34e99",
        "allowed_paths": ["core/routing.py", "tests/"],
        "require_evidence": True,
        "require_verification": True,
    }


def test_coordination_eval_accepts_verified_delivery():
    out = evaluate_delegation_delivery(
        _base_contract(),
        {
            "status": "PASS",
            "base_rev": "ee34e9965dec",
            "touched_files": ["core/routing.py", "tests/test_t3_coordination_eval.py"],
            "evidence_refs": ["core/routing.py:856", "pytest:8 passed"],
            "checks_run": ["pytest -p no:cacheprovider tests/test_t3_coordination_eval.py"],
            "open_blockers": [],
        },
        current_head_rev="ee34e99",
    )
    assert out["accepted"] is True
    assert out["verdict"] == "ACCEPTED"
    assert out["failure_codes"] == []


def test_coordination_eval_rejects_missing_evidence_and_unverified_pass():
    out = evaluate_delegation_delivery(
        _base_contract(),
        {
            "status": "PASS",
            "base_rev": "ee34e99",
            "touched_files": ["core/routing.py"],
            "evidence_refs": [],
            "checks_run": [],
        },
        current_head_rev="ee34e99",
    )
    assert out["accepted"] is False
    assert out["verdict"] == "REJECTED"
    assert "missing_evidence" in out["failure_codes"]
    assert "missing_verification" in out["failure_codes"]


def test_coordination_eval_rejects_stale_commit_scope_drift_and_contradiction():
    out = evaluate_delegation_delivery(
        _base_contract(),
        {
            "status": "PASS",
            "base_rev": "433f32b",
            "touched_files": ["core/routing.py", "cli.py"],
            "evidence_refs": ["core/routing.py:10"],
            "checks_run": ["pytest"],
            "open_blockers": ["unverified Windows service stop"],
        },
        current_head_rev="ee34e99",
    )
    assert out["accepted"] is False
    assert set(out["failure_codes"]) == {"stale_base_rev", "scope_drift", "contradictory_findings"}


def test_coordination_eval_separates_quota_and_timeout_without_retry_loop():
    for infra in ("quota_exhausted", "timeout", "permission_denied"):
        out = evaluate_delegation_delivery(
            _base_contract(),
            {"status": "BLOCKED", "infra_error": infra},
            current_head_rev="ee34e99",
        )
        assert out["accepted"] is False
        assert out["verdict"] == "INFRA_BLOCKED"
        assert out["retry_recommended"] is False
        assert out["infra_codes"] == [infra]
        assert out["failure_codes"] == []


def test_revision_handoff_detects_staleness():
    h = build_revision_handoff(
        head_rev="ee34e99",
        verified_checks=["pytest tests/test_fts5_context_pack_wiring.py: 3 passed"],
        open_blockers=["DeepSeek quota exhausted"],
        next_step="Run offline coordination evals",
        evidence_refs=["core/worker.py:514"],
    )
    assert is_handoff_stale(h, "ee34e9965dec") is False
    assert is_handoff_stale(h, "4345c3a") is True
    assert is_handoff_stale(h, "e") is True

    # Traversal and short-prefix SHA bypasses must fail closed
    trav = evaluate_delegation_delivery(
        _base_contract(),
        {
            "status": "PASS",
            "base_rev": "e",
            "touched_files": ["core/../cli.py", "../core/routing.py"],
            "evidence_refs": ["x"],
            "checks_run": ["pytest"],
        },
        current_head_rev="ee34e99",
    )
    assert trav["accepted"] is False
    assert {"stale_base_rev", "scope_drift"}.issubset(set(trav["failure_codes"]))


def test_diff_scoped_test_selector_picks_minimal_suite_and_fails_safe():
    # Targeted core module selects only related tests (far smaller than full suite)
    sel_mem = select_diff_scoped_tests(WT_ROOT, changed_files=["core/memory_index.py"])
    assert sel_mem["ok"] is True
    assert "tests/test_fts5_context_pack_wiring.py" in sel_mem["selected_tests"]
    assert sel_mem["selected_count"] < sel_mem["total_test_files"]
    assert sel_mem["fallback_full_suite"] is False

    # Critical security core always includes Stage 28.3/27/25/24 gates
    sel_rt = select_diff_scoped_tests(WT_ROOT, changed_files=["core/routing.py"])
    assert "tests/test_stage28_3_approval_closure.py" in sel_rt["selected_tests"]

    # Unknown / unmapped file triggers honest full-suite fallback (never silent 0 tests)
    unk_name = f"unmapped_{'z' * 8}_mod.py"
    sel_unk = select_diff_scoped_tests(WT_ROOT, changed_files=[unk_name])
    assert sel_unk["selected_tests"] == []
    assert sel_unk["fallback_full_suite"] is True


def test_cli_test_select_outputs_valid_json():
    proc = subprocess.run(
        [sys.executable, "-B", str(WT_ROOT / "cli.py"), "test-select", "--repo", str(WT_ROOT), "--files", "core/coordination.py"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert "tests/test_t3_coordination_eval.py" in data["selected_tests"]

"""E2E hardening tests for Faz 1 F2 (runtime enforcement) and F5 (ReviewCache attestation)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

V4_ROOT = Path(__file__).resolve().parent.parent
if str(V4_ROOT) not in sys.path:
    sys.path.insert(0, str(V4_ROOT))

from core.goal_loop import GoalContract, GoalRunner
from core.reviewer import ReviewCache, enforce_pre_execution_design_gate
from core.routing import AdaptiveRouter, SupervisorRouter
from core.worker import run_worker_task


class _FailIfCalledProvider:
    def chat(self, *args, **kwargs):
        raise AssertionError("Provider MUST NOT be called when design review gate blocks execution")


def _load_cfg() -> dict:
    return json.loads((V4_ROOT / "config" / "v4_config.json").read_text(encoding="utf-8"))


def _make_router(tmp_path: Path) -> AdaptiveRouter:
    sr = SupervisorRouter(tmp_path / "sup_state.json", _load_cfg(), t3_db_path=None)
    sr.set_supervisor("gemini-helium")
    return AdaptiveRouter(sr)


def _dummy_profile() -> dict:
    return {
        "name": "code_auditor",
        "role": "Read-only code audit",
        "allowed_tools": [],
        "forbidden_actions": ["write_files"],
    }


def _write_profile() -> dict:
    return {
        "name": "implementer",
        "role": "Write-capable worker for design-review gate pass tests",
        "allowed_tools": ["write_file"],
        "forbidden_actions": [],
    }


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "target.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "target.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def _record_valid_plan(
    rc: ReviewCache,
    *,
    base_rev: str = "865713d",
    plan_hash: str = "plan-hash-v1",
    scope: list[str] | None = None,
    policy_ver: str = "4.5.0",
    verdict: str = "PASS",
    provider: str = "opencode",
    variant: str = "high",
    session_id: str = "thread:ds-real-01",
    project_id: str = "",
    findings: list[dict] | None = None,
    expert_model: str = "",
    expert_session_id: str = "",
    expert_verified: bool = False,
) -> dict:
    return rc.record(
        base_revision=base_rev,
        diff_hash=plan_hash,
        scope=scope or ["core/routing.py"],
        policy_version=policy_ver,
        verdict=verdict,
        findings_count=len(findings or []),
        reviewer_model="opencode/deepseek-v4.1-flash-free",
        artifact_kind="design_plan",
        verified=True,
        provider=provider,
        variant=variant,
        review_session_id=session_id,
        project_id=project_id,
        findings=findings if findings is not None else [],
        expert_review_model=expert_model,
        expert_review_session_id=expert_session_id,
        expert_review_verified=expert_verified,
    )


def _ctx(
    *,
    complexity: str = "high",
    risk_level: str = "medium",
    architectural_change: bool = False,
    base_rev: str = "865713d",
    plan_hash: str = "plan-hash-v1",
    scope: list[str] | None = None,
    execution_scope: list[str] | None = None,
    policy_ver: str = "4.5.0",
    **extra,
) -> dict:
    sc = scope or ["core/routing.py"]
    return {
        "complexity": complexity,
        "risk_level": risk_level,
        "requires_write": True,
        "architectural_change": architectural_change,
        "attestation": {
            "base_revision": base_rev,
            "plan_hash": plan_hash,
            "scope": sc,
            "policy_version": policy_ver,
            **extra.pop("attestation_extra", {}),
        },
        "execution_scope": execution_scope or sc,
        **extra,
    }


def test_e2e_1_complex_task_requires_attestation_and_blocks_self_attestation(tmp_path: Path):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "review_cache.json")
    prov = _FailIfCalledProvider()

    # Caller claims findings=[], expert_review_done=True, deepseek_available=False WITHOUT ReviewCache entry -> MUST BLOCK.
    out = run_worker_task(
        cfg=_load_cfg(),
        profile=_dummy_profile(),
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Complex refactor",
        provider=prov,
        router=ar,
        review_cache=rc,
        trusted_project_id=tmp_path.name,
        design_review_context=_ctx(
            findings=[],
            deepseek_available=False,
            expert_review_done=True,
        ),
    )
    assert out["status"] == "BLOCKED"
    assert out["provider_called"] is False
    assert out["design_review_gate"]["status"] == "INVALID_OR_MISSING_ATTESTATION"
    assert out["design_review_gate"]["paid_fallback_used"] is False


def test_e2e_2_simple_task_skips_review_without_overhead(tmp_path: Path, monkeypatch):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "review_cache.json")
    monkeypatch.setattr("core.worker.check_resources", lambda *a, **kw: {"ok": False, "reasons": ["past_gate"]})

    out = run_worker_task(
        cfg=_load_cfg(),
        profile=_dummy_profile(),
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Simple read-only check",
        router=ar,
        review_cache=rc,
        design_review_context={"complexity": "low", "risk_level": "low", "requires_write": False},
    )
    assert out["escalation_reason"] == "resource_guard:past_gate"


def test_e2e_3_deepseek_unavailable_attested_skips_safely_no_paid_fallback(tmp_path: Path, monkeypatch):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "review_cache.json")
    _record_valid_plan(rc, project_id=tmp_path.name, verdict="SKIPPED_FREE_UNAVAILABLE", provider="", variant="", session_id="")
    monkeypatch.setattr("core.worker.check_resources", lambda *a, **kw: {"ok": False, "reasons": ["past_gate"]})

    dr_check = enforce_pre_execution_design_gate(ar, _ctx(), review_cache=rc, trusted_project_id=tmp_path.name)
    assert dr_check["allowed"] is True
    assert dr_check["gate"]["status"] == "SKIPPED_FREE_UNAVAILABLE"
    assert dr_check["gate"]["review_executed"] is False
    assert dr_check["gate"]["paid_fallback_used"] is False

    # Worker passes the gate cleanly without paid fallback.
    out = run_worker_task(
        cfg=_load_cfg(),
        profile=_write_profile(),
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Complex task while free DeepSeek unavailable",
        router=ar,
        review_cache=rc,
        trusted_project_id=tmp_path.name,
        design_review_context=_ctx(),
    )
    assert out["escalation_reason"] == "resource_guard:past_gate"


def test_e2e_4_forged_review_evidence_is_blocked(tmp_path: Path):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "review_cache.json")

    # Missing review_session_id -> forged
    _record_valid_plan(rc, plan_hash="forged-no-sid", project_id=tmp_path.name, session_id="")
    out1 = enforce_pre_execution_design_gate(ar, _ctx(plan_hash="forged-no-sid"), review_cache=rc, trusted_project_id=tmp_path.name)
    assert out1["allowed"] is False
    assert out1["gate"]["status"] == "FORGED_REVIEW_ATTESTATION"

    # Wrong variant ("low" instead of "high") -> forged
    _record_valid_plan(rc, plan_hash="forged-variant", project_id=tmp_path.name, variant="low")
    out2 = enforce_pre_execution_design_gate(ar, _ctx(plan_hash="forged-variant"), review_cache=rc, trusted_project_id=tmp_path.name)
    assert out2["allowed"] is False
    assert out2["gate"]["status"] == "FORGED_REVIEW_ATTESTATION"

    # Wrong provider -> forged
    _record_valid_plan(rc, plan_hash="forged-provider", project_id=tmp_path.name, provider="paid-proxy")
    out3 = enforce_pre_execution_design_gate(ar, _ctx(plan_hash="forged-provider"), review_cache=rc, trusted_project_id=tmp_path.name)
    assert out3["allowed"] is False
    assert out3["gate"]["status"] == "FORGED_REVIEW_ATTESTATION"


def test_e2e_5_stale_review_evidence_is_blocked(tmp_path: Path):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "review_cache.json")
    _record_valid_plan(rc, base_rev="old-sha", plan_hash="plan-v1", project_id=tmp_path.name, policy_ver="4.4.0")

    # Different base_revision -> missing/stale
    out_rev = enforce_pre_execution_design_gate(
        ar,
        _ctx(base_rev="865713d", plan_hash="plan-v1", policy_ver="4.4.0"),
        review_cache=rc,
        trusted_project_id=tmp_path.name,
        trusted_policy_version="4.4.0",
    )
    assert out_rev["allowed"] is False
    assert out_rev["gate"]["status"] == "INVALID_OR_MISSING_ATTESTATION"

    # Different policy_version -> missing/stale
    out_pol = enforce_pre_execution_design_gate(
        ar,
        _ctx(base_rev="old-sha", plan_hash="plan-v1", policy_ver="4.5.0"),
        review_cache=rc,
        trusted_project_id=tmp_path.name,
        trusted_policy_version="4.5.0",
    )
    assert out_pol["allowed"] is False
    assert out_pol["gate"]["status"] == "INVALID_OR_MISSING_ATTESTATION"


def test_e2e_6_plan_change_invalidates_old_review(tmp_path: Path):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "review_cache.json")
    _record_valid_plan(rc, plan_hash="plan-hash-v1")

    out = enforce_pre_execution_design_gate(
        ar,
        _ctx(
            previous_plan_scopes={"core/routing.py": "h1"},
            current_plan_scopes={"core/routing.py": "h2-changed"},
        ),
        review_cache=rc,
    )
    assert out["allowed"] is False
    assert out["gate"]["status"] == "STALE_REVIEW_ATTESTATION"
    assert out["scope_delta"]["affected_scopes"] == ["core/routing.py"]


def test_e2e_7_critical_task_blocks_until_attested_expert_review(tmp_path: Path):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "review_cache.json")
    _record_valid_plan(rc, plan_hash="crit-v1", project_id=tmp_path.name, expert_verified=False)

    # Even if caller lies expert_review_done=True, ReviewCache lacks expert attestation -> BLOCKED.
    blocked = enforce_pre_execution_design_gate(
        ar,
        _ctx(complexity="high", risk_level="critical", architectural_change=True, plan_hash="crit-v1", expert_review_done=True),
        review_cache=rc,
        trusted_project_id=tmp_path.name,
    )
    assert blocked["allowed"] is False
    assert blocked["gate"]["status"] == "EXPERT_REVIEW_REQUIRED"

    # Record valid expert attestation alongside DeepSeek -> ALLOWED.
    _record_valid_plan(
        rc,
        plan_hash="crit-v1",
        project_id=tmp_path.name,
        expert_model="gemini-4-neon",
        expert_session_id="thread:neon-expert-01",
        expert_verified=True,
    )
    allowed = enforce_pre_execution_design_gate(
        ar,
        _ctx(complexity="high", risk_level="critical", architectural_change=True, plan_hash="crit-v1"),
        review_cache=rc,
        trusted_project_id=tmp_path.name,
    )
    assert allowed["allowed"] is True
    assert allowed["gate"]["status"] == "READY_FOR_IMPLEMENTATION"
    assert allowed["gate"]["review_executed"] is True


def test_e2e_8_attested_review_allows_only_covered_scope_and_blocks_deep_goal_bypass(tmp_path: Path):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "review_cache.json")
    _record_valid_plan(rc, plan_hash="scope-v1", project_id=tmp_path.name, scope=["core/routing.py"])

    # Covered scope -> ALLOWED
    ok_scope = enforce_pre_execution_design_gate(
        ar,
        _ctx(plan_hash="scope-v1", scope=["core/routing.py"], execution_scope=["core/routing.py"]),
        review_cache=rc,
        trusted_project_id=tmp_path.name,
    )
    assert ok_scope["allowed"] is True

    # Out-of-scope execution -> BLOCKED
    bad_scope = enforce_pre_execution_design_gate(
        ar,
        _ctx(plan_hash="scope-v1", scope=["core/routing.py"], execution_scope=["core/routing.py", "core/scheduler.py"]),
        review_cache=rc,
        trusted_project_id=tmp_path.name,
    )
    assert bad_scope["allowed"] is False
    assert bad_scope["gate"]["status"] == "OUT_OF_SCOPE_ATTESTATION"

    # F2: DEEP GoalRunner with design_review_context=None MUST NOT silently bypass!
    v4_root = tmp_path / "v4"
    v4_root.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    gr = GoalRunner(v4_root, _load_cfg())
    contract = GoalContract(
        goal_id="g-deep-bypass",
        mode="DEEP",
        objective="Deep architectural change",
        scope="target.py",
        reference_inputs=[],
        functional_requirements=["harden"],
        acceptance_criteria={"score": 1.0},
        hard_constraints=[],
        quality_metrics=["score"],
        baseline={"score": 0.0},
        evaluation_method="pytest",
        allowed_tools=["pytest"],
        allowed_files=["target.py"],
        time_budget_sec=30,
        iteration_budget=2,
        call_budget=4,
    )
    called = {"eval": 0}

    def eval_fn(*args, **kwargs):
        called["eval"] += 1
        return {"score": 1.0, "passed": True, "failed_criteria": []}

    blocked_deep = gr.run_goal(contract, repo, eval_fn, lambda *a, **kw: {"ok": True})
    assert blocked_deep["status"] == "BLOCKED"
    assert blocked_deep["reason"] == "design_review_gate_blocked"
    assert called["eval"] == 0

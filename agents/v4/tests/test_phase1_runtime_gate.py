"""Runtime integration tests for Faz 1 Pre-code Design Review gate (F5 attestation contract)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

V4_ROOT = Path(__file__).resolve().parent.parent
if str(V4_ROOT) not in sys.path:
    sys.path.insert(0, str(V4_ROOT))

from core.goal_loop import GoalContract, GoalRunner
from core.reviewer import ReviewCache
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


def _record_attested(
    rc: ReviewCache,
    *,
    base_rev: str = "36be33b",
    plan_hash: str = "p1",
    scope: list[str] | None = None,
    policy_ver: str = "4.5.0",
    verdict: str = "PASS",
    findings: list[dict] | None = None,
    session_id: str = "thread:ds-live-01",
    provider: str = "opencode",
    variant: str = "high",
    project_id: str = "",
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
        findings=findings,
        project_id=project_id,
        expert_review_model=expert_model,
        expert_review_session_id=expert_session_id,
        expert_review_verified=expert_verified,
    )


def _ctx(
    *,
    complexity: str = "high",
    risk_level: str = "medium",
    requires_write: bool = True,
    architectural_change: bool = False,
    base_rev: str = "36be33b",
    plan_hash: str = "p1",
    scope: list[str] | None = None,
    policy_ver: str = "4.5.0",
    **extra,
) -> dict:
    sc = scope or ["core/routing.py"]
    return {
        "complexity": complexity,
        "risk_level": risk_level,
        "requires_write": requires_write,
        "architectural_change": architectural_change,
        "attestation": {
            "base_revision": base_rev,
            "plan_hash": plan_hash,
            "scope": sc,
            "policy_version": policy_ver,
        },
        "execution_scope": sc,
        **extra,
    }


def test_worker_blocked_on_pending_high_and_confirmed_blocking(tmp_path: Path):
    cfg = _load_cfg()
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "review_cache.json")
    prov = _FailIfCalledProvider()

    _record_attested(rc, plan_hash="p-pending", project_id=tmp_path.name, findings=[{"severity": "HIGH", "verified_status": "pending"}])
    out_pending = run_worker_task(
        cfg=cfg,
        profile=_dummy_profile(),
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Refactor routing",
        provider=prov,
        router=ar,
        review_cache=rc,
        trusted_project_id=tmp_path.name,
        design_review_context=_ctx(plan_hash="p-pending"),
    )
    assert out_pending["status"] == "BLOCKED"
    assert out_pending["provider_called"] is False
    assert out_pending["escalation_reason"] == "design_review_gate:NEEDS_SUPERVISOR_VERIFICATION"

    _record_attested(rc, plan_hash="p-blocking", project_id=tmp_path.name, findings=[{"severity": "BLOCKING", "verified_status": "confirmed"}])
    out_blocking = run_worker_task(
        cfg=cfg,
        profile=_dummy_profile(),
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Refactor routing",
        provider=prov,
        router=ar,
        review_cache=rc,
        trusted_project_id=tmp_path.name,
        design_review_context=_ctx(plan_hash="p-blocking", risk_level="high"),
    )
    assert out_blocking["status"] == "BLOCKED"
    assert out_blocking["provider_called"] is False
    assert out_blocking["escalation_reason"] == "design_review_gate:PLAN_REVISION_REQUIRED"


def test_worker_allows_simple_task_and_verified_false_positive(tmp_path: Path, monkeypatch):
    cfg = _load_cfg()
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "review_cache.json")
    monkeypatch.setattr("core.worker.check_resources", lambda *a, **kw: {"ok": False, "reasons": ["stopped_after_gate"]})

    simple = run_worker_task(
        cfg=cfg,
        profile=_dummy_profile(),
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Small typo check",
        router=ar,
        review_cache=rc,
        design_review_context={"complexity": "low", "risk_level": "low", "requires_write": False},
    )
    assert simple["escalation_reason"] == "resource_guard:stopped_after_gate"

    _record_attested(rc, plan_hash="p-fp", project_id=tmp_path.name, findings=[{"severity": "HIGH", "verified_status": "false_positive"}])
    fp_ok = run_worker_task(
        cfg=cfg,
        profile=_write_profile(),
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Complex change with verified FP",
        router=ar,
        review_cache=rc,
        trusted_project_id=tmp_path.name,
        design_review_context=_ctx(plan_hash="p-fp"),
    )
    assert fp_ok["escalation_reason"] == "resource_guard:stopped_after_gate"


def test_goal_runner_blocks_before_evaluate_or_improve_and_tracks_delta(tmp_path: Path):
    cfg = _load_cfg()
    v4_root = tmp_path / "v4"
    v4_root.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    rc = ReviewCache(v4_root / "state" / "review_cache.json")
    gr = GoalRunner(v4_root, cfg)

    contract = GoalContract(
        goal_id="g-dr-1",
        mode="FAST",
        objective="Test design review gate",
        scope="target.py",
        reference_inputs=[],
        functional_requirements=["gate"],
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

    called = {"eval": 0, "improve": 0}

    def eval_fn(*args, **kwargs):
        called["eval"] += 1
        return {"score": 1.0, "passed": True, "failed_criteria": []}

    def improve_fn(*args, **kwargs):
        called["improve"] += 1
        return {"ok": True}

    repo_head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    # Critical architectural task with attested DeepSeek skip but NO expert review -> BLOCKED.
    _record_attested(
        rc,
        base_rev=repo_head,
        plan_hash="p-crit-skip",
        scope=["target.py"],
        project_id=repo.name,
        verdict="SKIPPED_FREE_UNAVAILABLE",
        provider="",
        variant="",
        session_id="",
    )
    blocked = gr.run_goal(
        contract,
        repo,
        eval_fn,
        improve_fn,
        review_cache=rc,
        trusted_project_id=repo.name,
        design_review_context=_ctx(
            base_rev=repo_head,
            plan_hash="p-crit-skip",
            scope=["target.py"],
            complexity="high",
            risk_level="critical",
            architectural_change=True,
        ),
    )
    assert blocked["status"] == "BLOCKED"
    assert blocked["reason"] == "design_review_gate_blocked"
    assert blocked["design_review_gate"]["status"] == "EXPERT_REVIEW_REQUIRED"
    assert blocked["design_review_gate"]["paid_fallback_used"] is False
    assert called == {"eval": 0, "improve": 0}

    # Non-critical complex task with attested SKIPPED_FREE_UNAVAILABLE skips explicitly without paid fallback.
    _record_attested(
        rc,
        base_rev=repo_head,
        plan_hash="p-norm-skip",
        scope=["target.py"],
        project_id=repo.name,
        verdict="SKIPPED_FREE_UNAVAILABLE",
        provider="",
        variant="",
        session_id="",
    )
    allowed = gr.run_goal(
        contract,
        repo,
        eval_fn,
        improve_fn,
        review_cache=rc,
        trusted_project_id=repo.name,
        design_review_context=_ctx(
            base_rev=repo_head,
            plan_hash="p-norm-skip",
            scope=["target.py"],
            complexity="high",
            risk_level="medium",
            architectural_change=False,
            previous_plan_scopes={"a.py": "1", "b.py": "2"},
            current_plan_scopes={"a.py": "1", "b.py": "2"},
        ),
    )
    assert allowed["design_review_gate"]["status"] == "SKIPPED_FREE_UNAVAILABLE"
    assert allowed["design_review_gate"]["review_executed"] is False
    assert allowed["design_review_gate"]["paid_fallback_used"] is False
    assert called["eval"] == 1


def test_cross_project_and_non_independent_expert_session_blocked(tmp_path: Path):
    cfg = _load_cfg()
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "review_cache.json")
    prov = _FailIfCalledProvider()

    # Cross-project attestation (recorded for METURad, executed for tmp_path.name) -> BLOCKED.
    _record_attested(rc, plan_hash="p-cross", project_id="METURad", findings=[])
    cross = run_worker_task(
        cfg=cfg,
        profile=_dummy_profile(),
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Cross project reuse attempt",
        provider=prov,
        router=ar,
        review_cache=rc,
        trusted_project_id=tmp_path.name,
        design_review_context=_ctx(plan_hash="p-cross"),
    )
    assert cross["status"] == "BLOCKED"
    assert cross["provider_called"] is False
    # Project ID is part of the design_plan cache key, so a foreign project's entry misses cleanly.
    assert cross["design_review_gate"]["status"] in {"INVALID_OR_MISSING_ATTESTATION", "CROSS_PROJECT_ATTESTATION"}

    # Expert reviewer sharing DeepSeek session ID -> NOT independent -> BLOCKED.
    _record_attested(
        rc,
        plan_hash="p-same-sid",
        project_id=tmp_path.name,
        session_id="thread:same-01",
        expert_model="gemini-4-neon",
        expert_session_id="thread:same-01",
        expert_verified=True,
        findings=[],
    )
    same_sid = run_worker_task(
        cfg=cfg,
        profile=_dummy_profile(),
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Non-independent expert session",
        provider=prov,
        router=ar,
        review_cache=rc,
        trusted_project_id=tmp_path.name,
        design_review_context=_ctx(
            plan_hash="p-same-sid",
            complexity="high",
            risk_level="critical",
            architectural_change=True,
        ),
    )
    assert same_sid["status"] == "BLOCKED"
    assert same_sid["design_review_gate"]["status"] == "FORGED_REVIEW_ATTESTATION"


def test_f1_f3_f4_f6_f7_f8_f10_regressions_under_f5(tmp_path: Path):
    cfg = _load_cfg()
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "review_cache.json")
    prov = _FailIfCalledProvider()

    # F1: Recorded entry with findings=None (never executed) -> NEEDS_DESIGN_REVIEW.
    _record_attested(rc, plan_hash="p-none", project_id=tmp_path.name, verdict="REVIEWED", findings=None)
    missing_findings = run_worker_task(
        cfg=cfg,
        profile=_dummy_profile(),
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="High complexity without findings",
        provider=prov,
        router=ar,
        review_cache=rc,
        trusted_project_id=tmp_path.name,
        design_review_context=_ctx(plan_hash="p-none"),
    )
    assert missing_findings["status"] == "BLOCKED"
    assert missing_findings["design_review_gate"]["status"] in {"NEEDS_DESIGN_REVIEW", "REVIEW_VERDICT_REJECTED"}
    assert missing_findings["design_review_gate"]["review_executed"] is False

    # F2 partial: Explicit empty dict {} MUST NOT silently skip.
    empty_ctx = run_worker_task(
        cfg=cfg,
        profile=_dummy_profile(),
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Empty context",
        provider=prov,
        router=ar,
        review_cache=rc,
        design_review_context={},
    )
    assert empty_ctx["status"] == "BLOCKED"
    assert empty_ctx["design_review_gate"]["status"] == "INVALID_DESIGN_REVIEW_CONTEXT"

    # F3: Even if gemini_active=False is passed directly with active_sup="gemini-4-neon", Codex is forbidden.
    dr_f3 = ar.plan_design_review(
        complexity="high",
        risk_level="critical",
        requires_write=True,
        architectural_change=True,
        active_sup="gemini-4-neon",
        gemini_active=False,
    )
    assert dr_f3["expert_reviewer"] == "gemini-4-neon"

    # F4: deterministic_capable=True MUST NOT override architectural_change=True.
    dr_f4 = ar.route_step(
        task_category="migration",
        complexity="high",
        risk_level="medium",
        deterministic_capable=True,
        architectural_change=True,
        check_local_resources=False,
    )["design_review"]
    assert dr_f4["required"] is True

    # F6: Invalid severity returns structured BLOCKED INVALID_FINDINGS instead of crashing.
    _record_attested(rc, plan_hash="p-bad-sev", project_id=tmp_path.name, findings=[{"severity": "CRITICAL", "verified_status": "confirmed"}])
    bad_sev = run_worker_task(
        cfg=cfg,
        profile=_dummy_profile(),
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Bad severity schema",
        provider=prov,
        router=ar,
        review_cache=rc,
        trusted_project_id=tmp_path.name,
        design_review_context=_ctx(plan_hash="p-bad-sev"),
    )
    assert bad_sev["status"] == "BLOCKED"
    assert bad_sev["design_review_gate"]["status"] == "INVALID_FINDINGS"

    # F7: PowerShell 5.1 UTF-8 BOM file works cleanly, and no-args gate fails closed (exit 2).
    bom_file = tmp_path / "bom_findings.json"
    bom_file.write_bytes(b"\xef\xbb\xbf" + json.dumps([{"severity": "LOW", "verified_status": "confirmed"}]).encode("utf-8"))
    r_bom = subprocess.run(
        [sys.executable, str(V4_ROOT / "cli.py"), "design-review", "--action", "gate", "--findings-file", str(bom_file)],
        capture_output=True,
        text=True,
    )
    assert r_bom.returncode == 0
    assert json.loads(r_bom.stdout)["review_executed"] is True

    r_noargs = subprocess.run(
        [sys.executable, str(V4_ROOT / "cli.py"), "design-review", "--action", "gate"],
        capture_output=True,
        text=True,
    )
    assert r_noargs.returncode == 2
    assert json.loads(r_noargs.stdout)["status"] == "NEEDS_DESIGN_REVIEW"

    # F8: route_step blocked returns still include design_review key.
    blocked_route = ar.route_step(explicit_user_model="qwen3.5:4b-q4_K_M", requires_write=True, check_local_resources=False)
    blocked_vis = ar.route_step(complexity="high", risk_level="high", requires_vision=True, check_local_resources=False)
    assert "design_review" in blocked_route
    assert "design_review" in blocked_vis


def test_fail_open_findings_none_missing_and_malformed_blocked(tmp_path: Path, monkeypatch):
    """Regression: findings=None/missing/malformed MUST NOT be coerced to [] and accepted."""
    cfg = _load_cfg()
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "review_cache.json")
    prov = _FailIfCalledProvider()
    proj_id = tmp_path.name
    cache_file = tmp_path / "review_cache.json"

    def _run(plan_hash: str) -> dict:
        return run_worker_task(
            cfg=cfg,
            profile=_dummy_profile(),
            project_root=tmp_path,
            reports_dir=tmp_path / "reports",
            task_prompt="Complex task with invalid review evidence",
            provider=prov,
            router=ar,
            review_cache=rc,
            trusted_project_id=proj_id,
            design_review_context=_ctx(plan_hash=plan_hash),
        )

    def _mutate_entry(key: str, value: object) -> None:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        data["entries"][key]["findings"] = value
        cache_file.write_text(json.dumps(data), encoding="utf-8")

    # 1) Missing findings key on an accepted verdict -> BLOCKED.
    rec_missing = _record_attested(rc, plan_hash="p-missing", project_id=proj_id, verdict="PASS")
    assert "findings" not in rec_missing["entry"]
    out_missing = _run("p-missing")
    assert out_missing["status"] == "BLOCKED"
    assert out_missing["provider_called"] is False
    assert out_missing["design_review_gate"]["status"] == "NEEDS_DESIGN_REVIEW"
    assert out_missing["design_review_gate"]["review_executed"] is False

    # 2) Explicit findings=None on an accepted verdict -> BLOCKED (the reported fail-open).
    rec_null = _record_attested(rc, plan_hash="p-null", project_id=proj_id, verdict="PASS")
    _mutate_entry(rec_null["key"], None)
    out_null = _run("p-null")
    assert out_null["status"] == "BLOCKED"
    assert out_null["provider_called"] is False
    assert out_null["design_review_gate"]["status"] == "NEEDS_DESIGN_REVIEW"
    assert out_null["design_review_gate"]["review_executed"] is False

    # 3) Malformed findings (non-list) -> BLOCKED as INVALID_FINDINGS.
    rec_bad = _record_attested(rc, plan_hash="p-malformed", project_id=proj_id, verdict="PASS")
    _mutate_entry(rec_bad["key"], {"not": "a list"})
    out_bad = _run("p-malformed")
    assert out_bad["status"] == "BLOCKED"
    assert out_bad["provider_called"] is False
    assert out_bad["design_review_gate"]["status"] == "INVALID_FINDINGS"

    # 4) Verified empty findings list WITH valid attestation -> allowed (policy conditions met).
    monkeypatch.setattr("core.worker.check_resources", lambda *a, **kw: {"ok": False, "reasons": ["stopped_after_gate"]})
    _record_attested(rc, plan_hash="p-empty", project_id=proj_id, verdict="PASS", findings=[])
    out_empty = run_worker_task(
        cfg=cfg,
        profile=_write_profile(),
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Complex task with verified empty findings",
        provider=prov,
        router=ar,
        review_cache=rc,
        trusted_project_id=proj_id,
        design_review_context=_ctx(plan_hash="p-empty"),
    )
    assert out_empty["escalation_reason"] == "resource_guard:stopped_after_gate"

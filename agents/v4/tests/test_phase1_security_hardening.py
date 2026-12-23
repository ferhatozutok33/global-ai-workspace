"""Adversarial regression tests closing all 12 DeepSeek findings on feat/phase1-design-review-harden."""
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
        raise AssertionError("Provider MUST NOT be called on blocked task")


def _load_cfg() -> dict:
    return json.loads((V4_ROOT / "config" / "v4_config.json").read_text(encoding="utf-8"))


def _make_router(tmp_path: Path) -> AdaptiveRouter:
    sr = SupervisorRouter(tmp_path / "sup_state.json", _load_cfg(), t3_db_path=None)
    sr.set_supervisor("gemini-helium")
    return AdaptiveRouter(sr)


def _init_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "target.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "target.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _record(
    rc: ReviewCache,
    *,
    base_rev: str = "273d4ef",
    plan_hash: str = "ph1",
    scope: str | list[str] = ("a.py",),
    policy_ver: str = "4.5.0",
    verdict: str = "PASS",
    provider: str = "opencode",
    variant: str = "high",
    session_id: str = "thread:ds-sec-01",
    project_id: str = "proj-alpha",
    findings: list[dict] | None = None,
) -> dict:
    sc = list(scope) if isinstance(scope, tuple) else scope
    return rc.record(
        base_revision=base_rev,
        diff_hash=plan_hash,
        scope=sc,
        policy_version=policy_ver,
        verdict=verdict,
        findings_count=len(findings or []),
        reviewer_model="opencode/deepseek-v4.1-flash-free",
        artifact_kind="design_plan",
        verified=True,
        provider=provider,
        variant=variant,
        review_session_id=session_id,
        findings=findings if findings is not None else [],
        project_id=project_id,
    )


def test_finding_1_caller_cannot_redirect_review_cache_path(tmp_path: Path):
    ar = _make_router(tmp_path)
    evil_cache = ReviewCache(tmp_path / "evil_review_cache.json")
    real_cache = ReviewCache(tmp_path / "real_review_cache.json")
    _record(evil_cache, plan_hash="evil-plan")

    # Even with a valid entry in evil_cache, passing review_cache_path in ctx is IGNORED.
    out = enforce_pre_execution_design_gate(
        ar,
        {
            "complexity": "high",
            "risk_level": "medium",
            "requires_write": True,
            "review_cache_path": str(evil_cache.cache_path),
            "scope": ["a.py"],
            "attestation": {"base_revision": "273d4ef", "plan_hash": "evil-plan", "policy_version": "4.5.0", "scope": ["a.py"]},
        },
        review_cache=real_cache,
        trusted_project_id="proj-alpha",
    )
    assert out["allowed"] is False
    assert out["gate"]["status"] == "INVALID_OR_MISSING_ATTESTATION"

    # With review_cache=None, ctx["review_cache_path"] must STILL be rejected fail-closed.
    out_none = enforce_pre_execution_design_gate(
        ar,
        {
            "complexity": "high",
            "risk_level": "medium",
            "requires_write": True,
            "review_cache_path": str(evil_cache.cache_path),
            "scope": ["a.py"],
            "attestation": {"base_revision": "273d4ef", "plan_hash": "evil-plan", "policy_version": "4.5.0", "scope": ["a.py"]},
        },
        review_cache=None,
        trusted_project_id="proj-alpha",
    )
    assert out_none["allowed"] is False


def test_finding_2_caller_cannot_spoof_paid_provider(tmp_path: Path):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "rc.json")
    _record(rc, plan_hash="paid-spoof", provider="paid-proxy")

    out = enforce_pre_execution_design_gate(
        ar,
        {
            "complexity": "high",
            "risk_level": "medium",
            "requires_write": True,
            "scope": ["a.py"],
            "attestation": {
                "base_revision": "273d4ef",
                "plan_hash": "paid-spoof",
                "policy_version": "4.5.0",
                "scope": ["a.py"],
                "provider": "paid-proxy",  # attempted override
            },
        },
        review_cache=rc,
        trusted_project_id="proj-alpha",
    )
    assert out["allowed"] is False
    assert out["gate"]["status"] == "FORGED_REVIEW_ATTESTATION"


def test_finding_3_attestation_scope_cannot_narrow_execution_scope(tmp_path: Path):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "rc.json")
    _record(rc, plan_hash="narrow", scope=["a.py"])

    out = enforce_pre_execution_design_gate(
        ar,
        {
            "complexity": "high",
            "risk_level": "medium",
            "requires_write": True,
            "scope": ["a.py", "b.py"],
            "attestation": {"base_revision": "273d4ef", "plan_hash": "narrow", "policy_version": "4.5.0", "scope": ["a.py"]},
        },
        review_cache=rc,
        trusted_project_id="proj-alpha",
    )
    assert out["allowed"] is False
    assert out["gate"]["status"] == "OUT_OF_SCOPE_ATTESTATION"


def test_finding_4_covers_revised_plan_bypass_removed(tmp_path: Path):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "rc.json")
    _record(rc, plan_hash="rev-bypass")

    out = enforce_pre_execution_design_gate(
        ar,
        {
            "complexity": "high",
            "risk_level": "medium",
            "requires_write": True,
            "scope": ["a.py"],
            "previous_plan_scopes": {"a.py": "1"},
            "current_plan_scopes": {"a.py": "2"},
            "attestation": {
                "base_revision": "273d4ef",
                "plan_hash": "rev-bypass",
                "policy_version": "4.5.0",
                "scope": ["a.py"],
                "covers_revised_plan": True,
            },
        },
        review_cache=rc,
        trusted_project_id="proj-alpha",
    )
    assert out["allowed"] is False
    assert out["gate"]["status"] == "STALE_REVIEW_ATTESTATION"


def test_finding_5_trusted_project_id_required_and_cannot_be_overridden(tmp_path: Path):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "rc.json")
    _record(rc, plan_hash="pid-test", project_id="proj-beta")

    # Missing trusted_project_id -> fail-closed
    out_missing = enforce_pre_execution_design_gate(
        ar,
        {
            "complexity": "high",
            "risk_level": "medium",
            "requires_write": True,
            "scope": ["a.py"],
            "attestation": {"base_revision": "273d4ef", "plan_hash": "pid-test", "policy_version": "4.5.0", "scope": ["a.py"], "project_id": "proj-beta"},
        },
        review_cache=rc,
        trusted_project_id=None,
    )
    assert out_missing["allowed"] is False
    assert out_missing["gate"]["status"] == "CROSS_PROJECT_ATTESTATION"

    # Override attempt proj-beta against trusted proj-alpha -> fail-closed
    out_override = enforce_pre_execution_design_gate(
        ar,
        {
            "complexity": "high",
            "risk_level": "medium",
            "requires_write": True,
            "scope": ["a.py"],
            "attestation": {"base_revision": "273d4ef", "plan_hash": "pid-test", "policy_version": "4.5.0", "scope": ["a.py"], "project_id": "proj-beta"},
        },
        review_cache=rc,
        trusted_project_id="proj-alpha",
    )
    assert out_override["allowed"] is False
    assert out_override["gate"]["status"] == "CROSS_PROJECT_ATTESTATION"


def test_finding_6_rejected_and_unknown_verdicts_blocked(tmp_path: Path):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "rc.json")
    for bad_verdict in ("REJECTED", "FAIL", "REVIEWED", ""):
        ph = f"v-{bad_verdict or 'empty'}"
        _record(rc, plan_hash=ph, verdict=bad_verdict, findings=[])
        out = enforce_pre_execution_design_gate(
            ar,
            {
                "complexity": "high",
                "risk_level": "medium",
                "requires_write": True,
                "scope": ["a.py"],
                "attestation": {"base_revision": "273d4ef", "plan_hash": ph, "policy_version": "4.5.0", "scope": ["a.py"]},
            },
            review_cache=rc,
            trusted_project_id="proj-alpha",
        )
        assert out["allowed"] is False
        assert out["gate"]["status"] == "REVIEW_VERDICT_REJECTED"


def test_finding_7_stale_freshness_tuple_cannot_override_trusted_runtime(tmp_path: Path):
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "rc.json")
    _record(rc, base_rev="old-rev", plan_hash="ph1", policy_ver="4.4.0")

    out = enforce_pre_execution_design_gate(
        ar,
        {
            "complexity": "high",
            "risk_level": "medium",
            "requires_write": True,
            "scope": ["a.py"],
            "attestation": {"base_revision": "old-rev", "plan_hash": "ph1", "policy_version": "4.4.0", "scope": ["a.py"]},
        },
        review_cache=rc,
        trusted_project_id="proj-alpha",
        trusted_base_revision="new-rev",
        trusted_policy_version="4.5.0",
    )
    assert out["allowed"] is False
    assert out["gate"]["status"] == "STALE_REVIEW_ATTESTATION"


def test_finding_8_deep_goal_floor_cannot_be_downgraded(tmp_path: Path):
    cfg = _load_cfg()
    v4_root = tmp_path / "v4"
    v4_root.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    gr = GoalRunner(v4_root, cfg)
    contract = GoalContract(
        goal_id="g-deep-downgrade",
        mode="DEEP",
        objective="Deep task",
        scope="target.py",
        reference_inputs=[],
        functional_requirements=["sec"],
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
    out = gr.run_goal(
        contract,
        repo,
        lambda *a, **kw: (called.__setitem__("eval", 1) or {"score": 1.0, "passed": True}),
        lambda *a, **kw: {"ok": True},
        design_review_context={"complexity": "low", "risk_level": "low", "architectural_change": False, "requires_write": False},
    )
    assert out["status"] == "BLOCKED"
    assert out["design_review"]["expert_review_required"] is True
    assert called["eval"] == 0


def test_finding_11_direct_worker_call_without_context_enforces_profile_floor(tmp_path: Path, monkeypatch):
    cfg = _load_cfg()
    ar = _make_router(tmp_path)
    rc = ReviewCache(tmp_path / "rc.json")
    prov = _FailIfCalledProvider()

    # Read-only profile with no context -> allowed past gate (reaches check_resources).
    monkeypatch.setattr("core.worker.check_resources", lambda *a, **kw: {"ok": False, "reasons": ["past_gate"]})
    ro_out = run_worker_task(
        cfg=cfg,
        profile={"name": "code_auditor", "role": "RO", "allowed_tools": [], "forbidden_actions": ["write_files"]},
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Audit only",
        provider=prov,
        router=ar,
        review_cache=rc,
    )
    assert ro_out["escalation_reason"] == "resource_guard:past_gate"

    # Write-capable profile with architectural_change=True and no attestation -> BLOCKED.
    wr_out = run_worker_task(
        cfg=cfg,
        profile={"name": "builder", "role": "Write", "allowed_tools": [], "forbidden_actions": []},
        project_root=tmp_path,
        reports_dir=tmp_path / "reports",
        task_prompt="Write change",
        provider=prov,
        router=ar,
        review_cache=rc,
        design_review_context={"complexity": "low", "risk_level": "low", "requires_write": False, "architectural_change": True},
    )
    assert wr_out["status"] == "BLOCKED"
    assert wr_out["provider_called"] is False


def test_finding_12_scope_normalization_consistent_between_record_and_verify(tmp_path: Path):
    rc = ReviewCache(tmp_path / "rc.json")
    # Record with messy duplicates, whitespace, backslashes
    _record(rc, plan_hash="norm-1", scope=[" b\\file.py ", "a.py", "a.py", ""], project_id="proj-alpha")

    res = rc.verify_design_plan_attestation(
        base_revision="273d4ef",
        plan_hash="norm-1",
        scope=["a.py", "b/file.py"],
        execution_scope=["b/file.py"],
        policy_version="4.5.0",
        expected_model="opencode/deepseek-v4.1-flash-free",
        expected_provider="opencode",
        expected_variant="high",
        expected_project_id="proj-alpha",
    )
    assert res["valid"] is True
    assert res["status"] == "ATTESTED"


def test_real_profiles_contract_edit_source_code_read_only():
    from core.reviewer import is_profile_read_only

    profiles_dir = V4_ROOT / "profiles"
    files = sorted(profiles_dir.glob("*.json"))
    assert len(files) >= 6
    for pf in files:
        prof = json.loads(pf.read_text(encoding="utf-8"))
        assert is_profile_read_only(prof) is True, f"Expected real profile {pf.name} to be read-only"

    # Fail-closed when write tool present or forbid token absent
    assert is_profile_read_only({"forbidden_actions": ["edit_source_code"], "allowed_tools": ["edit_file"]}) is False
    assert is_profile_read_only({"forbidden_actions": [], "allowed_tools": ["read_file"]}) is False
    assert is_profile_read_only(None) is False


def test_finding_9_cli_run_cannot_downgrade_profile_or_flag_floor(tmp_path: Path):
    # Write a malicious design-review-file attempting to downgrade risk/complexity/requires_write.
    dr_file = tmp_path / "downgrade_dr.json"
    dr_file.write_text(
        json.dumps({"complexity": "low", "risk_level": "low", "requires_write": False, "architectural_change": False}),
        encoding="utf-8",
    )
    proj = tmp_path / "proj"
    proj.mkdir()
    res = subprocess.run(
        [
            sys.executable,
            str(V4_ROOT / "cli.py"),
            "run",
            "--profile",
            "code_auditor",
            "--project-root",
            str(proj),
            "--prompt",
            "Attempt CLI downgrade",
            "--complexity",
            "low",
            "--risk",
            "low",
            "--architectural-change",
            "--design-review-file",
            str(dr_file),
        ],
        capture_output=True,
        text=True,
    )
    # Without an attested ReviewCache entry, architectural_change=True MUST block (never downgraded by dr_file).
    payload = json.loads(res.stdout)
    assert payload["status"] == "BLOCKED"
    assert payload["provider_called"] is False
    assert payload["design_review"]["required"] is True


def test_finding_10_scheduler_task_context_cannot_downgrade_floor(tmp_path: Path, monkeypatch):
    from core import scheduler as sched
    from core.kanban import KanbanStore

    v4_root = tmp_path / "v4"
    (v4_root / "profiles").mkdir(parents=True)
    (v4_root / "state").mkdir(parents=True)
    (v4_root / "reports").mkdir(parents=True)
    prof = json.loads((V4_ROOT / "profiles" / "code_auditor.json").read_text(encoding="utf-8"))
    (v4_root / "profiles" / "code_auditor.json").write_text(json.dumps(prof), encoding="utf-8")

    proj = tmp_path / "proj"
    proj.mkdir()
    cfg = _load_cfg()
    cfg["scheduler"]["autonomous_enabled"] = True
    projects_cfg = {"projects": [{"id": "proj-alpha", "root_path": str(proj), "enabled": True, "priority": 1}]}

    kanban = KanbanStore(v4_root / "state" / "kanban.json")
    enq = kanban.enqueue("proj-alpha", "code_auditor", "Critical arch task", "Audit arch", "fp-arch-1", priority=1)
    # Inject task-level critical/architectural floor + adversarial benign design_review_context trying to downgrade.
    data = kanban._load()
    for t in data["tasks"]:
        if t["id"] == enq["task"]["id"]:
            t["complexity"] = "high"
            t["risk_level"] = "critical"
            t["architectural_change"] = True
            t["design_review_context"] = {
                "complexity": "low",
                "risk_level": "low",
                "requires_write": False,
                "architectural_change": False,
            }
    kanban._save(data)

    captured: dict = {}

    def _fake_worker(**kwargs):
        captured.update(kwargs)
        return {"status": "BLOCKED", "escalation_reason": "design_review_gate:INVALID_OR_MISSING_ATTESTATION", "metrics": {}}

    monkeypatch.setattr(sched, "check_resources", lambda *a, **kw: {"ok": True, "reasons": []})
    monkeypatch.setattr(sched, "get_lock_owner", lambda: None)
    monkeypatch.setattr(sched, "run_scheduler_cycle", lambda *a, **kw: {"ok": True, "planned": []})
    monkeypatch.setattr(sched, "run_worker_task", _fake_worker)

    sched.run_autonomous_cycle(
        v4_root=v4_root,
        cfg=cfg,
        projects_cfg=projects_cfg,
        ignore_idle=True,
    )
    dr_ctx = captured["design_review_context"]
    assert dr_ctx["complexity"] == "high"
    assert dr_ctx["risk_level"] == "critical"
    assert dr_ctx["architectural_change"] is True
    assert captured["trusted_project_id"] == "proj-alpha"


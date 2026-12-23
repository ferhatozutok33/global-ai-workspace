"""Stage 26 tests: Fleet dispatch observability, policy duplication audit, global rule sync, and Ponytail compatibility."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from bench.audit_workspace import SKILLS_DIR, audit_context_and_skills
from core.kanban import KanbanStore, compute_fingerprint
from core.routing import evaluate_decision_gate


def test_dashboard_summary_tracks_dispatch_health(tmp_path: Path):
    ks = KanbanStore(tmp_path / "kanban.json")
    t1 = ks.enqueue("p", "doc_auditor", "T1", "P", compute_fingerprint("p", "1"))["task"]["id"]
    s0 = ks.dashboard_summary()
    assert s0["completed_dispatches_count"] == 0
    assert s0["active_running_dispatches"] == 0

    c1 = ks.claim_task(t1, owner_pid=os.getpid(), owner_tag="w1")
    assert c1 is not None
    s1 = ks.dashboard_summary()
    assert s1["active_running_dispatches"] == 1
    assert s1["completed_dispatches_count"] == 0

    done = ks.complete_dispatch(t1, c1["dispatch_id"], "Needs Review", outcome="succeeded")
    assert done["accepted"] is True
    # Duplicate completion does NOT increment completed_dispatches_count
    dup = ks.complete_dispatch(t1, c1["dispatch_id"], "Blocked", outcome="failed")
    assert dup["duplicate"] is True
    s2 = ks.dashboard_summary()
    assert s2["active_running_dispatches"] == 0
    assert s2["completed_dispatches_count"] == 1


def test_audit_workspace_reports_policy_duplication_and_invariants():
    rep = audit_context_and_skills()
    live_skills = sorted(SKILLS_DIR.glob("*/SKILL.md"))
    assert rep["strict_opt_in_present"] is True
    assert rep["skill_count"] == len(live_skills) >= 1
    assert rep["spec_errors"] == []
    assert rep["high_collisions"] == []
    assert rep["broken_skill_links"] == []
    assert rep["stray_bak_files"] == []
    assert "AGENTS.md" in rep["policy_duplication"]["strict_opt_in_exception"]
    assert "AGENTS.md" in rep["policy_duplication"]["gpt_6_3_astra"]


def test_global_agents_md_codex_gemini_stay_in_sync():
    codex_agents = Path.home() / ".codex" / "AGENTS.md"
    gemini_agents = Path.home() / ".gemini" / "AGENTS.md"
    h_codex = hashlib.sha256(codex_agents.read_bytes()).hexdigest()
    h_gemini = hashlib.sha256(gemini_agents.read_bytes()).hexdigest()
    assert h_codex == h_gemini


def test_ponytail_skill_compatibility_and_no_bloat():
    sk = SKILLS_DIR / "ponytail" / "SKILL.md"
    assert sk.is_file()
    txt = sk.read_text(encoding="utf-8")
    for tok in ("FULL", "LITE", "ULTRA", "off", "Strict GPT/Codex Opt-In", "testing-and-validation", "W:"):
        assert tok in txt
    assert sorted(p.name for p in sk.parent.iterdir()) == ["LICENSE", "SKILL.md"]


def test_decision_gate_and_review_policy_intact():
    assert evaluate_decision_gate("codex_dispatch", actor_role="supervisor")["allowed"] is False
    assert evaluate_decision_gate("unknown_action_x", actor_role="supervisor")["allowed"] is False
    assert evaluate_decision_gate("git_push", actor_role="supervisor", approval_source="model_output", approved_by="user")["allowed"] is False
    assert evaluate_decision_gate("test_validation", actor_role="worker", evidence_verified=True)["allowed"] is False
    assert evaluate_decision_gate("test_validation", actor_role="supervisor", evidence_verified=True)["allowed"] is True

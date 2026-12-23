"""Tests for FTS5 memory_index -> context_pack -> worker/scheduler/CLI wiring and fail-closed privacy."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from core.kanban import KanbanStore, compute_fingerprint
from core.reviewer import ReviewCache
from core.routing import AdaptiveRouter, SupervisorRouter
from core.scheduler import run_autonomous_cycle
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
        "autonomous_enabled": True,
    }


def test_worker_injects_fts5_memory_and_verified_lessons_while_blocking_private(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir(parents=True)
    vault = tmp_path / "vault"
    (vault / "06_Lessons").mkdir(parents=True)
    (proj / "STATUS.md").write_text(
        "# Status\nPID controller thermal calibration uses 250Hz loop.\n",
        encoding="utf-8",
    )
    (proj / "private_notes.md").write_text(
        "---\nprivate: true\n---\nSUPER_SECRET_CALIBRATION_TOKEN_999 thermal calibration\n",
        encoding="utf-8",
    )
    (vault / "06_Lessons" / "thermal_lesson.md").write_text(
        "---\ntype: lesson\nverified: true\nstatus: active\nscope: global\n---\n"
        "# Thermal Loop\nAlways clamp integrator before 250Hz thermal calibration.\n",
        encoding="utf-8",
    )
    (vault / "06_Lessons" / "unverified_lesson.md").write_text(
        "---\ntype: lesson\nverified: false\nstatus: unverified\nscope: global\n---\n"
        "# Bad Draft\nUNVERIFIED_CALIBRATION_GUESS_777 thermal calibration\n",
        encoding="utf-8",
    )

    reports = tmp_path / "reports"
    reports.mkdir()
    (tmp_path / "state").mkdir()
    cfg = _base_cfg()
    sup = SupervisorRouter(tmp_path / "sup.json", cfg, t3_db_path=None)
    sup.set_supervisor("gemini-helium")
    router = AdaptiveRouter(sup, health_tracker=None)
    cache = ReviewCache(tmp_path / "rc.json")
    profile = {
        "name": "doc_auditor",
        "role": "Read-only documentation auditor",
        "context_size": 8192,
        "token_budget": 256,
        "allowed_tools": ["read_file"],
        "forbidden_actions": ["edit_source_code"],
    }

    captured: list[str] = []

    class _FakeProvider:
        def chat(self, messages, **kwargs):
            captured.append(messages[1]["content"])
            return {
                "message": {"content": json.dumps({"summary": "ok", "findings": [], "escalate": False})},
                "prompt_eval_count": 50,
                "eval_count": 10,
                "load_duration": 0,
            }

    res = run_worker_task(
        cfg=cfg,
        profile=profile,
        project_root=proj,
        reports_dir=reports,
        task_prompt="Audit thermal calibration docs",
        provider=_FakeProvider(),
        memory_query="thermal calibration",
        lesson_query="thermal calibration",
        lesson_memory_root=vault,
        router=router,
        review_cache=cache,
        trusted_project_id="proj",
    )
    assert res["status"] == "COMPLETED"
    assert len(captured) == 1
    user_msg = captured[0]
    # Prefix-cache friendly ordering: stable task prompt leads, variable context_pack follows
    assert user_msg.startswith("Audit thermal calibration docs\n\n")
    assert "250Hz loop" in user_msg
    assert "clamp integrator" in user_msg
    # Fail-closed privacy & verified-only enforcement
    assert "SUPER_SECRET_CALIBRATION_TOKEN_999" not in user_msg
    assert "UNVERIFIED_CALIBRATION_GUESS_777" not in user_msg
    assert res["context_pack"]["memory_passages"] >= 1
    assert res["context_pack"]["verified_lessons"] >= 1


def test_scheduler_auto_wires_memory_query_only_for_doc_memory_profiles(tmp_path: Path, monkeypatch):
    from core import scheduler as sched_mod

    proj = tmp_path / "demo_proj"
    proj.mkdir()
    (proj / "README.md").write_text("# Demo\n", encoding="utf-8")
    v4_root = tmp_path / "v4"
    (v4_root / "profiles").mkdir(parents=True)
    (v4_root / "state").mkdir(parents=True)
    (v4_root / "reports").mkdir(parents=True)
    for pname in ("doc_auditor", "bug_hunter"):
        (v4_root / "profiles" / f"{pname}.json").write_text(
            json.dumps({"name": pname, "role": "auditor", "allowed_tools": ["read_file"], "forbidden_actions": ["edit_source_code"]}),
            encoding="utf-8",
        )

    kb = KanbanStore(v4_root / "state" / "kanban.json")
    kb.enqueue("demo", "doc_auditor", "Audit thermal docs", "Check docs", compute_fingerprint("demo", "doc1"))
    kb.enqueue("demo", "bug_hunter", "Check bug in main", "Check bugs", compute_fingerprint("demo", "bug1"))

    seen_calls: list[dict] = []

    def _fake_worker(**kwargs):
        seen_calls.append({"profile": kwargs["profile"]["name"], "memory_query": kwargs.get("memory_query")})
        return {"status": "COMPLETED", "escalate": False, "metrics": {"latency_sec": 0.1, "tokens": 10, "schema_valid": True}}

    monkeypatch.setattr(sched_mod, "get_lock_owner", lambda: None)
    monkeypatch.setattr(sched_mod, "run_scheduler_cycle", lambda *a, **k: {"ok": True, "planned": [], "reasons": []})
    monkeypatch.setattr(sched_mod, "check_resources", lambda *a, **k: {"ok": True, "reasons": []})
    monkeypatch.setattr(sched_mod, "check_ollama_available", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(sched_mod, "run_worker_task", _fake_worker)

    cfg = _base_cfg()
    cfg["scheduler"] = {"max_tasks_per_run": 2}
    projects_cfg = {"projects": [{"id": "demo", "root_path": str(proj), "enabled": True, "priority": 1}]}
    out = run_autonomous_cycle(v4_root, cfg, projects_cfg, ignore_idle=True)
    assert out["status"] == "COMPLETED"
    by_prof = {c["profile"]: c["memory_query"] for c in seen_calls}
    assert by_prof["doc_auditor"] == "Audit thermal docs"
    assert by_prof["bug_hunter"] is None


def test_cli_run_exposes_context_pack_and_memory_flags():
    res = subprocess.run(
        [sys.executable, "-B", str(WT_ROOT / "cli.py"), "run", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0
    for flag in ("--context-files", "--memory-query", "--lesson-query", "--repo-map"):
        assert flag in res.stdout

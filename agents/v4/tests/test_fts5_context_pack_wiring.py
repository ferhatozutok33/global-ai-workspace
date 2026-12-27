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
    assert "db_path" not in user_msg and "project_root" not in user_msg
    assert res["context_pack"]["packet_chars"] == len(user_msg.split("\n\n", 1)[1])
    (proj / "module.py").write_text("def sentinel(): pass", encoding="utf-8")
    run_worker_task(cfg=cfg, profile=profile, project_root=proj, reports_dir=reports,
                    task_prompt="Map only", provider=_FakeProvider(), include_repo_map=True,
                    router=router, review_cache=cache, trusted_project_id="proj")
    assert "sentinel@" in captured[-1]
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

def test_pack_checks_privacy_before_clipping(tmp_path):
    from core.context_pack import pack_targeted_context

    (tmp_path / "notes.md").write_text("x" * 5000 + "\n#gizli", encoding="utf-8")
    (tmp_path / "safe.md").write_text("x" * 5000, encoding="utf-8")
    (tmp_path / "private.md").write_text("x" * 5000, encoding="utf-8")
    packet = pack_targeted_context(tmp_path, ["notes.md", "private.md", "safe.md"], max_chars_per_file=32)
    assert [s["file"] for s in packet["sections"]] == ["safe.md"]
    assert packet["sections"][0]["truncated"] is True


def test_pack_redacts_before_clipping(tmp_path):
    from core.context_pack import pack_targeted_context

    fake = "ghp_" + "X" * 25
    (tmp_path / "sample.py").write_text(fake, encoding="utf-8")
    packet = pack_targeted_context(tmp_path, ["sample.py"], max_chars_per_file=18)
    assert packet["sections"][0]["content"] == "[REDACTED_SECRET]"


def test_read_tracks_only_visible_lines_and_refreshes_after_edit(tmp_path):
    from core.tools import ToolDispatcher

    tools = ToolDispatcher(tmp_path, tmp_path, ["read_file", "search_memory", "search_code"],
                           {"max_tool_output_chars": 32})
    note = tmp_path / "note.md"
    note.write_text("first\n" + "x" * 80 + "\nnever visible", encoding="utf-8")
    args = {"path": "note.md"}
    first = tools.call("read_file", args)["result"]
    assert "never visible" not in first
    assert tools.observed_reads["note.md"] == [(1, 1)]
    assert "CACHED_SAME_TASK" in tools.call("read_file", args)["result"]
    note.write_text("thermal update", encoding="utf-8")
    assert "thermal update" in tools.call("read_file", args)["result"]
    hits = tools.call("search_memory", {"query": "thermal"})["result"]
    assert "thermal update" in hits and "db_path" not in hits
    note.write_text("thermal update\n#gizli", encoding="utf-8")
    assert not tools.call("read_file", args)["ok"]
    fake = "ghp_" + "X" * 25
    note.write_text(fake, encoding="utf-8")
    assert "[REDACTED_SECRET]" in tools.call("read_file", args)["result"]
    assert fake not in tools.call("search_code", {"pattern": "ghp_"})["result"]


def test_worker_retry_gets_evidence_in_new_transcript(tmp_path):
    cfg = _base_cfg()
    cfg["provider"].update(max_retries=1, max_tool_steps=2)
    (tmp_path / "entry.py").write_text("retry_evidence = 1", encoding="utf-8")
    replies = []

    class Provider:
        def chat(self, messages, **kwargs):
            if messages[-1]["role"] == "tool":
                replies.append(messages[-1]["content"])
                return {"message": {"content": "invalid" if len(replies) == 1 else '{"summary":"ok"}'}}
            call = {"function": {"name": "read_file", "arguments": {"path": "entry.py"}}}
            return {"message": {"tool_calls": [call]}}

    profile = {"name": "doc_auditor", "role": "audit", "allowed_tools": ["read_file"]}
    sup = SupervisorRouter(tmp_path / "sup.json", cfg, t3_db_path=None)
    sup.set_supervisor("gemini-helium")
    result = run_worker_task(cfg, profile, tmp_path, tmp_path / "reports", "Read entry",
                             provider=Provider(), router=AdaptiveRouter(sup, health_tracker=None),
                             review_cache=ReviewCache(tmp_path / "rc.json"), trusted_project_id="proj")
    assert result["status"] == "COMPLETED"
    assert result["metrics"]["model_calls"] == 4
    assert result["metrics"]["retry_count"] == 1
    assert result["metrics"]["repeated_tool_calls"] == 1
    assert result["metrics"]["schema_calls"] == 0
    assert len(replies) == 2 and all("retry_evidence" in reply for reply in replies)


def test_schema_pass_and_cancel_accounting(tmp_path):
    cfg = _base_cfg()
    profile = {"name": "doc_auditor", "role": "audit", "allowed_tools": [],
               "output_schema": {"type": "object", "required": ["summary"],
                                 "properties": {"summary": {"type": "string"}}}}
    sup = SupervisorRouter(tmp_path / "sup.json", cfg, t3_db_path=None)
    sup.set_supervisor("gemini-helium")

    class Provider:
        def chat(self, messages, **kwargs):
            answer = '{"summary":"ok"}' if kwargs["response_schema"] else "invalid"
            return {"message": {"content": answer}, "prompt_eval_count": 10, "eval_count": 2}

    def run(cancel):
        return run_worker_task(cfg, profile, tmp_path, tmp_path / "reports", "Audit",
                               provider=Provider(), router=AdaptiveRouter(sup, health_tracker=None),
                               review_cache=ReviewCache(tmp_path / "rc.json"), trusted_project_id="proj",
                               cancel_check=cancel)

    assert run(lambda: True)["metrics"]["model_calls"] == 0
    met = run(lambda: False)["metrics"]
    assert met["model_calls"] == met["measured_calls"] == 2
    assert met["schema_calls"] == 1 and met["retry_count"] == 0
    assert met["prompt_tokens"] == 20 and met["output_tokens"] == 4


def test_compact_schema_hint_enables_first_try_json_and_full_budget(tmp_path):
    cfg = _base_cfg()
    (tmp_path / "GUIDE.md").write_text("Current release: 1.7\n", encoding="utf-8")
    profile = {
        "name": "doc_auditor",
        "role": "audit",
        "allowed_tools": [],
        "token_budget": 800,
        "output_schema": {
            "type": "object",
            "required": ["stale_items", "needs_escalation"],
            "properties": {
                "stale_items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["doc_path", "issue"],
                        "properties": {
                            "doc_path": {"type": "string"},
                            "line_range": {"type": "string"},
                            "issue": {"type": "string"},
                        },
                    },
                },
                "needs_escalation": {"type": "boolean"},
            },
        },
    }
    seen = {}

    class Provider:
        def chat(self, messages, **kwargs):
            seen["system"] = messages[0]["content"]
            seen["max_tokens"] = kwargs["max_tokens"]
            return {
                "message": {
                    "content": '{"stale_items":[{"doc_path":"GUIDE.md","line_range":"1","issue":"stale"}],"needs_escalation":false}'
                },
                "prompt_eval_count": 120,
                "eval_count": 30,
            }

    sup = SupervisorRouter(tmp_path / "sup.json", cfg, t3_db_path=None)
    sup.set_supervisor("gemini-helium")
    res = run_worker_task(
        cfg,
        profile,
        tmp_path,
        tmp_path / "reports",
        "Check GUIDE.md",
        provider=Provider(),
        router=AdaptiveRouter(sup, health_tracker=None),
        review_cache=ReviewCache(tmp_path / "rc.json"),
        trusted_project_id="proj",
    )
    assert res["status"] == "COMPLETED"
    assert '"line_range":"str"' in seen["system"]
    assert seen["max_tokens"] == 800
    assert res["metrics"]["extra_schema_pass"] is False
    assert res["metrics"]["schema_calls"] == 0
    assert res["metrics"]["model_calls"] == 1
    assert res["metrics"]["evidence_valid"] is True
    assert res["metrics"]["evidence_checked_items"] == 1


def test_tool_string_results_pass_unescaped_without_json_wrapper(tmp_path):
    cfg = _base_cfg()
    cfg["provider"]["max_tool_steps"] = 2
    (tmp_path / "sample.py").write_text('msg = "hello\\nworld"\n', encoding="utf-8")
    seen_tool_msgs = []

    class Provider:
        def chat(self, messages, **kwargs):
            if messages[-1]["role"] == "tool":
                seen_tool_msgs.append(messages[-1]["content"])
                return {"message": {"content": '{"summary":"ok"}'}}
            return {"message": {"tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "sample.py"}}}]}}

    profile = {"name": "doc_auditor", "role": "audit", "allowed_tools": ["read_file"]}
    sup = SupervisorRouter(tmp_path / "sup.json", cfg, t3_db_path=None)
    sup.set_supervisor("gemini-helium")
    res = run_worker_task(
        cfg,
        profile,
        tmp_path,
        tmp_path / "reports",
        "Read sample.py",
        provider=Provider(),
        router=AdaptiveRouter(sup, health_tracker=None),
        review_cache=ReviewCache(tmp_path / "rc.json"),
        trusted_project_id="proj",
    )
    assert res["status"] == "COMPLETED"
    assert len(seen_tool_msgs) == 1
    assert not seen_tool_msgs[0].startswith('{"ok":')
    assert '1: msg = "hello\\nworld"' in seen_tool_msgs[0]


def test_observation_masking_trims_older_bulky_tool_outputs(tmp_path):
    cfg = _base_cfg()
    cfg["provider"]["max_tool_steps"] = 4
    for i in range(1, 4):
        (tmp_path / f"f{i}.py").write_text(f"val_{i} = " + ("x" * 700) + "\n", encoding="utf-8")

    observed_tool_snapshots = []

    class Provider:
        def __init__(self):
            self.step = 0

        def chat(self, messages, **kwargs):
            self.step += 1
            observed_tool_snapshots.append([m["content"] for m in messages if m.get("role") == "tool"])
            if self.step <= 3:
                return {"message": {"role": "assistant", "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": f"f{self.step}.py"}}}]}}
            return {"message": {"role": "assistant", "content": '{"summary":"done"}'}}

    profile = {"name": "doc_auditor", "role": "audit", "allowed_tools": ["read_file"]}
    sup = SupervisorRouter(tmp_path / "sup.json", cfg, t3_db_path=None)
    sup.set_supervisor("gemini-helium")
    res = run_worker_task(
        cfg,
        profile,
        tmp_path,
        tmp_path / "reports",
        "Inspect f1, f2, f3",
        provider=Provider(),
        router=AdaptiveRouter(sup, health_tracker=None),
        review_cache=ReviewCache(tmp_path / "rc.json"),
        trusted_project_id="proj",
    )
    assert res["status"] == "COMPLETED"
    final_tools = observed_tool_snapshots[-1]
    assert len(final_tools) == 3
    assert final_tools[0].startswith("[OBSERVATION_MASKED ")
    assert "val_2 =" in final_tools[1]
    assert "val_3 =" in final_tools[2]


def test_worker_prompt_deduplicates_memory_hits_already_in_full_sections(tmp_path):
    cfg = _base_cfg()
    (tmp_path / "STATUS.md").write_text("# Status\nUniqueRadarToken42 calibration complete.\n", encoding="utf-8")
    (tmp_path / "OTHER.md").write_text("# Other\nUniqueRadarToken42 secondary note.\n", encoding="utf-8")
    seen_user = {}

    class Provider:
        def chat(self, messages, **kwargs):
            seen_user["content"] = messages[1]["content"]
            return {"message": {"role": "assistant", "content": '{"summary":"ok"}'}}

    profile = {"name": "doc_auditor", "role": "audit", "allowed_tools": []}
    sup = SupervisorRouter(tmp_path / "sup.json", cfg, t3_db_path=None)
    sup.set_supervisor("gemini-helium")
    res = run_worker_task(
        cfg,
        profile,
        tmp_path,
        tmp_path / "reports",
        "Check UniqueRadarToken42",
        provider=Provider(),
        context_files=["STATUS.md"],
        memory_query="UniqueRadarToken42",
        router=AdaptiveRouter(sup, health_tracker=None),
        review_cache=ReviewCache(tmp_path / "rc.json"),
        trusted_project_id="proj",
    )
    assert res["status"] == "COMPLETED"
    assert res["context_pack"]["memory_passages"] == 2
    assert res["context_pack"]["memory_passages_sent"] == 1
    body = seen_user["content"]
    assert "OTHER.md" in body
    assert '"memory_passages":{"hits":[{"file":"OTHER.md"' in body or '"file":"OTHER.md"' in body
    assert '"memory_passages":{"hits":[{"file":"STATUS.md"' not in body


def test_parallel_batch_visible_and_masked_reads_recoverable(tmp_path):
    cfg = _base_cfg()
    cfg["provider"]["max_tool_steps"] = 6
    for n in range(5):
        (tmp_path / f"{n}.py").write_text(f"proof_{n} = " + "x" * 700, encoding="utf-8")
    snapshots = []
    (tmp_path / "5.py").write_text("short_note = 5", encoding="utf-8")
    requests = iter([[0, 1, 2, 5], [3], [4], [5, 0], [0], []])

    class Provider:
        def chat(self, messages, **kwargs):
            snapshots.append([m["content"] for m in messages if m.get("role") == "tool"])
            calls = [{"function": {"name": "read_file", "arguments": {"path": f"{n}.py"}}}
                     for n in next(requests)]
            return {"message": {"role": "assistant", "tool_calls": calls,
                                "content": "" if calls else '{"summary":"ok"}'}}

    sup = SupervisorRouter(tmp_path / "sup.json", cfg, t3_db_path=None)
    sup.set_supervisor("gemini-helium")
    profile = {"name": "doc_auditor", "role": "audit", "allowed_tools": ["read_file"]}
    result = run_worker_task(cfg, profile, tmp_path, tmp_path / "reports", "Read evidence",
                             provider=Provider(), router=AdaptiveRouter(sup, health_tracker=None),
                             review_cache=ReviewCache(tmp_path / "rc.json"), trusted_project_id="proj")
    assert result["status"] == "COMPLETED"
    assert all(f"proof_{i}" in snapshots[1][i] for i in range(3))
    assert all("OBSERVATION_MASKED" in x for x in snapshots[3][:3])
    assert "short_note" in snapshots[4][3] and "CACHED_SAME_TASK" in snapshots[4][-2]
    assert "proof_0" in snapshots[4][-1]
    assert "CACHED_SAME_TASK" in snapshots[5][-1] and "proof_0" in snapshots[5][-2]


def test_local_vram_guard_credits_only_resident_target(monkeypatch):
    from core import resources

    cfg = _base_cfg()
    cfg["provider"]["endpoint"] = "http://localhost:11434"
    cfg["resources"]["min_free_vram_mb"] = 3800
    gpu = {"available": True, "free_vram_mb": 300, "temp_c": 49, "external_vram_mb": 0}
    monkeypatch.setattr(resources, "get_gpu_status", lambda: gpu)
    monkeypatch.setattr(resources, "get_ram_status", lambda: {"total_mb": 16000, "avail_mb": 8000})
    models = [{"model": "other", "size_vram": 4096 << 20}]

    class Local:
        status = 200

        def request(self, method, path):
            assert (method, path) == ("GET", "/api/ps")

        def getresponse(self):
            return self

        def read(self, limit):
            return json.dumps({"models": models}).encode()

        def close(self):
            pass

    monkeypatch.setattr(resources.http.client, "HTTPConnection", lambda *a, **kw: Local())
    assert resources.check_resources(cfg)["reasons"] == ["low_vram:300MB+0MB<3800MB"]
    assert resources.check_resources(cfg, for_inference=False)["ok"]
    models[0].update(model=cfg["provider"]["model"], size_vram=3500 << 20)
    assert resources.check_resources(cfg)["ok"]
    models.clear()
    gpu["free_vram_mb"] = 3800
    assert resources.check_resources(cfg)["ok"]

def test_memory_hit_from_different_revision_survives(monkeypatch, tmp_path):
    from core import worker

    def packet(**kwargs):
        return {"sections": [{"file": "a.md", "sha": "old", "content": "first"}],
                "files_included": 1, "total_chars": 5, "skipped": [],
                "memory_passages": {"hits": [{"file": "a.md", "sha256": "new", "snippet": "later"}]}}

    class Provider:
        def chat(self, messages, **kwargs):
            assert "first" in messages[1]["content"] and "later" in messages[1]["content"]
            return {"message": {"role": "assistant", "content": '{"summary":"ok"}'}}

    monkeypatch.setattr(worker, "pack_targeted_context", packet)
    cfg = _base_cfg()
    sup = SupervisorRouter(tmp_path / "sup.json", cfg, t3_db_path=None)
    sup.set_supervisor("gemini-helium")
    profile = {"name": "doc_auditor", "role": "audit", "allowed_tools": []}
    res = run_worker_task(cfg, profile, tmp_path, tmp_path / "reports", "Audit", provider=Provider(),
                          memory_query="later", router=AdaptiveRouter(sup, health_tracker=None),
                          review_cache=ReviewCache(tmp_path / "rc.json"), trusted_project_id="proj")
    assert res["status"] == "COMPLETED" and res["context_pack"]["memory_passages_sent"] == 1

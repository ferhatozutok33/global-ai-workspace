"""Unit tests for Phase 1 Qwen Intelligence Optimization (context_pack, doc_intel, memory_index, evidence/coverage, learning hints)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.tools import ToolDispatcher
from core.worker import (
    _try_parse_json,
    run_worker_task,
    select_verified_learning_hints,
    validate_output_evidence,
)


def _base_cfg() -> dict[str, Any]:
    return {
        "provider": {
            "type": "ollama",
            "endpoint": "http://127.0.0.1:11434",
            "model": "qwen3.5:4b-q4_K_M",
            "default_context": 8192,
            "large_context": 16384,
            "output_token_budget": 900,
            "temperature": 0.05,
            "thinking_simple": False,
            "timeout_sec": 30,
            "max_task_duration_sec": 120,
            "max_retries": 0,
            "max_tool_steps": 4,
            "context_overflow_ratio": 0.9,
            "unload_on_finish": False,
        },
        "resources": {
            "min_free_ram_mb": 256,
            "min_free_vram_mb": 0,
            "max_gpu_temp_c": 95,
            "max_gpu_util_pct": 100,
            "require_idle_user": False,
        },
        "security": {"max_tool_output_chars": 8000, "allowed_web_domains": []},
    }


def test_tools_coverage_tracking_and_doc_memory_tools(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    reports = tmp_path / "reports"
    reports.mkdir()
    (proj / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (proj / "notes.md").write_text("# Architecture\nUse deterministic validation for FTS5.\n", encoding="utf-8")
    (proj / "secret_notes.md").write_text("private: true\nAPI_KEY=DO_NOT_LEAK\n", encoding="utf-8")

    disp = ToolDispatcher(proj, reports, ["read_file", "read_document", "search_memory"], {"max_tool_output_chars": 8000})
    r1 = disp.call("read_file", {"path": "app.py", "start_line": 1, "end_line": 2})
    assert r1["ok"] is True

    r_doc = disp.call("read_document", {"path": "notes.md"})
    assert r_doc["ok"] is True
    assert "deterministic validation" in r_doc["result"]

    r_priv = disp.call("read_document", {"path": "secret_notes.md"})
    assert r_priv["ok"] is False
    assert "SANDBOX_BLOCKED" in r_priv["error"]

    r_mem = disp.call("search_memory", {"query": "deterministic", "limit": 3})
    assert r_mem["ok"] is True
    assert "DO_NOT_LEAK" not in r_mem["result"]
    assert "notes.md" in disp.observed_files

    cov = disp.get_coverage_summary(["app.py", "missing.py"])
    assert cov["target_files_total"] == 2
    assert cov["target_files_observed"] == 1
    assert cov["coverage_ratio"] == 0.5


def test_select_verified_learning_hints_filters_rejected_overflow_and_holdout(tmp_path: Path):
    lp = tmp_path / "qwen_learning.jsonl"
    rows = [
        {"kind": "false_positive", "task_type": "code_auditor", "verified_outcome": "REJECTED", "actionable_feedback": "Bad rejected rule"},
        {"kind": "context_overflow", "task_type": "code_auditor", "verified_outcome": "VERIFIED", "actionable_feedback": "Overflow rule"},
        {"kind": "true_positive", "task_type": "code_auditor", "verified_outcome": "VERIFIED", "actionable_feedback": "holdout_pos1 leakage rule"},
        {"kind": "false_positive", "task_type": "code_auditor", "verified_outcome": "Verified", "actionable_feedback": "Verify guards via grep before flagging dead code."},
    ]
    lp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    hints = select_verified_learning_hints(lp, "code_auditor", exclude_terms=["holdout"])
    assert hints == ["Verify guards via grep before flagging dead code."]

    # Also test against the real 43-record production qwen_learning.jsonl if present
    real_lp = Path(__file__).resolve().parents[1] / "state" / "qwen_learning.jsonl"
    if real_lp.exists():
        real_hints = select_verified_learning_hints(real_lp, "code_auditor", max_hints=2)
        assert len(real_hints) <= 2
        assert all("overflow" not in h.lower() and "rejected" not in h.lower() for h in real_hints)


def test_validate_output_evidence_catches_fake_file_and_out_of_bounds_line(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    reports = tmp_path / "reports"
    reports.mkdir()
    (proj / "calc.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    disp = ToolDispatcher(proj, reports, ["read_file"], {})
    disp.record_observed("calc.py", 1, 2)

    ok_ev = validate_output_evidence(
        {"findings": [{"file_path": "calc.py", "line_range": "1-2"}]},
        disp,
        proj,
        target_files=["calc.py"],
    )
    assert ok_ev["valid"] is True
    assert ok_ev["coverage"]["coverage_ratio"] == 1.0

    bad_ev = validate_output_evidence(
        {
            "findings": [{"file_path": "ghost.py", "line_range": "1"}, {"file_path": "calc.py", "line_range": "1-99"}],
            "stale_items": [{"doc_path": "missing_doc.md"}],
            "sources": ["ghost_src.txt:1"],
        },
        disp,
        proj,
    )
    assert bad_ev["valid"] is False
    assert bad_ev["checked_items"] == 4
    assert len(bad_ev["unverified_citations"]) == 4

    # Dot-prefixed paths like .github/ci.yml must not be corrupted by lstrip("./")
    gh_dir = proj / ".github"
    gh_dir.mkdir()
    (gh_dir / "ci.yml").write_text("name: CI\n", encoding="utf-8")
    disp.record_observed(".github/ci.yml", 1, 1)
    gh_ev = validate_output_evidence(
        {"findings": [{"file_path": ".github/ci.yml", "line_range": "1"}]},
        disp,
        proj,
        target_files=[".github/ci.yml"],
    )
    assert gh_ev["valid"] is True
    assert gh_ev["coverage"]["coverage_ratio"] == 1.0


def test_worker_context_pack_and_learning_ab_integration(tmp_path: Path, monkeypatch):
    import core.worker as wmod

    monkeypatch.setattr(wmod, "check_resources", lambda *a, **kw: {"ok": True, "reasons": []})
    proj = tmp_path / "proj"
    proj.mkdir()
    reports = tmp_path / "reports"
    reports.mkdir()
    (proj / "mod.py").write_text("def f(x):\n    return 10 / x\n", encoding="utf-8")
    (proj / "mem.md").write_text("# Memory\nCheck zero division.\n", encoding="utf-8")

    lp = tmp_path / "learn.jsonl"
    lp.write_text(
        json.dumps({"kind": "true_positive", "task_type": "bug_hunter", "verified_outcome": "VERIFIED", "actionable_feedback": "Check denominator bounds."}) + "\n",
        encoding="utf-8",
    )

    seen_prompts: list[tuple[str, str]] = []

    class _FakeProv:
        def chat(self, messages, tools, response_schema, num_ctx, max_tokens, temperature, think, timeout_sec, **kw):  # noqa: ANN001
            seen_prompts.append((messages[0]["content"], messages[1]["content"]))
            return {
                "prompt_eval_count": 250,
                "eval_count": 40,
                "load_duration": 0,
                "message": {
                    "content": 'Here is the JSON:\n{"no_findings": false, "needs_escalation": false, "findings": [{"file_path": "mod.py", "line_range": "2"}]}'
                },
            }

    prof = {
        "name": "bug_hunter",
        "role": "Bug Hunter",
        "allowed_tools": ["read_file"],
        "forbidden_actions": ["edit_source_code"],
        "context_size": 8192,
        "token_budget": 512,
        "thinking": False,
        "output_schema": {
            "type": "object",
            "required": ["no_findings", "findings", "needs_escalation"],
            "properties": {"no_findings": {"type": "boolean"}, "findings": {"type": "array"}, "needs_escalation": {"type": "boolean"}},
        },
    }

    r_no_learn = run_worker_task(
        _base_cfg(), prof, proj, reports, "Audit mod.py",
        provider=_FakeProv(), context_files=["mod.py"], memory_query="zero division", enable_learning_hints=False,
    )
    r_learn = run_worker_task(
        _base_cfg(), prof, proj, reports, "Audit mod.py",
        provider=_FakeProv(), context_files=["mod.py"], memory_query="zero division", enable_learning_hints=True, learning_path=lp,
    )
    assert r_no_learn["status"] == "COMPLETED"
    assert r_learn["status"] == "COMPLETED"
    assert r_no_learn["evidence_check"]["valid"] is True
    assert r_no_learn["metrics"]["evidence_checked_items"] == 1
    assert r_no_learn["metrics"]["coverage_ratio"] == 0.0  # context_pack does not fake tool observation
    assert r_no_learn["context_pack"]["files_included"] == 1
    assert "Verified hints:" not in seen_prompts[0][0]
    assert "Check denominator bounds." in seen_prompts[1][0]
    assert _try_parse_json('prefix {"a": 1} suffix') == {"a": 1}
    assert _try_parse_json('note {x} then {"a": 1} end') == {"a": 1}


def test_citation_regex_avoids_prose_url_version_false_positives(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    reports = tmp_path / "reports"
    reports.mkdir()
    (proj / "test_api.py").write_text("def test_timeout():\n    assert True\n", encoding="utf-8")
    disp = ToolDispatcher(proj, reports, ["read_file"], {})

    # Prose with e.g., version 2.1, and URLs must NOT produce false-positive file_not_found errors
    prose_ev = validate_output_evidence(
        {
            "gaps": ["e.g. missing retry test", "Bump version to 2.1"],
            "sources": ["https://example.com/guide.md"],
        },
        disp,
        proj,
    )
    assert prose_ev["valid"] is True
    assert prose_ev["checked_items"] == 0

    # Real file::test reference IS checked cleanly
    pytest_ref_ev = validate_output_evidence(
        {"gaps": ["test_api.py::test_timeout failed"]},
        disp,
        proj,
    )
    assert pytest_ref_ev["valid"] is True
    assert pytest_ref_ev["checked_items"] == 1


def test_learning_hint_filter_strips_whitespace_scopes_project_and_blocks_case_logs(tmp_path: Path):
    lp = tmp_path / "learn.jsonl"
    rows = [
        {"kind": "true_positive", "task_type": "doc_auditor", "verified_outcome": " VERIFIED ", "actionable_feedback": "Check version fields consistently across README and VERSION files."},
        {"kind": "true_positive", "task_type": "doc_auditor", "verified_outcome": "VERIFIED", "actionable_feedback": "Accurately spotted bench/PLAN.md V4.2 vs v4_5 version drift"},
        {"kind": "true_positive", "task_type": "doc_auditor", "verified_outcome": "VERIFIED", "project_id": "other_proj", "actionable_feedback": "Project specific doc rule."},
        {"kind": "true_positive", "task_type": "doc_auditor", "verified_outcome": "VERIFIED", "actionable_feedback": "Verified no inconsistency in DEVIR.md:16-44 ranges"},
        {"kind": "true_positive", "task_type": "doc_auditor", "verified_outcome": "VERIFIED", "actionable_feedback": "Deterministic pass: all tests passed"},
    ]
    lp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    hints = select_verified_learning_hints(lp, "doc_auditor", max_hints=3, project_id="this_proj")
    assert hints == ["Check version fields consistently across README and VERSION files."]


def test_code_intel_structural_search_preserves_dot_directory_paths(tmp_path: Path, monkeypatch):
    import json as _json
    import subprocess
    import core.code_intel as ci

    gh = tmp_path / ".github"
    gh.mkdir()
    ci_yml = gh / "ci.yml"
    ci_yml.write_text("name: CI\n", encoding="utf-8")
    fake_exe = tmp_path / "ast-grep.exe"
    fake_exe.write_bytes(b"")
    monkeypatch.setattr(ci, "AST_GREP_EXE", fake_exe)

    class _Res:
        stdout = _json.dumps([{"file": "./.github/ci.yml", "range": {"start": {"line": 0}}, "text": "name: CI"}])

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: _Res())
    hits = ci.structural_search(tmp_path, "name: CI")
    assert len(hits) == 1
    assert hits[0]["file"] == ".github/ci.yml"

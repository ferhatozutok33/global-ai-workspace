"""Unit tests for Phase 0 observation expiry, telemetry reconciliation, and provider token non-double-counting."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.telemetry import (
    ObservationWindow,
    TelemetryStore,
    generate_weekly_report,
    summarize_antigravity_transcript,
    summarize_codex_rollout,
    summarize_opencode_session,
)


def test_observation_window_expires_without_auto_mutation(tmp_path: Path):
    (tmp_path / "profiles").mkdir()
    win = ObservationWindow(tmp_path)
    initial = win.start_or_load()
    assert initial["status"] == "ACTIVE"
    assert initial["auto_mutation_enabled"] is False
    assert initial["mutation_authorized"] is False

    # Before expiry -> ACTIVE
    active = win.start_or_load(now_ts=initial["ends_at_ts"] - 10.0)
    assert active["status"] == "ACTIVE"
    assert active["expired"] is False
    assert active["auto_mutation_enabled"] is False
    assert active["mutation_authorized"] is False

    # At/after expiry -> COMPLETED, but auto_mutation_enabled remains False
    completed = win.start_or_load(now_ts=initial["ends_at_ts"] + 1.0)
    assert completed["status"] == "COMPLETED"
    assert completed["expired"] is True
    assert completed["remaining_sec"] == 0.0
    assert completed["auto_mutation_enabled"] is False
    assert completed["mutation_authorized"] is False

    # Invalid / boolean ends_at_ts must not fail open as ACTIVE
    for bad in (None, "bad", True):
        win.path.write_text(json.dumps({"status": "ACTIVE", "ends_at_ts": bad}), encoding="utf-8")
        res = win.start_or_load(now_ts=1000.0)
        assert res["status"] == "INVALID"
        assert res["expired"] is True
        assert res["auto_mutation_enabled"] is False


def test_weekly_report_separates_task_finding_and_token_semantics(tmp_path: Path):
    (tmp_path / "profiles").mkdir()
    (tmp_path / "state").mkdir()
    ts = TelemetryStore(tmp_path / "state" / "telemetry.jsonl")
    ts.record({
        "task_id": "t1",
        "task_category": "code_auditor",
        "selected_worker": "qwen3.5:4b-q4_K_M",
        "verification_status": "VERIFIED",
        "false_positive": 3,
        "context_tokens": 3000,
        "output_tokens": 200,
        "elapsed_sec": 12.0,
    })
    ts.record({
        "task_id": "t2",
        "task_category": "bug_hunter",
        "selected_worker": "NONE_RESOURCE_GUARD",
        "verification_status": "BLOCKED_RESOURCE_GUARD",
    })
    report = generate_weekly_report(tmp_path)
    assert report["task_level_breakdown"]["qwen_executed"] == 1
    assert report["task_level_breakdown"]["resource_guard_skipped"] == 1
    assert report["task_level_breakdown"]["verified"] == 1
    assert report["finding_level_breakdown"]["telemetry_annotated"]["false_positive_sum"] == 3
    assert report["finding_level_breakdown"]["telemetry_annotated"]["events_with_false_positive"] == 1
    assert report["token_semantics"]["cumulative_prompt_tokens"] == 3000
    assert report["token_semantics"]["cumulative_output_tokens"] == 200
    assert report["token_semantics"]["cumulative_total_tokens"] == 3200
    assert report["auto_applied"] is False


def test_provider_telemetry_no_double_counting_and_edge_cases(tmp_path: Path):
    # Antigravity: output_tokens includes reasoning; malformed lines ignored
    ag_path = tmp_path / "transcript.jsonl"
    ag_path.write_text(
        "\n".join([
            json.dumps({"type": "USER_INPUT"}),
            "null",
            '{"broken":',
            json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 100, "cache_read_tokens": 400, "output_tokens": 50}),
        ]),
        encoding="utf-8",
    )
    ag = summarize_antigravity_transcript(ag_path)
    assert ag["status"] == "OBSERVED"
    assert ag["total_tokens"] == 550
    assert ag["reasoning_included_in_output"] is True

    # Empty / no PLANNER_RESPONSE -> UNOBSERVABLE
    empty_ag = tmp_path / "empty_ag.jsonl"
    empty_ag.write_text(json.dumps({"type": "USER_INPUT"}) + "\n", encoding="utf-8")
    assert summarize_antigravity_transcript(empty_ag)["status"] == "UNOBSERVABLE"

    # Codex: input_tokens includes cached_input_tokens; output_tokens includes reasoning_output_tokens
    cx_path = tmp_path / "rollout.jsonl"
    cx_path.write_text(
        '{"bad_json\n'
        + json.dumps({
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {
                        "input_tokens": 1000,
                        "cached_input_tokens": 700,
                        "output_tokens": 120,
                        "reasoning_output_tokens": 40,
                        "total_tokens": 1120,
                    }
                },
            }
        }),
        encoding="utf-8",
    )
    cx = summarize_codex_rollout(cx_path)
    assert cx["uncached_input_tokens"] == 300
    assert cx["cached_input_tokens"] == 700
    assert cx["total_tokens"] == 1120

    # OpenCode: tokens_output excludes tokens_reasoning; cache_write included; '#' in path escaped safely
    oc_dir = tmp_path / "proj#1"
    oc_dir.mkdir()
    oc_db = oc_dir / "opencode.db"
    con = sqlite3.connect(oc_db)
    con.execute(
        "CREATE TABLE session_v2 (id TEXT PRIMARY KEY, cost REAL, tokens_input INTEGER, "
        "tokens_output INTEGER, tokens_reasoning INTEGER, tokens_cache_read INTEGER, tokens_cache_write INTEGER)"
    )
    con.execute("INSERT INTO session_v2 VALUES ('s1', 0.0, 200, 30, 500, 800, 100)")
    con.commit()
    con.close()
    oc = summarize_opencode_session(oc_db, "s1")
    assert oc["total_tokens"] == 1630
    assert oc["cost_usd"] == 0.0
    assert oc["reasoning_included_in_output"] is False

    # Empty / corrupt sqlite -> UNOBSERVABLE (no crash)
    bad_db = tmp_path / "empty.db"
    bad_db.write_bytes(b"")
    assert summarize_opencode_session(bad_db, "s1")["status"] == "UNOBSERVABLE"
    assert summarize_antigravity_transcript(tmp_path / "missing.jsonl")["status"] == "UNOBSERVABLE"


def test_weekly_report_excludes_post_observation_records_after_expiry(tmp_path: Path):
    (tmp_path / "profiles").mkdir()
    (tmp_path / "state").mkdir()
    win_file = tmp_path / "state" / "observation_window.json"
    win_file.write_text(
        json.dumps({
            "status": "COMPLETED",
            "started_at_ts": 1000.0,
            "ends_at_ts": 2000.0,
            "duration_days": 7,
            "policy_version": "4.5.0",
            "profile_versions": {},
            "auto_mutation_enabled": False,
        }),
        encoding="utf-8",
    )
    ts = TelemetryStore(tmp_path / "state" / "telemetry.jsonl")
    ts.record({
        "ts": 1500.0,
        "task_id": "in_win",
        "task_category": "code_auditor",
        "selected_worker": "qwen3.5:4b-q4_K_M",
        "verification_status": "VERIFIED",
        "context_tokens": 1000,
        "output_tokens": 100,
    })
    ts.record({
        "ts": 2500.0,
        "task_id": "post_win",
        "task_category": "code_auditor",
        "selected_worker": "qwen3.5:4b-q4_K_M",
        "verification_status": "VERIFIED",
        "context_tokens": 9000,
        "output_tokens": 900,
    })
    report = generate_weekly_report(tmp_path)
    assert report["total_real_tasks"] == 1
    assert report["post_observation_events"] == 1
    assert report["token_semantics"]["cumulative_total_tokens"] == 1100


def test_efficiency_excludes_legacy_guards_and_partial_usage(tmp_path):
    from core.telemetry import task_efficiency

    store = TelemetryStore(tmp_path / "events.jsonl")
    store.record({"model_calls": 1, "verification_status": "VERIFIED"})
    store.record({"worker_metrics": {"model_calls": 0}})
    metrics = {"model_calls": 3, "measured_calls": 3, "retry_count": 1, "schema_calls": 1,
               "tool_calls_total": 2, "repeated_tool_calls": 1, "prompt": "DO_NOT_LOG"}
    event = {"project_id": "example", "worker_metrics": metrics, "context_tokens": 90, "output_tokens": 10}
    store.record({**event, "verification_status": "VERIFIED"})
    store.record({**event, "verification_status": "REJECTED"})
    store.record({**event, "project_id": "other", "worker_metrics": {"model_calls": 1}})
    rows = store.load_all()
    assert "DO_NOT_LOG" not in json.dumps(rows)
    report = task_efficiency(rows)
    assert report["uncounted_rows"] == report["zero_call_rows"] == 1
    summary = report["overall"]
    assert summary["tasks"] == 3 and summary["model_calls"] == 7
    assert summary["fully_metered"] == 2 and summary["verified_metered"] == 1
    assert summary["tokens_per_verified_result"] == 200
    assert summary["repeated_tool_calls"] == summary["retry_count"] == summary["schema_calls"] == 2
    assert len(report["by_project"]) == 2
    assert task_efficiency(rows[3:])["overall"]["tokens_per_verified_result"] is None

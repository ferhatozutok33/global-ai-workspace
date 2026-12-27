"""Lightweight local JSONL telemetry, 7-day observation window, Qwen learning dataset, offline routing evaluation, and weekly report."""
from __future__ import annotations

import json
import sqlite3
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .sandbox import redact_secret_text, sha256_short

FORBIDDEN_TELEMETRY_KEYS = {
    "prompt",
    "raw_prompt",
    "task_prompt",
    "messages",
    "source_code",
    "personal_messages",
    "api_key",
    "password",
    "secret",
    "token",
}
def _redact_text(val: Any) -> Any:
    if isinstance(val, str):
        return redact_secret_text(val, 300)
    if isinstance(val, dict):
        return {
            k: "[REDACTED_KEY]" if k.lower() in FORBIDDEN_TELEMETRY_KEYS else _redact_text(v)
            for k, v in val.items()
            if k.lower() not in FORBIDDEN_TELEMETRY_KEYS
        }
    if isinstance(val, list):
        return [_redact_text(x) for x in val[:20]]
    return val


def _anonymize_id(raw: str) -> str:
    return sha256_short(str(raw), 10)


def get_profile_versions(v4_root: Path) -> dict[str, str]:
    versions: dict[str, str] = {}
    for p in sorted((v4_root / "profiles").glob("*.json")):
        versions[p.stem] = sha256_short(p.read_bytes(), 12)
    return versions


class ObservationWindow:
    """Manages the 7-day real-usage data collection window without auto-mutating profiles."""

    def __init__(self, v4_root: Path):
        self.v4_root = v4_root
        self.path = v4_root / "state" / "observation_window.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def start_or_load(self, policy_version: str = "4.5.0", now_ts: float | None = None) -> dict[str, Any]:
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            ref_now = time.time() if now_ts is None else float(now_ts)
            ends_at = data.get("ends_at_ts")
            if isinstance(ends_at, (int, float)) and not isinstance(ends_at, bool):
                remaining = float(ends_at) - ref_now
                expired = remaining <= 0.0
                data["status"] = "COMPLETED" if expired else "ACTIVE"
                data["expired"] = expired
                data["remaining_sec"] = round(max(0.0, remaining), 1)
            else:
                data["status"] = "INVALID"
                data["expired"] = True
                data["remaining_sec"] = 0.0
            # Observation expiry never grants auto-mutation authority (read-only compute; disk file preserved).
            data["auto_mutation_enabled"] = False
            data["mutation_authorized"] = False
            return data
        now = datetime.now(timezone.utc)
        end = now + timedelta(days=7)
        data = {
            "status": "ACTIVE",
            "expired": False,
            "remaining_sec": float(7 * 86400),
            "started_at_ts": now.timestamp(),
            "ends_at_ts": end.timestamp(),
            "started_at_iso": now.isoformat(),
            "ends_at_iso": end.isoformat(),
            "duration_days": 7,
            "policy_version": policy_version,
            "profile_versions": get_profile_versions(self.v4_root),
            "auto_mutation_enabled": False,
            "mutation_authorized": False,
            "telemetry_scope": "V4 local worker, CLI routed tasks, and explicitly recorded tasks only; native host UI turns are unobservable unless explicitly logged.",
        }
        self.path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return data


class TelemetryStore:
    """Append-only local JSONL store for sanitized routing and execution telemetry."""

    def __init__(self, telemetry_path: Path):
        self.path = telemetry_path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, event: dict[str, Any]) -> dict[str, Any]:
        clean = _redact_text(event)
        metrics = clean.get("worker_metrics") or {}
        entry = {
            "ts": float(clean.get("ts") or time.time()),
            "anon_task_id": clean.get("anon_task_id") or _anonymize_id(str(clean.get("task_id", time.time_ns()))),
            "anon_project_id": clean.get("anon_project_id") or _anonymize_id(str(clean.get("project_id", "unknown"))),
            "task_category": clean.get("task_category") or "UNKNOWN",
            "complexity": clean.get("complexity") or "UNKNOWN",
            "risk_level": clean.get("risk_level") or "UNKNOWN",
            "supervisor": clean.get("supervisor") or "UNKNOWN",
            "selected_worker": clean.get("selected_worker") or "UNKNOWN",
            "execution_pattern": clean.get("execution_pattern") or "UNKNOWN",
            "reasoning_effort": clean.get("reasoning_effort") if clean.get("reasoning_effort") is not None else "UNKNOWN",
            "routing_reason": clean.get("routing_reason") or "",
            "escalated": bool(clean.get("escalated", False)),
            "escalation_reason": clean.get("escalation_reason") or "",
            "context_tokens": clean.get("context_tokens"),
            "output_tokens": clean.get("output_tokens"),
            "elapsed_sec": clean.get("elapsed_sec"),
            "load_sec": clean.get("load_sec"),
            "tool_calling_ok": clean.get("tool_calling_ok"),
            "structured_output_ok": clean.get("structured_output_ok"),
            "test_passed": clean.get("test_passed"),
            "verification_status": clean.get("verification_status") or "UNVERIFIED",
            "false_positive": int(clean.get("false_positive", 0)),
            "false_negative": int(clean.get("false_negative", 0)),
            "user_correction": bool(clean.get("user_correction", False)),
            "rework_count": int(clean.get("rework_count", 0)),
            "ram_avail_mb": clean.get("ram_avail_mb"),
            "vram_free_mb": clean.get("vram_free_mb"),
            "model_calls": int(metrics.get("model_calls", clean.get("model_calls", 0))),
            "counted_calls": "model_calls" in metrics,
            **{k: int(metrics.get(k, 0)) for k in (
                "retry_count", "schema_calls", "repeated_tool_calls", "tool_calls_total", "measured_calls"
            )},
            "unused_or_rejected": bool(clean.get("unused_or_rejected", False)),
            "reward": clean.get("reward"),
            "skill_version": clean.get("skill_version") or "UNKNOWN",
            "policy_version": clean.get("policy_version") or "4.5.0",
            "scope_note": clean.get("scope_note") or "v4_observed",
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def load_all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        rows = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        return rows


def task_efficiency(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Separate instrumented worker attempts from legacy estimates and zero-call guards."""
    counted = [r for r in records if r.get("counted_calls") is True]
    active = [r for r in counted if r["model_calls"] > 0]
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in active:
        groups.setdefault(row["anon_project_id"], []).append(row)

    def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
        measured = [r for r in rows if r.get("measured_calls") == r["model_calls"]
                    and isinstance(r.get("context_tokens"), int) and isinstance(r.get("output_tokens"), int)]
        verified = sum(r["verification_status"] == "VERIFIED" for r in measured)
        tokens = sum(r["context_tokens"] + r["output_tokens"] for r in measured)
        return {
            "tasks": len(rows), "fully_metered": len(measured), "verified_metered": verified,
            "metered_tokens": tokens if measured else None,
            "tokens_per_verified_result": round(tokens / verified, 1) if verified else None,
            **{k: sum(r.get(k, 0) for r in rows) for k in (
                "model_calls", "schema_calls", "retry_count", "tool_calls_total", "repeated_tool_calls"
            )},
        }

    return {
        "uncounted_rows": len(records) - len(counted), "zero_call_rows": len(counted) - len(active),
        "overall": summary(active),
        "by_project": {key: summary(rows) for key, rows in groups.items()},
    }


class QwenLearningStore:
    """Stores verified Qwen learning examples with GEPA-style actionable feedback (no unverified labels)."""

    VALID_KINDS = {
        "true_positive",
        "false_positive",
        "missed_bug",
        "wrong_severity",
        "unnecessary_tool_call",
        "context_overflow",
        "missing_evidence",
        "invalid_structured_output",
        "unnecessary_escalation",
        "valid_no_findings",
        "deterministic_tool_choice",
        "user_or_supervisor_correction",
    }

    def __init__(self, dataset_path: Path):
        self.path = dataset_path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def add_example(
        self,
        kind: str,
        task_type: str,
        prior_behavior: str,
        verified_outcome: str,
        root_cause: str,
        correct_behavior: str,
        actionable_feedback: str,
        qwen_profile: str,
        profile_version: str,
        is_verified: bool = True,
    ) -> dict[str, Any]:
        if not is_verified or verified_outcome.upper() == "UNVERIFIED":
            raise ValueError("Unverified model outputs cannot be added as Qwen learning labels")
        if kind not in self.VALID_KINDS:
            raise ValueError(f"Unsupported learning example kind: {kind}")
        entry = {
            "ts": time.time(),
            "kind": kind,
            "task_type": task_type,
            "prior_behavior": _redact_text(prior_behavior),
            "verified_outcome": verified_outcome,
            "root_cause": _redact_text(root_cause),
            "correct_behavior": _redact_text(correct_behavior),
            "actionable_feedback": _redact_text(actionable_feedback),
            "qwen_profile": qwen_profile,
            "profile_version": profile_version,
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def load_all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(ln) for ln in self.path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def evaluate_routing_offline(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Evaluate routing strategies strictly on observed telemetry without fabricating unseen model outcomes."""
    strategies = (
        "SINGLE-first",
        "Deterministic-first",
        "Local-first",
        "Selective Cascade",
        "Selective Critique",
        "Adaptive per-step",
    )
    if not records:
        return {
            "sample_count": 0,
            "sufficient_samples": False,
            "strategies": {s: {"observed_matches": 0, "verified_success_rate": None, "note": "no_observed_data"} for s in strategies},
        }

    pattern_map = {
        "SINGLE-first": {"SINGLE"},
        "Deterministic-first": {"DETERMINISTIC"},
        "Local-first": {"CASCADE", "SINGLE"},
        "Selective Cascade": {"CASCADE"},
        "Selective Critique": {"CRITIQUE"},
        "Adaptive per-step": {"DETERMINISTIC", "SINGLE", "CASCADE", "CRITIQUE"},
    }
    out: dict[str, Any] = {}
    for strat in strategies:
        matched = [
            r for r in records
            if r.get("execution_pattern") in pattern_map[strat]
            and (strat != "Local-first" or "qwen" in str(r.get("selected_worker", "")).lower())
        ]
        n = len(matched)
        unobserved = len(records) - n
        if n == 0:
            out[strat] = {
                "observed_matches": 0,
                "unobserved_counterfactuals": unobserved,
                "verified_success_rate": None,
                "escalation_rate": None,
                "unnecessary_escalations": None,
                "avg_latency_sec": None,
                "avg_model_calls": None,
                "useful_work_per_compute_sec": None,
                "note": "unobserved_counterfactual_no_api_assumption",
            }
            continue
        verified_ok = sum(1 for r in matched if r.get("verification_status") == "VERIFIED")
        esc = sum(1 for r in matched if r.get("escalated"))
        unnec_esc = sum(1 for r in matched if r.get("escalated") and r.get("verification_status") == "VERIFIED" and r.get("rework_count", 0) == 0 and "overflow" not in str(r.get("escalation_reason", "")))
        lats = [float(r["elapsed_sec"]) for r in matched if isinstance(r.get("elapsed_sec"), (int, float))]
        calls = [int(r["model_calls"]) for r in matched if r.get("counted_calls")]
        rework = sum(int(r.get("rework_count", 0)) for r in matched)
        fp = sum(int(r.get("false_positive", 0)) for r in matched)
        tot_lat = sum(lats)
        useful = verified_ok - 0.5 * fp
        out[strat] = {
            "observed_matches": n,
            "unobserved_counterfactuals": unobserved,
            "verified_success_rate": round(verified_ok / n, 3),
            "escalation_rate": round(esc / n, 3),
            "unnecessary_escalations": unnec_esc,
            "rework_total": rework,
            "avg_latency_sec": round(sum(lats) / len(lats), 3) if lats else None,
            "avg_model_calls": round(sum(calls) / len(calls), 2) if calls else None,
            "useful_work_per_compute_sec": round(useful / max(0.001, tot_lat), 4) if lats else None,
            "real_tokens_observed": sum(int(r.get("context_tokens") or 0) + int(r.get("output_tokens") or 0) for r in matched) or None,
        }
    return {
        "sample_count": len(records),
        "sufficient_samples": len(records) >= 10,
        "strategies": out,
    }


def generate_weekly_report(v4_root: Path) -> dict[str, Any]:
    """Produce a structured weekly learning report from local state without mutating profiles/policies."""
    win = ObservationWindow(v4_root).start_or_load()
    t_store = TelemetryStore(v4_root / "state" / "telemetry.jsonl")
    l_store = QwenLearningStore(v4_root / "state" / "qwen_learning.jsonl")
    records_all = t_store.load_all()
    learning_all = l_store.load_all()
    post_observation_events = 0
    if (
        win.get("status") == "COMPLETED"
        and isinstance(win.get("started_at_ts"), (int, float))
        and isinstance(win.get("ends_at_ts"), (int, float))
    ):
        start_ts = float(win["started_at_ts"])
        end_ts = float(win["ends_at_ts"])
        records = [r for r in records_all if isinstance(r.get("ts"), (int, float)) and start_ts <= float(r["ts"]) <= end_ts]
        post_observation_events = len(records_all) - len(records)
        learning = [l for l in learning_all if not isinstance(l.get("ts"), (int, float)) or start_ts <= float(l["ts"]) <= end_ts]
    else:
        records = records_all
        learning = learning_all
    n = len(records)

    by_cat: dict[str, int] = {}
    by_pat: dict[str, int] = {}
    by_sup: dict[str, int] = {}
    by_worker: dict[str, int] = {}
    esc_reasons: dict[str, int] = {}
    qwen_tasks = []
    qwen_by_prof: dict[str, dict[str, int]] = {}
    lats: list[float] = []
    ctx_toks: list[int] = []
    out_toks: list[int] = []

    for r in records:
        cat = r.get("task_category", "UNKNOWN")
        pat = r.get("execution_pattern", "UNKNOWN")
        sup = r.get("supervisor", "UNKNOWN")
        wrk = r.get("selected_worker", "UNKNOWN")
        by_cat[cat] = by_cat.get(cat, 0) + 1
        by_pat[pat] = by_pat.get(pat, 0) + 1
        by_sup[sup] = by_sup.get(sup, 0) + 1
        by_worker[wrk] = by_worker.get(wrk, 0) + 1
        if r.get("escalated") and r.get("escalation_reason"):
            er = str(r["escalation_reason"])
            esc_reasons[er] = esc_reasons.get(er, 0) + 1
        if "qwen" in str(wrk).lower():
            qwen_tasks.append(r)
            st = qwen_by_prof.setdefault(cat, {"total": 0, "verified": 0, "fp": 0, "fn": 0})
            st["total"] += 1
            if r.get("verification_status") == "VERIFIED":
                st["verified"] += 1
            st["fp"] += int(r.get("false_positive", 0))
            st["fn"] += int(r.get("false_negative", 0))
        if isinstance(r.get("elapsed_sec"), (int, float)):
            lats.append(float(r["elapsed_sec"]))
        if isinstance(r.get("context_tokens"), int):
            ctx_toks.append(r["context_tokens"])
        if isinstance(r.get("output_tokens"), int):
            out_toks.append(r["output_tokens"])

    qn = len(qwen_tasks)
    qwen_verified = sum(1 for r in qwen_tasks if r.get("verification_status") == "VERIFIED")
    unverified_cnt = sum(1 for r in records if r.get("verification_status") == "UNVERIFIED")
    fp_total = sum(int(r.get("false_positive", 0)) for r in records)
    fn_total = sum(int(r.get("false_negative", 0)) for r in records)
    user_corr = sum(1 for r in records if r.get("user_correction"))
    unused_rej = sum(1 for r in records if r.get("unused_or_rejected"))
    counted_calls = [int(r["model_calls"]) for r in records if r.get("counted_calls")]

    # Profile ranking
    sorted_profs = sorted(
        qwen_by_prof.items(),
        key=lambda kv: (kv[1]["verified"] / max(1, kv[1]["total"]), -kv[1]["fp"] - kv[1]["fn"]),
        reverse=True,
    )

    recommendations: list[str] = []
    if n < 10:
        recommendations.append("Insufficient sample size (<10 real tasks); continue 7-day observation before tuning thresholds.")
    if fp_total > 0:
        recommendations.append("Review false-positive examples in state/qwen_learning.jsonl before proposing profile rule updates.")

    guard_skips = sum(1 for r in records if str(r.get("selected_worker", "")) == "NONE_RESOURCE_GUARD")
    verified_tasks = sum(1 for r in records if r.get("verification_status") == "VERIFIED")
    rejected_tasks = sum(1 for r in records if r.get("verification_status") == "REJECTED")
    fp_events = sum(1 for r in records if int(r.get("false_positive", 0)) > 0)
    fn_events = sum(1 for r in records if int(r.get("false_negative", 0)) > 0)
    kanban_path = v4_root / "state" / "kanban.json"
    metrics_path = v4_root / "state" / "metrics.json"
    kanban_summary: dict[str, Any] = {}
    tier_counts = {"full": 0, "partial": 0, "failed": 0}
    if kanban_path.exists():
        kdata = json.loads(kanban_path.read_text(encoding="utf-8"))
        for t in kdata.get("tasks", []):
            st = str(t.get("state", "UNKNOWN"))
            kanban_summary[st] = kanban_summary.get(st, 0) + 1
            note = str(t.get("review_note") or "")
            if note.startswith("[full]"):
                tier_counts["full"] += 1
            elif note.startswith("[partial]"):
                tier_counts["partial"] += 1
            elif note.startswith("[failed]"):
                tier_counts["failed"] += 1
    reviewer_metrics: dict[str, Any] = {}
    reviewer_finding_metrics: dict[str, Any] = {}
    reviews_logged = 0
    metrics_totals: dict[str, Any] = {}
    if metrics_path.exists():
        mdata = json.loads(metrics_path.read_text(encoding="utf-8"))
        reviews_logged = len(mdata.get("reviews", []))
        reviewer_metrics = {
            "true_positives": mdata.get("true_positives", 0),
            "false_positives": mdata.get("false_positives", 0),
            "false_negatives": mdata.get("false_negatives", 0),
            "valid_no_findings": mdata.get("valid_no_findings", 0),
            "reviews_logged": reviews_logged,
        }
        reviewer_finding_metrics = {
            "true_positives": mdata.get("true_positives", 0),
            "false_positives": mdata.get("false_positives", 0),
            "false_negatives": mdata.get("false_negatives", 0),
            "valid_no_findings": mdata.get("valid_no_findings", 0),
        }
        metrics_totals = {
            "tasks_total": mdata.get("tasks_total", 0),
            "tasks_completed": mdata.get("tasks_completed", 0),
            "total_tokens": mdata.get("total_tokens", 0),
            "total_latency_sec": mdata.get("total_latency_sec", 0.0),
        }

    cum_ctx = sum(ctx_toks) if ctx_toks else 0
    cum_out = sum(out_toks) if out_toks else 0

    return {
        "observation_window": win,
        "post_observation_events": post_observation_events,
        "sample_sufficiency": "sufficient" if n >= 10 else f"insufficient_samples ({n}/10 minimum)",
        "total_real_tasks": n,
        "by_category": by_cat,
        "supervisor_distribution": by_sup,
        "worker_distribution": by_worker,
        "pattern_distribution": by_pat,
        "qwen_tasks_count": qn,
        "qwen_verified_success_rate": round(qwen_verified / qn, 3) if qn else None,
        "false_positives": fp_total,
        "false_negatives": fn_total,
        "unverified_tasks_count": unverified_cnt,
        "top_qwen_categories": sorted_profs[:3],
        "problematic_qwen_categories": [kv for kv in reversed(sorted_profs) if kv[1]["fp"] > 0 or kv[1]["fn"] > 0][:3],
        "unnecessary_or_rejected_tasks": unused_rej,
        "escalation_reasons": esc_reasons,
        "avg_latency_sec": round(sum(lats) / len(lats), 3) if lats else None,
        "median_latency_sec": round(statistics.median(lats), 3) if lats else None,
        "total_model_calls": sum(counted_calls) if counted_calls else None,
        "task_efficiency": task_efficiency(records),
        "measurable_context_tokens": sum(ctx_toks) if ctx_toks else None,
        "measurable_output_tokens": sum(out_toks) if out_toks else None,
        "task_level_breakdown": {
            "telemetry_events_total": n,
            "qwen_executed": qn,
            "resource_guard_skipped": guard_skips,
            "verified": verified_tasks,
            "rejected": rejected_tasks,
            "unverified": unverified_cnt,
            "kanban_reviewed_tiers": tier_counts,
            "kanban_by_state": kanban_summary,
            "reviews_logged": reviews_logged,
            "metrics_store_tasks_total": metrics_totals.get("tasks_total"),
            "metrics_store_tasks_completed": metrics_totals.get("tasks_completed"),
        },
        "finding_level_breakdown": {
            "telemetry_annotated": {
                "false_positive_sum": fp_total,
                "false_negative_sum": fn_total,
                "events_with_false_positive": fp_events,
                "events_with_false_negative": fn_events,
            },
            "supervisor_reviewer": reviewer_finding_metrics,
        },
        "token_semantics": {
            "cumulative_prompt_tokens": cum_ctx if ctx_toks else None,
            "cumulative_output_tokens": cum_out if out_toks else None,
            "cumulative_total_tokens": (cum_ctx + cum_out) if (ctx_toks or out_toks) else None,
            "max_task_cumulative_prompt_tokens": max(ctx_toks) if ctx_toks else None,
            "metrics_store_totals": metrics_totals,
            "note": (
                "telemetry.jsonl context_tokens reflects cumulative prompt tokens summed across "
                "all tool-calling steps per task, not instantaneous context-window occupancy; "
                "native host UI turns remain unobservable unless explicitly read from provider stores."
            ),
        },
        "user_corrections": user_corr,
        "learning_examples_count": len(learning),
        "reconciled_counts": {
            "telemetry_rows_total": n,
            "qwen_executed_tasks_total": qn,
            "resource_guard_skips": guard_skips,
            "kanban_by_state": kanban_summary,
            "kanban_reviewed_tiers": tier_counts,
            "reviewer_metrics": reviewer_metrics,
            "learning_examples_total": len(learning),
            "measurement_unit_note": (
                "telemetry.jsonl counts execution/skip events (including NONE_RESOURCE_GUARD); "
                "telemetry fp/fn reflect execution-time annotations (finding-level in Session 1), "
                "whereas metrics.json reflects post-hoc SupervisorReviewer task/finding verdicts and "
                "qwen_learning.jsonl counts granular verified learning examples (can exceed 1 per task)."
            ),
        },
        "offline_routing_comparison": evaluate_routing_offline(records),
        "recommended_profile_improvements": recommendations,
        "recommended_policy_improvements": [],
        "auto_applied": False,
        "uncertain_fields_requiring_more_data": [
            "provider_subscription_quota_consumption (host UI turns not observable from V4)",
            "counterfactual_untested_models",
        ],
    }


def _safe_nonneg_int(val: Any) -> int:
    if isinstance(val, bool) or val is None:
        return 0
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return 0


def summarize_antigravity_transcript(transcript_path: Path) -> dict[str, Any]:
    """Summarize Antigravity transcript.jsonl without double-counting reasoning tokens (included in output_tokens)."""
    if not transcript_path.exists():
        return {"status": "UNOBSERVABLE", "reason": "transcript_not_found"}
    uncached_in = cache_read = output_tok = calls = 0
    try:
        lines = transcript_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return {"status": "UNOBSERVABLE", "reason": f"read_error: {exc}"}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("type") == "PLANNER_RESPONSE":
            calls += 1
            uncached_in += _safe_nonneg_int(obj.get("input_tokens"))
            cache_read += _safe_nonneg_int(obj.get("cache_read_tokens"))
            output_tok += _safe_nonneg_int(obj.get("output_tokens"))
    if calls == 0:
        return {"status": "UNOBSERVABLE", "reason": "no_planner_responses"}
    return {
        "provider": "antigravity",
        "status": "OBSERVED",
        "calls": calls,
        "uncached_input_tokens": uncached_in,
        "cached_input_tokens": cache_read,
        "output_tokens_incl_reasoning": output_tok,
        "total_tokens": uncached_in + cache_read + output_tok,
        "reasoning_included_in_output": True,
    }


def summarize_codex_rollout(rollout_path: Path) -> dict[str, Any]:
    """Summarize Codex rollout JSONL using final total_token_usage (no reasoning double-count)."""
    if not rollout_path.exists():
        return {"status": "UNOBSERVABLE", "reason": "rollout_not_found"}
    final_tot: dict[str, Any] | None = None
    try:
        lines = rollout_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return {"status": "UNOBSERVABLE", "reason": f"read_error: {exc}"}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        payload = obj.get("payload")
        if isinstance(payload, dict) and payload.get("type") == "token_count":
            info = payload.get("info")
            if isinstance(info, dict) and isinstance(info.get("total_token_usage"), dict):
                final_tot = info["total_token_usage"]
    if not final_tot:
        return {"status": "UNOBSERVABLE", "reason": "no_token_count_events"}
    total_in = _safe_nonneg_int(final_tot.get("input_tokens"))
    cached_in = _safe_nonneg_int(final_tot.get("cached_input_tokens"))
    output_tok = _safe_nonneg_int(final_tot.get("output_tokens"))
    reasoning_tok = _safe_nonneg_int(final_tot.get("reasoning_output_tokens"))
    return {
        "provider": "codex",
        "status": "OBSERVED",
        "uncached_input_tokens": max(0, total_in - cached_in),
        "cached_input_tokens": cached_in,
        "output_tokens_incl_reasoning": output_tok,
        "reasoning_output_tokens": reasoning_tok,
        "total_tokens": total_in + output_tok,
        "reasoning_included_in_output": True,
    }


def summarize_opencode_session(opencode_db_path: Path, session_id: str) -> dict[str, Any]:
    """Summarize OpenCode session_v2 row in read-only mode (output excludes reasoning)."""
    if not opencode_db_path.exists():
        return {"status": "UNOBSERVABLE", "reason": "opencode_db_not_found"}
    uri = f"{opencode_db_path.resolve().as_uri()}?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT cost, tokens_input, tokens_output, tokens_reasoning, tokens_cache_read, tokens_cache_write "
                "FROM session_v2 WHERE id = ?",
                (session_id,),
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return {"status": "UNOBSERVABLE", "reason": f"sqlite_error: {exc}"}
    if row is None:
        return {"status": "UNOBSERVABLE", "reason": "session_not_found"}
    try:
        cost = float(row[0] or 0.0)
    except (TypeError, ValueError):
        cost = 0.0
    uncached_in = _safe_nonneg_int(row[1])
    out_tok = _safe_nonneg_int(row[2])
    reas_tok = _safe_nonneg_int(row[3])
    cache_read = _safe_nonneg_int(row[4])
    cache_write = _safe_nonneg_int(row[5])
    return {
        "provider": "opencode",
        "status": "OBSERVED",
        "uncached_input_tokens": uncached_in,
        "cached_input_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "output_tokens_excl_reasoning": out_tok,
        "reasoning_tokens": reas_tok,
        "total_tokens": uncached_in + cache_read + cache_write + out_tok + reas_tok,
        "cost_usd": cost,
        "reasoning_included_in_output": False,
    }

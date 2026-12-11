"""Lightweight local JSONL telemetry, 7-day observation window, Qwen learning dataset, offline routing evaluation, and weekly report."""
from __future__ import annotations

import hashlib
import json
import re
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SEVEN_DAYS_SEC = 7 * 86400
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
SECRET_VALUE_PATTERNS = [
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{16,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{12,}"),
]


def _redact_text(val: Any) -> Any:
    if isinstance(val, str):
        out = val
        for pat in SECRET_VALUE_PATTERNS:
            out = pat.sub("[REDACTED_SECRET]", out)
        return out[:300]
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
    return hashlib.sha256(str(raw).encode("utf-8")).hexdigest()[:10]


def get_profile_versions(v4_root: Path) -> dict[str, str]:
    versions: dict[str, str] = {}
    for p in sorted((v4_root / "profiles").glob("*.json")):
        versions[p.stem] = hashlib.sha256(p.read_bytes()).hexdigest()[:12]
    return versions


class ObservationWindow:
    """Manages the 7-day real-usage data collection window without auto-mutating profiles."""

    def __init__(self, v4_root: Path):
        self.v4_root = v4_root
        self.path = v4_root / "state" / "observation_window.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def start_or_load(self, policy_version: str = "4.5.0") -> dict[str, Any]:
        if self.path.exists():
            return json.loads(self.path.read_text(encoding="utf-8"))
        now = datetime.now(timezone.utc)
        end = now + timedelta(days=7)
        data = {
            "status": "ACTIVE",
            "started_at_ts": now.timestamp(),
            "ends_at_ts": end.timestamp(),
            "started_at_iso": now.isoformat(),
            "ends_at_iso": end.isoformat(),
            "duration_days": 7,
            "policy_version": policy_version,
            "profile_versions": get_profile_versions(self.v4_root),
            "auto_mutation_enabled": False,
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
            "model_calls": int(clean.get("model_calls", 0)),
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
        calls = [int(r.get("model_calls", 0)) for r in matched]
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
            "avg_model_calls": round(sum(calls) / n, 2),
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
    records = t_store.load_all()
    learning = l_store.load_all()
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
    tot_calls = sum(int(r.get("model_calls", 0)) for r in records)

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
    if metrics_path.exists():
        mdata = json.loads(metrics_path.read_text(encoding="utf-8"))
        reviewer_metrics = {
            "true_positives": mdata.get("true_positives", 0),
            "false_positives": mdata.get("false_positives", 0),
            "false_negatives": mdata.get("false_negatives", 0),
            "valid_no_findings": mdata.get("valid_no_findings", 0),
            "reviews_logged": len(mdata.get("reviews", [])),
        }

    return {
        "observation_window": win,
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
        "total_model_calls": tot_calls,
        "measurable_context_tokens": sum(ctx_toks) if ctx_toks else None,
        "measurable_output_tokens": sum(out_toks) if out_toks else None,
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

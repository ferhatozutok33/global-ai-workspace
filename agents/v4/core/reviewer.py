"""Supervisor review & anti-reward-hacking performance metrics store."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from .kanban import KanbanStore

DEFAULT_METRICS = {
    "true_positives": 0,
    "false_positives": 0,
    "false_negatives": 0,
    "duplicate_findings": 0,
    "valid_no_findings": 0,
    "tasks_total": 0,
    "tasks_completed": 0,
    "tool_calls_total": 0,
    "tool_calls_ok": 0,
    "schema_checks_total": 0,
    "schema_checks_ok": 0,
    "total_latency_sec": 0.0,
    "total_tokens": 0,
    "escalations": 0,
    "reviews": [],
}


class SupervisorReviewer:
    """Allows Codex/authorized verifier to verify/reject findings and record metrics."""

    def __init__(self, metrics_path: Path, kanban: KanbanStore):
        self.metrics_path = metrics_path
        self.kanban = kanban
        self.metrics_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.metrics_path.exists():
            self._save(dict(DEFAULT_METRICS))

    def _load(self) -> dict[str, Any]:
        return json.loads(self.metrics_path.read_text(encoding="utf-8"))

    def _save(self, data: dict[str, Any]) -> None:
        tmp = self.metrics_path.with_name(f"{self.metrics_path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.metrics_path)

    def record_execution(self, result: dict[str, Any]) -> None:
        with self.kanban._file_lock():
            m = self._load()
            met = result.get("metrics", {})
            m["tasks_total"] += 1
            if result.get("status") == "COMPLETED":
                m["tasks_completed"] += 1
            if result.get("escalate"):
                m["escalations"] += 1
            m["tool_calls_total"] += int(met.get("tool_calls_total", 0))
            m["tool_calls_ok"] += int(met.get("tool_calls_ok", 0))
            m["schema_checks_total"] += 1
            if met.get("schema_valid"):
                m["schema_checks_ok"] += 1
            m["total_latency_sec"] = round(m["total_latency_sec"] + float(met.get("latency_sec", 0.0)), 3)
            m["total_tokens"] += int(met.get("tokens", 0))
            self._save(m)

    def review_task(
        self,
        task_id: str,
        verdict: str,
        note: str,
        false_negatives: int = 0,
        reviewer_provider: str = "",
        router: Any = None,
    ) -> dict[str, Any]:
        """Verdict must be one of: true_positive, false_positive, duplicate, valid_no_findings."""
        if router is not None and reviewer_provider:
            router.assert_dispatch_allowed(target_provider=reviewer_provider, role="reviewer", is_background=False)
        if verdict not in {"true_positive", "false_positive", "duplicate", "valid_no_findings"}:
            raise ValueError(f"Unsupported verdict: {verdict}")
        with self.kanban._file_lock():
            m = self._load()
            if verdict == "true_positive":
                m["true_positives"] += 1
                new_state = "Verified"
            elif verdict == "valid_no_findings":
                m["valid_no_findings"] += 1
                new_state = "Verified"
            elif verdict == "duplicate":
                m["duplicate_findings"] += 1
                new_state = "Rejected"
            else:
                m["false_positives"] += 1
                new_state = "Rejected"

            if false_negatives > 0:
                m["false_negatives"] += int(false_negatives)

            m["reviews"].append({
                "task_id": task_id,
                "verdict": verdict,
                "note": note,
                "ts": time.time(),
            })
            self._save(m)
        updated = self.kanban.transition(task_id, new_state, review_note=note)
        return {"task": updated, "summary": self.summary()}

    def summary(self) -> dict[str, Any]:
        m = self._load()
        useful_work = m["true_positives"] + m["valid_no_findings"] - 0.5 * m["false_positives"] - 0.25 * m["duplicate_findings"]
        lat = max(0.001, m["total_latency_sec"])
        return {
            "true_positives": m["true_positives"],
            "false_positives": m["false_positives"],
            "false_negatives": m["false_negatives"],
            "duplicate_findings": m["duplicate_findings"],
            "valid_no_findings": m["valid_no_findings"],
            "task_completion_rate": round(m["tasks_completed"] / max(1, m["tasks_total"]), 3),
            "tool_calling_success_rate": round(m["tool_calls_ok"] / max(1, m["tool_calls_total"]), 3),
            "json_schema_validation_rate": round(m["schema_checks_ok"] / max(1, m["schema_checks_total"]), 3),
            "escalation_rate": round(m["escalations"] / max(1, m["tasks_total"]), 3),
            "total_latency_sec": m["total_latency_sec"],
            "total_tokens": m["total_tokens"],
            "verified_useful_work_per_compute_sec": round(useful_work / lat, 4),
        }

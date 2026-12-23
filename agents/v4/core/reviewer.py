"""Supervisor review & anti-reward-hacking performance metrics store."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .kanban import KanbanStore
from .routing import evaluate_decision_gate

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
        actor_role: str = "supervisor",
        evidence_verified: bool = True,
        approval_source: str | None = None,
    ) -> dict[str, Any]:
        """Verdict must be one of: true_positive, false_positive, duplicate, valid_no_findings."""
        dg = evaluate_decision_gate(
            "test_validation",
            actor_role=actor_role,
            approval_source=approval_source,
            evidence_verified=evidence_verified,
            expected_scope=task_id,
        )
        if not dg["allowed"]:
            raise PermissionError(f"Decision gate blocked test_validation: {dg['reason']}")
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

    def _review_cache(self) -> "ReviewCache":
        return ReviewCache(self.metrics_path.parent / "review_cache.json")

    def check_review_cache(
        self,
        *,
        base_revision: str,
        diff_hash: str,
        scope: str | list[str],
        policy_version: str,
        reviewer_model: str = "opencode/deepseek-v4.1-flash-free",
        artifact_kind: str = "code",
        force: bool = False,
    ) -> dict[str, Any]:
        return self._review_cache().check_valid(
            base_revision=base_revision,
            diff_hash=diff_hash,
            scope=scope,
            policy_version=policy_version,
            reviewer_model=reviewer_model,
            artifact_kind=artifact_kind,
            force=force,
        )

    def record_review_cache(
        self,
        *,
        base_revision: str,
        diff_hash: str,
        scope: str | list[str],
        policy_version: str,
        verdict: str,
        findings_count: int,
        reviewer_model: str = "opencode/deepseek-v4.1-flash-free",
        artifact_kind: str = "code",
        verified: bool = True,
        paid_fallback_used: bool = False,
        provider: str = "",
        variant: str = "",
        review_session_id: str = "",
        findings: list[dict[str, Any]] | None = None,
        expert_review_model: str = "",
        expert_review_session_id: str = "",
        expert_review_verified: bool = False,
        project_id: str = "",
    ) -> dict[str, Any]:
        return self._review_cache().record(
            base_revision=base_revision,
            diff_hash=diff_hash,
            scope=scope,
            policy_version=policy_version,
            verdict=verdict,
            findings_count=findings_count,
            reviewer_model=reviewer_model,
            artifact_kind=artifact_kind,
            verified=verified,
            paid_fallback_used=paid_fallback_used,
            provider=provider,
            variant=variant,
            review_session_id=review_session_id,
            findings=findings,
            expert_review_model=expert_review_model,
            expert_review_session_id=expert_review_session_id,
            expert_review_verified=expert_review_verified,
            project_id=project_id,
        )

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


DESIGN_SEVERITIES = ("BLOCKING", "HIGH", "MEDIUM", "LOW")
VALID_FINDING_STATUSES = ("pending", "confirmed", "false_positive", "duplicate")
VALID_ARTIFACT_KINDS = ("code", "design_plan")
ACCEPTED_DESIGN_VERDICTS = ("PASS", "APPROVED", "NO_FINDINGS")
SKIPPED_DESIGN_VERDICT = "SKIPPED_FREE_UNAVAILABLE"
APPROVED_FREE_DESIGN_PROVIDER = "opencode"
_TIER_RANK = {"trivial": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
_WRITE_FORBID_TOKENS = ("edit_source_code", "write_files")
_WRITE_TOOL_TOKENS = ("write_file", "edit_file", "apply_patch", "run_command", "run_shell")


def is_profile_read_only(profile: dict[str, Any] | None) -> bool:
    """Derive fail-closed read-only status from actual profile contract (edit_source_code / write_files)."""
    if not isinstance(profile, dict):
        return False
    forbidden = {str(a).strip().lower() for a in profile.get("forbidden_actions", [])}
    allowed_tools = {str(t).strip().lower() for t in profile.get("allowed_tools", [])}
    if allowed_tools & set(_WRITE_TOOL_TOKENS):
        return False
    return bool(forbidden & set(_WRITE_FORBID_TOKENS))


def max_severity_tier(a: str, b: str) -> str:
    """Return the higher severity/complexity tier between two values."""
    sa = str(a or "low").strip().lower()
    sb = str(b or "low").strip().lower()
    ra = _TIER_RANK.get(sa, 1)
    rb = _TIER_RANK.get(sb, 1)
    return sa if ra >= rb else sb


def _validate_artifact_kind(artifact_kind: str) -> str:
    kind = str(artifact_kind or "code").strip().lower()
    if kind not in VALID_ARTIFACT_KINDS:
        raise ValueError(f"Unsupported artifact_kind: {artifact_kind!r}")
    return kind


def compute_review_cache_key(
    base_revision: str,
    diff_hash: str,
    scope: str | list[str],
    policy_version: str,
    reviewer_model: str = "opencode/deepseek-v4.1-flash-free",
    artifact_kind: str = "code",
    project_id: str = "",
) -> str:
    """Deterministic SHA-256 key for DeepSeek/expert review deduplication."""
    kind = _validate_artifact_kind(artifact_kind)
    norm_scope = _normalize_scope_list(scope) if kind == "design_plan" else (
        sorted(str(x).replace("\\", "/") for x in scope) if isinstance(scope, list) else str(scope).replace("\\", "/")
    )
    key_obj: dict[str, Any] = {
        "base_revision": str(base_revision),
        "diff_hash": str(diff_hash),
        "scope": norm_scope,
        "policy_version": str(policy_version),
        "reviewer_model": str(reviewer_model),
    }
    # Preserve exact legacy SHA-256 keys for code review entries.
    if kind != "code":
        key_obj["artifact_kind"] = kind
        if str(project_id or "").strip():
            key_obj["project_id"] = str(project_id).strip()
    payload = json.dumps(key_obj, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def compute_plan_scope_delta(
    previous_plan_scopes: dict[str, str],
    current_plan_scopes: dict[str, str],
) -> dict[str, list[str]]:
    """Return added, modified, unchanged, and removed plan scopes for targeted re-review."""
    prev = {str(k).replace("\\", "/"): str(v) for k, v in (previous_plan_scopes or {}).items()}
    curr = {str(k).replace("\\", "/"): str(v) for k, v in (current_plan_scopes or {}).items()}
    added = sorted(k for k in curr if k not in prev)
    modified = sorted(k for k in curr if k in prev and prev[k] != curr[k])
    unchanged = sorted(k for k in curr if k in prev and prev[k] == curr[k])
    removed = sorted(k for k in prev if k not in curr)
    return {
        "affected_scopes": sorted(added + modified),
        "added_scopes": added,
        "modified_scopes": modified,
        "unchanged_scopes": unchanged,
        "removed_scopes": removed,
    }


def evaluate_design_review_gate(
    findings: list[dict[str, Any]] | None = None,
    *,
    deepseek_available: bool = True,
    expert_review_required: bool = False,
    expert_review_done: bool = False,
) -> dict[str, Any]:
    """Deterministic Supervisor verification gate for pre-code design review findings.

    Ordering is fail-closed:
      1. Pending/unverified findings ALWAYS block implementation.
      2. Confirmed BLOCKING/HIGH findings require plan revision.
      3. Required expert review must finish before implementation.
      4. Unavailable free DeepSeek skips review cleanly with NO paid fallback.
      5. Otherwise implementation may proceed (MEDIUM/LOW confirmed notes kept).
    """
    items = findings
    if items is not None and not isinstance(items, list):
        raise ValueError("findings must be a list of dicts or None")
    counts = {
        "blocking_confirmed": 0,
        "high_confirmed": 0,
        "medium_confirmed": 0,
        "low_confirmed": 0,
        "pending_count": 0,
        "false_positives": 0,
        "duplicate_findings": 0,
    }
    blocking_reasons: list[str] = []

    for idx, f in enumerate(items or []):
        if not isinstance(f, dict):
            raise ValueError(f"Finding at index {idx} must be a dict")
        sev = str(f.get("severity", "")).strip().upper()
        if sev not in DESIGN_SEVERITIES:
            raise ValueError(f"Unsupported finding severity at index {idx}: {sev!r}")
        st_raw = f.get("verified_status")
        st = "pending" if st_raw is None or str(st_raw).strip() == "" else str(st_raw).strip().lower()
        if st not in VALID_FINDING_STATUSES:
            raise ValueError(f"Unsupported finding verified_status at index {idx}: {st!r}")
        if st == "pending":
            counts["pending_count"] += 1
        elif st == "false_positive":
            counts["false_positives"] += 1
        elif st == "duplicate":
            counts["duplicate_findings"] += 1
        else:
            counts[f"{sev.lower()}_confirmed"] += 1

    review_executed = bool(deepseek_available and items is not None)
    if counts["pending_count"] > 0:
        status = "NEEDS_SUPERVISOR_VERIFICATION"
        ready = False
        blocking_reasons.append("unverified_findings_pending")
    elif counts["blocking_confirmed"] > 0 or counts["high_confirmed"] > 0:
        status = "PLAN_REVISION_REQUIRED"
        ready = False
        if counts["blocking_confirmed"] > 0:
            blocking_reasons.append("confirmed_blocking_findings")
        if counts["high_confirmed"] > 0:
            blocking_reasons.append("confirmed_high_findings")
    elif expert_review_required and not expert_review_done:
        status = "EXPERT_REVIEW_REQUIRED"
        ready = False
        blocking_reasons.append("expert_review_incomplete")
    elif not deepseek_available:
        status = "SKIPPED_FREE_UNAVAILABLE"
        ready = True
    elif not review_executed:
        status = "NEEDS_DESIGN_REVIEW"
        ready = False
        blocking_reasons.append("design_review_not_executed")
    else:
        status = "READY_FOR_IMPLEMENTATION"
        ready = True

    return {
        "status": status,
        "ready_for_implementation": ready,
        "review_executed": review_executed,
        "deepseek_status": "AVAILABLE" if deepseek_available else "SKIPPED_FREE_UNAVAILABLE",
        "paid_fallback_used": False,
        "expert_review_required": bool(expert_review_required),
        "expert_review_done": bool(expert_review_done),
        "blocking_reasons": blocking_reasons,
        **counts,
    }


def _normalize_scope_list(scope: str | list[str] | None) -> list[str]:
    if scope is None:
        return []
    if isinstance(scope, list):
        return sorted({str(x).replace("\\", "/").strip() for x in scope if str(x).strip()})
    val = str(scope).replace("\\", "/").strip()
    return [val] if val else []


def enforce_pre_execution_design_gate(
    router: Any,
    design_review_context: dict[str, Any] | None = None,
    *,
    review_cache: "ReviewCache | None" = None,
    trusted_project_id: str | None = None,
    trusted_base_revision: str | None = None,
    trusted_policy_version: str | None = None,
    trusted_plan_hash: str | None = None,
    trusted_execution_scope: str | list[str] | None = None,
) -> dict[str, Any]:
    """Shared fail-closed pre-execution gate for V4 workers and GoalRunner.

    Security-hardened F2/F5 contract (DeepSeek findings 1-12):
      - Caller-supplied `review_cache_path` is IGNORED (only trusted injected
        `review_cache` is accepted).
      - `expected_provider` is ALWAYS derived from approved free provider
        (`APPROVED_FREE_DESIGN_PROVIDER` / router plan), never caller context.
      - `att_spec.scope` can NEVER narrow top-level `ctx.scope`,
        `ctx.execution_scope`, or `trusted_execution_scope`.
      - `covers_revised_plan` bypass is removed; any non-empty `scope_delta`
        invalidates old attestation.
      - `project_id` MUST come from `trusted_project_id` (or fail-closed when
        missing/mismatched); `att_spec.project_id` cannot override it.
      - Verdict MUST be in strict whitelist (`PASS`, `APPROVED`, `NO_FINDINGS`,
        or `SKIPPED_FREE_UNAVAILABLE`).
      - Freshness tuple (`base_revision`, `plan_hash`, `policy_version`) must
        match trusted runtime values when provided (no stale replay).
    """
    if design_review_context is None:
        return {
            "allowed": True,
            "design_review": {"required": False, "status": "SKIPPED_NO_CONTEXT", "paid_fallback_allowed": False},
            "gate": None,
            "scope_delta": None,
            "attestation": None,
        }
    if not isinstance(design_review_context, dict) or not design_review_context:
        return {
            "allowed": False,
            "design_review": {"required": True, "status": "INVALID_DESIGN_REVIEW_CONTEXT", "paid_fallback_allowed": False},
            "gate": {
                "status": "INVALID_DESIGN_REVIEW_CONTEXT",
                "ready_for_implementation": False,
                "review_executed": False,
                "paid_fallback_used": False,
                "blocking_reasons": ["empty_or_invalid_design_review_context"],
            },
            "scope_delta": None,
            "attestation": {"valid": False, "reason": "empty_or_invalid_context"},
        }

    ctx = design_review_context
    plan = router.plan_design_review(
        task_category=str(ctx.get("task_category", "coding")),
        complexity=str(ctx.get("complexity", "medium")),
        risk_level=str(ctx.get("risk_level", "medium")),
        deterministic_capable=bool(ctx.get("deterministic_capable", False)),
        requires_write=bool(ctx.get("requires_write", True)),
        architectural_change=bool(ctx.get("architectural_change", False)),
        deepseek_available=True,
    )

    scope_delta = None
    if "previous_plan_scopes" in ctx or "current_plan_scopes" in ctx:
        scope_delta = compute_plan_scope_delta(
            ctx.get("previous_plan_scopes") or {},
            ctx.get("current_plan_scopes") or {},
        )

    if not plan.get("required"):
        return {
            "allowed": True,
            "design_review": plan,
            "gate": None,
            "scope_delta": scope_delta,
            "attestation": None,
        }

    # Finding #1: Accept ONLY explicitly injected trusted ReviewCache.
    # Never load arbitrary caller-supplied ctx["review_cache_path"].
    rc = review_cache
    if rc is None:
        return {
            "allowed": False,
            "design_review": plan,
            "gate": {
                "status": "INVALID_OR_MISSING_ATTESTATION",
                "ready_for_implementation": False,
                "review_executed": False,
                "paid_fallback_used": False,
                "blocking_reasons": ["trusted_review_cache_required"],
            },
            "scope_delta": scope_delta,
            "attestation": {"valid": False, "reason": "missing_trusted_review_cache"},
        }

    att_spec = ctx.get("attestation") if isinstance(ctx.get("attestation"), dict) else {}

    # Finding #4: Any plan scope change strictly invalidates prior attestation (no covers_revised_plan bypass).
    if scope_delta and scope_delta.get("affected_scopes"):
        att_result = {
            "valid": False,
            "status": "STALE_REVIEW_ATTESTATION",
            "reason": "plan_changed_rereview_required",
            "affected_scopes": scope_delta["affected_scopes"],
        }
        return {
            "allowed": False,
            "design_review": plan,
            "gate": {
                "status": "STALE_REVIEW_ATTESTATION",
                "ready_for_implementation": False,
                "review_executed": False,
                "paid_fallback_used": False,
                "blocking_reasons": ["plan_changed_rereview_required"],
            },
            "scope_delta": scope_delta,
            "attestation": att_result,
        }

    # Finding #5: project_id MUST come from trusted runtime; never allow att_spec override or empty bypass.
    expected_project_id = str(trusted_project_id or "").strip()
    if not expected_project_id:
        return {
            "allowed": False,
            "design_review": plan,
            "gate": {
                "status": "CROSS_PROJECT_ATTESTATION",
                "ready_for_implementation": False,
                "review_executed": False,
                "paid_fallback_used": False,
                "blocking_reasons": ["missing_trusted_project_id"],
            },
            "scope_delta": scope_delta,
            "attestation": {"valid": False, "status": "CROSS_PROJECT_ATTESTATION", "reason": "missing_trusted_project_id"},
        }
    claimed_pid = str(att_spec.get("project_id") or "").strip()
    if claimed_pid and claimed_pid != expected_project_id:
        return {
            "allowed": False,
            "design_review": plan,
            "gate": {
                "status": "CROSS_PROJECT_ATTESTATION",
                "ready_for_implementation": False,
                "review_executed": False,
                "paid_fallback_used": False,
                "blocking_reasons": ["project_id_override_rejected"],
            },
            "scope_delta": scope_delta,
            "attestation": {"valid": False, "status": "CROSS_PROJECT_ATTESTATION", "reason": "project_id_override_rejected"},
        }

    # Finding #7: Trusted runtime freshness values cannot be overridden by att_spec.
    def _resolve_freshness(trusted_val: str | None, top_val: Any, nested_val: Any, field: str) -> tuple[str, str]:
        t = str(trusted_val or "").strip()
        c = str(top_val or "").strip()
        n = str(nested_val or "").strip()
        if t:
            if (n and n != t) or (c and c != t):
                return "", f"{field}_override_mismatch"
            return t, ""
        if c and n and c != n:
            return "", f"{field}_conflict"
        return (c or n), ""

    base_rev, err = _resolve_freshness(trusted_base_revision, ctx.get("base_revision"), att_spec.get("base_revision"), "base_revision")
    if not err:
        plan_hash, err = _resolve_freshness(trusted_plan_hash, ctx.get("plan_hash"), att_spec.get("plan_hash"), "plan_hash")
    else:
        plan_hash = ""
    default_pol = str(getattr(router, "policy", {}).get("policy_version") or "").strip()
    eff_trusted_pol = trusted_policy_version if trusted_policy_version is not None else default_pol
    if not err:
        policy_ver, err = _resolve_freshness(eff_trusted_pol, ctx.get("policy_version"), att_spec.get("policy_version"), "policy_version")
    else:
        policy_ver = ""
    if err:
        return {
            "allowed": False,
            "design_review": plan,
            "gate": {
                "status": "STALE_REVIEW_ATTESTATION",
                "ready_for_implementation": False,
                "review_executed": False,
                "paid_fallback_used": False,
                "blocking_reasons": [err],
            },
            "scope_delta": scope_delta,
            "attestation": {"valid": False, "status": "STALE_REVIEW_ATTESTATION", "reason": err},
        }

    # Finding #3: Attestation scope can NEVER narrow top-level/execution/trusted scope.
    union_exec_scope = sorted(
        set(_normalize_scope_list(trusted_execution_scope))
        | set(_normalize_scope_list(ctx.get("execution_scope")))
        | set(_normalize_scope_list(ctx.get("scope")))
        | set(_normalize_scope_list(att_spec.get("scope")))
    )
    lookup_scope = _normalize_scope_list(att_spec.get("scope") if "scope" in att_spec else union_exec_scope)

    # Finding #2: expected_provider ALWAYS comes from approved free provider / trusted router plan.
    expected_model = str(plan.get("primary_reviewer") or "opencode/deepseek-v4.1-flash-free")
    expected_provider = str(plan.get("primary_provider") or APPROVED_FREE_DESIGN_PROVIDER)
    expected_variant = str((plan.get("reviewer_options") or {}).get("variant") or "high")
    expert_req = bool(plan.get("expert_review_required", False))
    expected_expert = str(plan.get("expert_reviewer") or "gemini-4-neon")

    att_result = rc.verify_design_plan_attestation(
        base_revision=base_rev,
        plan_hash=plan_hash,
        scope=lookup_scope,
        execution_scope=union_exec_scope,
        policy_version=policy_ver,
        expected_model=expected_model,
        expected_provider=expected_provider,
        expected_variant=expected_variant,
        expert_review_required=expert_req,
        expected_expert_model=expected_expert,
        expected_project_id=expected_project_id,
    )
    if not att_result.get("valid"):
        gate_status = str(att_result.get("status") or "INVALID_OR_MISSING_ATTESTATION")
        return {
            "allowed": False,
            "design_review": plan,
            "gate": {
                "status": gate_status,
                "ready_for_implementation": False,
                "review_executed": False,
                "paid_fallback_used": False,
                "blocking_reasons": [str(att_result.get("reason") or "invalid_attestation")],
            },
            "scope_delta": scope_delta,
            "attestation": att_result,
        }

    entry = att_result["entry"]
    attested_verdict = str(entry.get("verdict") or "").strip().upper()
    attested_deepseek_available = attested_verdict != SKIPPED_DESIGN_VERDICT
    attested_findings = entry.get("findings")
    attested_expert_done = bool(
        entry.get("expert_review_verified")
        and entry.get("expert_review_session_id")
        and entry.get("expert_review_model") == expected_expert
    )

    try:
        gate = evaluate_design_review_gate(
            attested_findings,
            deepseek_available=attested_deepseek_available,
            expert_review_required=expert_req,
            expert_review_done=attested_expert_done,
        )
    except ValueError as exc:
        gate = {
            "status": "INVALID_FINDINGS",
            "ready_for_implementation": False,
            "review_executed": False,
            "paid_fallback_used": False,
            "blocking_reasons": ["invalid_findings_schema"],
            "error": str(exc),
        }
    return {
        "allowed": bool(gate.get("ready_for_implementation")),
        "design_review": plan,
        "gate": gate,
        "scope_delta": scope_delta,
        "attestation": att_result,
    }


class ReviewCache:
    """Lightweight deterministic review cache preventing duplicate reviews of unchanged diffs."""

    _thread_lock = threading.Lock()

    def __init__(self, cache_path: Path):
        self.cache_path = cache_path
        self.lock_path = cache_path.with_suffix(".lock")
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        with self._cache_lock():
            if not self.cache_path.exists():
                self._save({"entries": {}})

    @contextmanager
    def _cache_lock(self, timeout_sec: float = 5.0, stale_sec: float = 10.0):
        with self._thread_lock:
            token = f"{os.getpid()}:{time.monotonic_ns()}"
            deadline = time.monotonic() + timeout_sec
            while True:
                try:
                    fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    try:
                        os.write(fd, token.encode("utf-8"))
                    except BaseException:
                        os.close(fd)
                        self.lock_path.unlink(missing_ok=True)
                        raise
                    os.close(fd)
                    break
                except FileExistsError:
                    try:
                        st = self.lock_path.stat()
                        age = time.time() - st.st_mtime
                        if age > stale_sec:
                            try:
                                stale_tok = self.lock_path.read_text(encoding="utf-8")
                            except OSError:
                                stale_tok = None
                            if self.lock_path.exists() and (stale_tok is None or self.lock_path.read_text(encoding="utf-8") == stale_tok):
                                self.lock_path.unlink(missing_ok=True)
                            continue
                    except FileNotFoundError:
                        continue
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for review cache lock: {self.lock_path}")
                    time.sleep(0.02)
            try:
                yield
            finally:
                try:
                    if self.lock_path.exists() and self.lock_path.read_text(encoding="utf-8") == token:
                        self.lock_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _load(self) -> dict[str, Any]:
        return json.loads(self.cache_path.read_text(encoding="utf-8"))

    def _save(self, data: dict[str, Any]) -> None:
        fd, tmp_name = tempfile.mkstemp(prefix=f"{self.cache_path.name}.", suffix=".tmp", dir=str(self.cache_path.parent))
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            os.replace(tmp, self.cache_path)
        finally:
            tmp.unlink(missing_ok=True)

    def check_valid(
        self,
        *,
        base_revision: str,
        diff_hash: str,
        scope: str | list[str],
        policy_version: str,
        reviewer_model: str = "opencode/deepseek-v4.1-flash-free",
        artifact_kind: str = "code",
        force: bool = False,
    ) -> dict[str, Any]:
        kind = _validate_artifact_kind(artifact_kind)
        key = compute_review_cache_key(base_revision, diff_hash, scope, policy_version, reviewer_model, artifact_kind=kind)
        if force:
            return {"hit": False, "key": key, "reason": "forced_recheck"}
        with self._cache_lock():
            entries = self._load().get("entries", {})
        entry = entries.get(key)
        if not isinstance(entry, dict) or not entry.get("verified", False):
            return {"hit": False, "key": key, "reason": "cache_miss_or_unverified"}
        if (
            entry.get("base_revision") != str(base_revision)
            or entry.get("diff_hash") != str(diff_hash)
            or entry.get("policy_version") != str(policy_version)
            or entry.get("reviewer_model") != str(reviewer_model)
            or entry.get("artifact_kind", "code") != kind
        ):
            return {"hit": False, "key": key, "reason": "metadata_mismatch"}
        return {"hit": True, "key": key, "entry": entry, "reason": "verified_unchanged_diff"}

    def record(
        self,
        *,
        base_revision: str,
        diff_hash: str,
        scope: str | list[str],
        policy_version: str,
        verdict: str,
        findings_count: int,
        reviewer_model: str = "opencode/deepseek-v4.1-flash-free",
        artifact_kind: str = "code",
        verified: bool = True,
        paid_fallback_used: bool = False,
        provider: str = "",
        variant: str = "",
        review_session_id: str = "",
        findings: list[dict[str, Any]] | None = None,
        expert_review_model: str = "",
        expert_review_session_id: str = "",
        expert_review_verified: bool = False,
        project_id: str = "",
    ) -> dict[str, Any]:
        if paid_fallback_used:
            raise ValueError("Paid fallback is strictly prohibited for review cache recording")
        kind = _validate_artifact_kind(artifact_kind)
        key_scope = _normalize_scope_list(scope) if kind == "design_plan" else scope
        key = compute_review_cache_key(
            base_revision, diff_hash, key_scope, policy_version, reviewer_model, artifact_kind=kind, project_id=project_id
        )
        with self._cache_lock():
            data = self._load()
            entry: dict[str, Any] = {
                "base_revision": str(base_revision),
                "diff_hash": str(diff_hash),
                "scope": _normalize_scope_list(scope),
                "policy_version": str(policy_version),
                "reviewer_model": str(reviewer_model),
                "artifact_kind": kind,
                "verdict": verdict,
                "findings_count": int(findings_count),
                "verified": bool(verified),
                "ts": time.time(),
            }
            if provider:
                entry["provider"] = str(provider)
            if variant:
                entry["variant"] = str(variant)
            if review_session_id:
                entry["review_session_id"] = str(review_session_id)
            if findings is not None:
                entry["findings"] = findings
            if expert_review_model:
                entry["expert_review_model"] = str(expert_review_model)
            if expert_review_session_id:
                entry["expert_review_session_id"] = str(expert_review_session_id)
            if expert_review_verified:
                entry["expert_review_verified"] = bool(expert_review_verified)
            if project_id:
                entry["project_id"] = str(project_id).strip()
            data.setdefault("entries", {})[key] = entry
            self._save(data)
        return {"key": key, "entry": entry}

    def verify_design_plan_attestation(
        self,
        *,
        base_revision: str,
        plan_hash: str,
        scope: str | list[str] | None,
        execution_scope: str | list[str] | None = None,
        policy_version: str,
        expected_model: str = "opencode/deepseek-v4.1-flash-free",
        expected_provider: str = "opencode",
        expected_variant: str = "high",
        expert_review_required: bool = False,
        expected_expert_model: str = "gemini-4-neon",
        expected_project_id: str = "",
    ) -> dict[str, Any]:
        """Verify persisted design_plan ReviewCache entry against expected identity, freshness, and scope."""
        norm_scope = _normalize_scope_list(scope)
        norm_exec = _normalize_scope_list(execution_scope) or norm_scope
        if not base_revision or not plan_hash or not policy_version or not norm_scope:
            return {
                "valid": False,
                "status": "INVALID_OR_MISSING_ATTESTATION",
                "reason": "missing_required_attestation_fields",
            }
        key = compute_review_cache_key(
            base_revision,
            plan_hash,
            norm_scope,
            policy_version,
            expected_model,
            artifact_kind="design_plan",
            project_id=expected_project_id,
        )
        with self._cache_lock():
            entries = self._load().get("entries", {})
        entry = entries.get(key)
        if not isinstance(entry, dict) or not entry.get("verified", False):
            return {
                "valid": False,
                "status": "INVALID_OR_MISSING_ATTESTATION",
                "key": key,
                "reason": "cache_miss_or_unverified",
            }
        if entry.get("artifact_kind") != "design_plan":
            return {"valid": False, "status": "FORGED_REVIEW_ATTESTATION", "key": key, "reason": "artifact_kind_mismatch"}
        if entry.get("base_revision") != str(base_revision):
            return {"valid": False, "status": "STALE_REVIEW_ATTESTATION", "key": key, "reason": "base_revision_mismatch"}
        if entry.get("diff_hash") != str(plan_hash):
            return {"valid": False, "status": "STALE_REVIEW_ATTESTATION", "key": key, "reason": "plan_hash_mismatch"}
        if entry.get("policy_version") != str(policy_version):
            return {"valid": False, "status": "STALE_REVIEW_ATTESTATION", "key": key, "reason": "policy_version_mismatch"}
        if entry.get("reviewer_model") != str(expected_model):
            return {"valid": False, "status": "FORGED_REVIEW_ATTESTATION", "key": key, "reason": "reviewer_model_mismatch"}
        if not expected_project_id or str(entry.get("project_id") or "").strip() != expected_project_id:
            return {"valid": False, "status": "CROSS_PROJECT_ATTESTATION", "key": key, "reason": "project_id_mismatch"}

        verdict = str(entry.get("verdict") or "").strip().upper()
        # Finding #6: strict whitelist — reject REJECTED/FAIL/unknown verdicts unconditionally.
        if verdict not in ACCEPTED_DESIGN_VERDICTS and verdict != SKIPPED_DESIGN_VERDICT:
            return {
                "valid": False,
                "status": "REVIEW_VERDICT_REJECTED",
                "key": key,
                "reason": f"verdict_not_accepted:{verdict or 'empty'}",
            }
        if verdict != SKIPPED_DESIGN_VERDICT:
            if entry.get("provider") != str(expected_provider):
                return {"valid": False, "status": "FORGED_REVIEW_ATTESTATION", "key": key, "reason": "provider_mismatch"}
            if entry.get("variant") != str(expected_variant):
                return {"valid": False, "status": "FORGED_REVIEW_ATTESTATION", "key": key, "reason": "variant_mismatch"}
            if not str(entry.get("review_session_id") or "").strip():
                return {"valid": False, "status": "FORGED_REVIEW_ATTESTATION", "key": key, "reason": "missing_review_session_id"}

        attested_scope = set(_normalize_scope_list(entry.get("scope")))
        if not set(norm_exec).issubset(attested_scope):
            return {
                "valid": False,
                "status": "OUT_OF_SCOPE_ATTESTATION",
                "key": key,
                "reason": "scope_not_covered",
                "uncovered_scopes": sorted(set(norm_exec) - attested_scope),
            }

        if expert_review_required:
            exp_sid = str(entry.get("expert_review_session_id") or "").strip()
            ds_sid = str(entry.get("review_session_id") or "").strip()
            if (
                not entry.get("expert_review_verified")
                or not exp_sid
                or entry.get("expert_review_model") != str(expected_expert_model)
            ):
                return {
                    "valid": False,
                    "status": "EXPERT_REVIEW_REQUIRED",
                    "key": key,
                    "reason": "expert_review_attestation_incomplete",
                }
            if ds_sid and exp_sid == ds_sid:
                return {
                    "valid": False,
                    "status": "FORGED_REVIEW_ATTESTATION",
                    "key": key,
                    "reason": "expert_session_not_independent_from_deepseek",
                }

        return {"valid": True, "status": "ATTESTED", "key": key, "entry": entry}

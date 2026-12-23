"""Hard routing, Strict Codex Quota Preservation, adaptive execution patterns, health tracking, and evidence-based escalation."""
from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from .kanban import KanbanStore, file_lock
from .resources import check_resources
from .sandbox import redact_secret_text

DEFAULT_T3_DB = Path.home() / ".t3" / "userdata" / "statev2.sqlite"
DEFAULT_POLICY_PATH = Path(__file__).resolve().parent.parent / "config" / "routing_policy.json"

EVIDENCE_FAILURE_KEYS = (
    "tests_failed",
    "invalid_json",
    "missing_evidence",
    "conflicting_results",
    "context_overflow",
    "tool_call_failed",
    "missing_requirements",
    "numerical_error",
    "stagnation",
    "security_risk",
    "capability_mismatch",
)


class CodexQuotaPolicyError(PermissionError):
    """Raised before any API request if a forbidden Codex dispatch/fallback/escalation is attempted."""


def is_gemini_supervisor(supervisor: str) -> bool:
    s = (supervisor or "").strip().lower()
    return s.startswith("gemini") or "helium" in s or "hydrogen" in s or "neon" in s or "carbon" in s or s == "antigravity"


def is_codex_target(provider: str = "", model: str = "") -> bool:
    p = (provider or "").strip().lower()
    m = (model or "").strip().lower()
    return p == "codex" or m.startswith("gpt-") or "codex" in m


def evaluate_escalation_evidence(signals: dict[str, Any]) -> dict[str, Any]:
    """Gate escalation and verification purely on real evidence signals, NEVER model self-confidence."""
    reasons = [k for k in EVIDENCE_FAILURE_KEYS if bool(signals.get(k))]
    has_validator = bool(signals.get("has_validator", True))
    deterministic_ok = bool(signals.get("deterministic_verified", False))

    if reasons:
        return {
            "should_escalate": True,
            "verification_status": "FAILED",
            "reasons": reasons,
            "needs_llm_judge": False,
            "confidence_ignored": True,
        }
    if deterministic_ok:
        return {
            "should_escalate": False,
            "verification_status": "VERIFIED",
            "reasons": [],
            "needs_llm_judge": False,
            "confidence_ignored": True,
        }
    if not has_validator:
        return {
            "should_escalate": False,
            "verification_status": "UNVERIFIED",
            "reasons": ["no_validator_available"],
            "needs_llm_judge": False,
            "confidence_ignored": True,
        }
    return {
        "should_escalate": False,
        "verification_status": "VERIFIED" if signals.get("validator_passed") else "UNVERIFIED",
        "reasons": [] if signals.get("validator_passed") else ["validator_not_passed"],
        "needs_llm_judge": False,
        "confidence_ignored": True,
    }


class ProviderHealthTracker:
    """Tracks transient failures, rate limits, cooldowns, and local resource health without background daemons."""

    def __init__(self, health_path: Path, cfg: dict[str, Any], policy: dict[str, Any]):
        self.health_path = health_path
        self.cfg = cfg
        self.policy = policy
        self.health_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.health_path.exists():
            self._save({"providers": {}, "updated_at": time.time()})

    def _load(self) -> dict[str, Any]:
        return json.loads(self.health_path.read_text(encoding="utf-8"))

    def _save(self, data: dict[str, Any]) -> None:
        tmp = self.health_path.with_name(f"{self.health_path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.health_path)

    def record_failure(self, model_or_provider: str, reason: str, rate_limited: bool = False) -> dict[str, Any]:
        data = self._load()
        entry = data["providers"].setdefault(model_or_provider, {"failures": 0, "cooldown_until": 0.0, "last_error": ""})
        entry["failures"] = int(entry.get("failures", 0)) + 1
        entry["last_error"] = reason
        entry["rate_limited"] = bool(rate_limited)
        entry["last_failure_at"] = time.time()
        threshold = int(self.policy.get("max_provider_failures_before_cooldown", 2))
        cooldown_sec = int(self.policy.get("provider_cooldown_sec", 300))
        if rate_limited or entry["failures"] >= threshold:
            entry["cooldown_until"] = time.time() + cooldown_sec
        data["updated_at"] = time.time()
        self._save(data)
        return entry

    def record_success(self, model_or_provider: str) -> None:
        data = self._load()
        data["providers"][model_or_provider] = {"failures": 0, "cooldown_until": 0.0, "last_error": "", "rate_limited": False}
        data["updated_at"] = time.time()
        self._save(data)

    def is_healthy(self, model_id: str, check_local_resources: bool = True, autonomous: bool = False) -> tuple[bool, str]:
        data = self._load()
        now = time.time()
        ent = data["providers"].get(model_id)
        if ent and float(ent.get("cooldown_until", 0.0)) > now:
            return False, f"cooldown_active:{ent.get('last_error', 'recent_failure')}"
        caps = self.policy.get("model_capabilities", {}).get(model_id, {})
        prov = caps.get("provider", "")
        prov_ent = data["providers"].get(prov)
        if prov_ent and float(prov_ent.get("cooldown_until", 0.0)) > now:
            return False, f"provider_cooldown:{prov}:{prov_ent.get('last_error', '')}"
        if caps.get("availability") == "unavailable":
            return False, "model_unavailable"
        if check_local_resources and prov == "ollama":
            res = check_resources(self.cfg, autonomous=autonomous)
            if not res.get("ok"):
                return False, f"local_resource_guard:{','.join(res.get('reasons', []))}"
        return True, "ok"


class SupervisorRouter:
    """Manages active supervisor state and enforces zero unintended Codex calls."""

    def __init__(
        self,
        state_path: Path,
        cfg: dict[str, Any],
        kanban: KanbanStore | None = None,
        t3_db_path: Path | None = DEFAULT_T3_DB,
    ):
        self.state_path = state_path
        self.cfg = cfg
        self.kanban = kanban
        self.t3_db_path = t3_db_path
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.state_path.exists():
            default_sup = cfg.get("routing", {}).get("default_supervisor", "codex")
            self._save({
                "default_supervisor": default_sup,
                "active_supervisor": default_sup,
                "codex_explicitly_permitted": default_sup == "codex",
                "synced_from_t3": False,
                "updated_at": time.time(),
            })

    def _load(self) -> dict[str, Any]:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def _save(self, data: dict[str, Any]) -> None:
        tmp = self.state_path.with_name(f"{self.state_path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.state_path)

    def sync_from_t3_state(self) -> dict[str, Any]:
        """Auto-sync active_supervisor from T3 Code's statev2.sqlite (read-only) when UI model changes."""
        st = self._load()
        if not self.t3_db_path or not self.t3_db_path.exists():
            return st
        try:
            conn = sqlite3.connect(f"file:{self.t3_db_path.as_posix()}?mode=ro", uri=True, timeout=2.0)
            row = conn.execute(
                "SELECT thread_id, provider_instance_id, payload_json, updated_at "
                "FROM orchestration_v2_projection_threads "
                "WHERE deleted_at IS NULL ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
            conn.close()
        except Exception:
            return st
        if not row:
            return st
        thread_id, prov_inst, payload_raw, updated_at = row
        try:
            payload = json.loads(payload_raw or "{}")
        except Exception:
            payload = {}
        ms = payload.get("modelSelection") or {}
        inst = str(ms.get("instanceId") or prov_inst or "")
        model = str(ms.get("model") or inst or "")
        if not model:
            return st
        if is_codex_target(inst, model):
            new_sup = model
            explicit_codex = True
        else:
            new_sup = model
            explicit_codex = False
        if st.get("synced_from_t3") and st.get("t3_thread_id") == thread_id and st.get("t3_updated_at") == updated_at:
            return st
        if st.get("active_supervisor") != new_sup or st.get("codex_explicitly_permitted") != explicit_codex:
            self.set_supervisor(new_sup, explicit_user_switch=explicit_codex)
            st = self._load()
        st["synced_from_t3"] = True
        st["t3_thread_id"] = thread_id
        st["t3_updated_at"] = updated_at
        self._save(st)
        return st

    def get_state(self, sync: bool = True) -> dict[str, Any]:
        return self.sync_from_t3_state() if sync else self._load()

    def set_supervisor(self, new_supervisor: str, explicit_user_switch: bool = False) -> dict[str, Any]:
        """Switch active supervisor; when switching to Gemini, purge any pending Codex retries/escalations."""
        st = self._load()
        is_gem = is_gemini_supervisor(new_supervisor)
        if not is_gem and is_codex_target(new_supervisor, new_supervisor):
            gate = evaluate_decision_gate(
                "codex_dispatch",
                actor_role="supervisor",
                approved_by="user" if explicit_user_switch else None,
                codex_permitted=bool(explicit_user_switch),
            )
            if not gate["allowed"]:
                raise CodexQuotaPolicyError("Switching back to Codex requires explicit user switch or permission")
        st["active_supervisor"] = new_supervisor
        st["codex_explicitly_permitted"] = False if is_gem else bool(explicit_user_switch)
        st["updated_at"] = time.time()
        self._save(st)

        cancelled_codex_tasks: list[str] = []
        if is_gem and self.kanban is not None:
            for t in self.kanban.list_tasks():
                if t["state"] in {"Pending", "Assigned"} and (
                    is_codex_target(t.get("target_provider", ""), t.get("target_model", ""))
                    or "codex" in str(t.get("escalation_target", "")).lower()
                ):
                    self.kanban.transition(
                        t["id"],
                        "Blocked",
                        review_note="Cancelled pending Codex retry/escalation due to Gemini Supervisor policy",
                    )
                    cancelled_codex_tasks.append(t["id"])
        return {"state": st, "cancelled_codex_tasks": cancelled_codex_tasks}

    def assert_dispatch_allowed(
        self,
        target_provider: str = "",
        target_model: str = "",
        role: str = "worker",
        is_background: bool = False,
    ) -> None:
        """Hard pre-API gate: blocks Codex calls when Gemini is supervisor or in background jobs."""
        if not is_codex_target(target_provider, target_model):
            return
        if is_background and not self.cfg.get("routing", {}).get("allow_background_codex_calls", False):
            gate = evaluate_decision_gate(
                "codex_dispatch",
                actor_role=role,
                codex_permitted=False,
            )
            raise CodexQuotaPolicyError(
                f"Background/autonomous Codex call blocked (role={role}, provider={target_provider}, model={target_model}, gate={gate['decision']})"
            )
        st = self.sync_from_t3_state()
        active = st.get("active_supervisor", "codex")
        codex_ok = not is_gemini_supervisor(active) and bool(st.get("codex_explicitly_permitted", False))
        gate = evaluate_decision_gate(
            "codex_dispatch",
            actor_role=role,
            codex_permitted=codex_ok,
        )
        if not gate["allowed"]:
            raise CodexQuotaPolicyError(
                f"Codex call blocked under Gemini Supervisor '{active}' (role={role}, target={target_provider}/{target_model}, reason={gate['reason']})"
            )

    def resolve_escalation_target(self, failed_agent: str, reason: str) -> dict[str, Any]:
        """Never escalate or fall back to Codex when Gemini is active; route to Gemini/Qwen or user."""
        st = self.sync_from_t3_state()
        active = st.get("active_supervisor", "codex")
        if is_gemini_supervisor(active) or not st.get("codex_explicitly_permitted", False):
            if "helium" in failed_agent.lower() or "hydrogen" in failed_agent.lower() or "qwen" in failed_agent.lower():
                return {"target_provider": "antigravity", "target_model": "gemini-4-neon", "codex_blocked": True}
            return {"target_provider": "user", "target_model": "manual_decision", "codex_blocked": True, "reason": reason}
        return {"target_provider": "codex", "target_model": "gpt-6.2-sol", "codex_blocked": False}


class AdaptiveRouter:
    """Versioned, health-aware, capability-aware per-step router implementing DETERMINISTIC/SINGLE/CASCADE/CRITIQUE."""

    def __init__(
        self,
        supervisor_router: SupervisorRouter,
        policy_path: Path = DEFAULT_POLICY_PATH,
        health_tracker: ProviderHealthTracker | None = None,
    ):
        self.supervisor_router = supervisor_router
        self.policy_path = policy_path
        self.policy = json.loads(policy_path.read_text(encoding="utf-8"))
        self.health = health_tracker or ProviderHealthTracker(
            supervisor_router.state_path.parent / "provider_health.json",
            supervisor_router.cfg,
            self.policy,
        )

    def select_reasoning(self, model_id: str, complexity: str, risk_level: str) -> dict[str, Any]:
        """Select minimum sufficient supported reasoning level without changing user/Qwen fixed defaults."""
        caps = self.policy.get("model_capabilities", {}).get(model_id, {})
        param = caps.get("reasoning_param")
        supported = caps.get("supported_reasoning", [])
        if model_id == "qwen3.5:4b-q4_K_M":
            return {"param": "think", "value": False, "supported": True, "note": "Qwen proven thinking=false preserved"}
        if not param or not supported:
            return {"param": None, "value": None, "supported": False, "note": "No reasoning option supported"}

        desired_key = risk_level if risk_level in {"critical"} else complexity
        desired = self.policy.get("adaptive_reasoning_map", {}).get(desired_key, "medium")
        if desired in supported:
            return {"param": param, "value": desired, "supported": True}
        # Clamp safely down to highest supported value (e.g. gemini-4-carbon lacks xhigh)
        order = ["low", "medium", "high", "xhigh", "max", "ultra"]
        idx = order.index(desired) if desired in order else 2
        for candidate in reversed(order[: idx + 1]):
            if candidate in supported:
                return {"param": param, "value": candidate, "supported": True, "clamped_from": desired}
        return {"param": param, "value": supported[0], "supported": True, "clamped_from": desired}

    def _is_candidate_allowed(
        self,
        model_id: str,
        requires_write: bool,
        requires_vision: bool,
        is_background: bool,
        check_local_resources: bool,
    ) -> tuple[bool, str]:
        caps = self.policy.get("model_capabilities", {}).get(model_id)
        if not caps:
            return False, "unknown_model"
        if requires_write and caps.get("read_only", False):
            return False, "read_only_cannot_implement"
        if requires_vision and caps.get("capabilities", {}).get("vision") == "unsupported":
            return False, "vision_unsupported"
        prov = caps.get("provider", "")
        if is_background and prov in {"antigravity", "codex"} and not self.policy.get("allow_unattended_cloud_calls", False):
            return False, "unattended_cloud_blocked"
        try:
            self.supervisor_router.assert_dispatch_allowed(prov, model_id, role="worker", is_background=is_background)
        except CodexQuotaPolicyError as exc:
            return False, f"codex_quota_policy:{exc}"
        ok, h_reason = self.health.is_healthy(model_id, check_local_resources=check_local_resources, autonomous=is_background)
        if not ok:
            return False, h_reason
        return True, "ok"

    def plan_design_review(
        self,
        *,
        task_category: str = "coding",
        complexity: str = "medium",
        risk_level: str = "medium",
        deterministic_capable: bool = False,
        requires_write: bool = False,
        architectural_change: bool = False,
        deepseek_available: bool = True,
        active_sup: str | None = None,
        gemini_active: bool | None = None,
    ) -> dict[str, Any]:
        """Decide whether pre-code independent design review is required before implementation."""
        sup_state = self.supervisor_router.get_state() if active_sup is None or gemini_active is None else {}
        sup = active_sup if active_sup is not None else sup_state.get("active_supervisor", "codex")
        gem_on = (
            gemini_active
            if gemini_active is not None
            else (is_gemini_supervisor(sup) or not sup_state.get("codex_explicitly_permitted", False))
        )

        simple_or_det = (not architectural_change) and (
            deterministic_capable
            or (complexity in {"trivial", "low"} and risk_level == "low")
            or (not requires_write and complexity in {"trivial", "low", "medium"} and risk_level in {"low", "medium"})
        )
        if simple_or_det:
            return {
                "required": False,
                "status": "SKIPPED_NOT_REQUIRED",
                "reason": "simple_or_deterministic_skip",
                "primary_reviewer": None,
                "reviewer_options": {},
                "role": None,
                "interactionMode": None,
                "paid_fallback_allowed": False,
                "deepseek_status": "NOT_NEEDED",
                "expert_review_required": False,
                "expert_reviewer": None,
                "post_code_review_unchanged": True,
            }

        is_complex_or_high = (
            architectural_change
            or complexity in {"high", "critical"}
            or risk_level in {"high", "critical"}
        )
        if not is_complex_or_high:
            return {
                "required": False,
                "status": "SKIPPED_NOT_REQUIRED",
                "reason": "standard_non_architectural_task",
                "primary_reviewer": None,
                "reviewer_options": {},
                "role": None,
                "interactionMode": None,
                "paid_fallback_allowed": False,
                "deepseek_status": "NOT_NEEDED",
                "expert_review_required": False,
                "expert_reviewer": None,
                "post_code_review_unchanged": True,
            }

        expert_required = risk_level == "critical" or (architectural_change and complexity in {"high", "critical"})
        expert_reviewer = ("gemini-4-neon" if gem_on else "codex") if expert_required else None
        if expert_reviewer and is_codex_target(expert_reviewer, expert_reviewer) and (gem_on or is_gemini_supervisor(sup)):
            expert_reviewer = "gemini-4-neon"

        if not deepseek_available:
            return {
                "required": True,
                "status": "EXPERT_REVIEW_REQUIRED" if expert_required else "SKIPPED_FREE_UNAVAILABLE",
                "reason": "deepseek_free_unavailable_no_paid_fallback",
                "primary_reviewer": "opencode/deepseek-v4.1-flash-free",
                "primary_provider": "opencode",
                "reviewer_options": {"variant": "high"},
                "role": "review",
                "interactionMode": "plan",
                "paid_fallback_allowed": False,
                "deepseek_status": "SKIPPED_FREE_UNAVAILABLE",
                "expert_review_required": expert_required,
                "expert_reviewer": expert_reviewer,
                "post_code_review_unchanged": True,
            }

        return {
            "required": True,
            "status": "DESIGN_REVIEW_REQUIRED",
            "reason": "critical_architectural_change" if expert_required else "complex_or_high_risk_pre_code_review",
            "primary_reviewer": "opencode/deepseek-v4.1-flash-free",
            "primary_provider": "opencode",
            "reviewer_options": {"variant": "high"},
            "role": "review",
            "interactionMode": "plan",
            "paid_fallback_allowed": False,
            "deepseek_status": "AVAILABLE",
            "expert_review_required": expert_required,
            "expert_reviewer": expert_reviewer,
            "post_code_review_unchanged": True,
        }

    def route_step(
        self,
        task_category: str = "coding",
        complexity: str = "medium",
        risk_level: str = "medium",
        deterministic_capable: bool = False,
        requires_write: bool = False,
        requires_vision: bool = False,
        is_background: bool = False,
        explicit_user_model: str | None = None,
        justified_budget: bool = False,
        prior_escalations: int = 0,
        check_local_resources: bool = True,
        architectural_change: bool = False,
        deepseek_available: bool = True,
    ) -> dict[str, Any]:
        """Compute auditable execution pattern and target model/reasoning for one task step."""
        sup_state = self.supervisor_router.get_state()
        active_sup = sup_state.get("active_supervisor", "codex")
        gemini_active = is_gemini_supervisor(active_sup) or not sup_state.get("codex_explicitly_permitted", False)
        rejected: list[dict[str, str]] = []

        # Explicit user choice overrides automatic model selection, subject only to hard Codex quota policy
        if explicit_user_model:
            ok, reason = self._is_candidate_allowed(explicit_user_model, requires_write, requires_vision, is_background, check_local_resources)
            if not ok:
                return {
                    "ok": False,
                    "blocked": True,
                    "policy_version": self.policy["policy_version"],
                    "matched_rule": "USER_EXPLICIT_MODEL",
                    "pattern": "BLOCKED",
                    "root_supervisor": active_sup,
                    "root_model_sticky": True,
                    "selected_model": None,
                    "selected_provider": None,
                    "selected_reasoning": None,
                    "rejected_alternatives": [{"model": explicit_user_model, "reason": reason}],
                    "escalation_reason": reason,
                    "quota_status": "unknown",
                    "t3_limitations": self.policy.get("t3_limitations", {}),
                    "design_review": self.plan_design_review(
                        task_category=task_category,
                        complexity=complexity,
                        risk_level=risk_level,
                        deterministic_capable=deterministic_capable,
                        requires_write=requires_write,
                        architectural_change=architectural_change,
                        deepseek_available=deepseek_available,
                        active_sup=active_sup,
                        gemini_active=gemini_active,
                    ),
                }
            caps = self.policy["model_capabilities"][explicit_user_model]
            return {
                "ok": True,
                "blocked": False,
                "policy_version": self.policy["policy_version"],
                "matched_rule": "USER_EXPLICIT_MODEL",
                "pattern": "SINGLE",
                "root_supervisor": active_sup,
                "root_model_sticky": True,
                "selected_model": explicit_user_model,
                "selected_provider": caps["provider"],
                "selected_reasoning": self.select_reasoning(explicit_user_model, complexity, risk_level),
                "escalation_target": None,
                "reviewer_target": None,
                "max_escalations": 0,
                "rejected_alternatives": [],
                "escalation_reason": "",
                "quota_status": caps.get("quota_status", "unknown"),
                "t3_limitations": self.policy.get("t3_limitations", {}),
                "design_review": self.plan_design_review(
                    task_category=task_category,
                    complexity=complexity,
                    risk_level=risk_level,
                    deterministic_capable=deterministic_capable,
                    requires_write=requires_write,
                    architectural_change=architectural_change,
                    deepseek_available=deepseek_available,
                    active_sup=active_sup,
                    gemini_active=gemini_active,
                ),
            }

        # 1) DETERMINISTIC path
        if deterministic_capable:
            return {
                "ok": True,
                "blocked": False,
                "policy_version": self.policy["policy_version"],
                "matched_rule": "R01_DETERMINISTIC",
                "pattern": "DETERMINISTIC",
                "root_supervisor": active_sup,
                "root_model_sticky": True,
                "selected_model": "deterministic_cli",
                "selected_provider": "local_cli",
                "selected_reasoning": {"param": None, "value": None, "supported": False},
                "escalation_target": None,
                "reviewer_target": None,
                "max_escalations": 0,
                "rejected_alternatives": [{"model": "llm_agents", "reason": "deterministic_capable_no_llm_needed"}],
                "escalation_reason": "",
                "quota_status": "unlimited_local",
                "t3_limitations": self.policy.get("t3_limitations", {}),
                "design_review": self.plan_design_review(
                    task_category=task_category,
                    complexity=complexity,
                    risk_level=risk_level,
                    deterministic_capable=True,
                    requires_write=requires_write,
                    architectural_change=architectural_change,
                    deepseek_available=deepseek_available,
                    active_sup=active_sup,
                    gemini_active=gemini_active,
                ),
            }

        max_esc = int(
            self.policy.get("max_cascade_escalations_justified", 2)
            if justified_budget
            else self.policy.get("max_cascade_escalations_default", 1)
        )

        # Build candidate order cleanly from declarative rules + complexity/risk
        if complexity in {"trivial", "low"} and risk_level == "low":
            rule_id = "R02_SIMPLE_SINGLE"
            pattern = "SINGLE"
            candidates = (
                ["qwen3.5:4b-q4_K_M"]
                if is_background
                else (["gemini-helium", "qwen3.5:4b-q4_K_M"] if gemini_active else [active_sup if active_sup in self.policy["model_capabilities"] else "codex", "gemini-helium"])
            )
            esc_target = None
            rev_target = None
        elif risk_level in {"high", "critical"}:
            rule_id = "R05_CRITICAL_CRITIQUE"
            pattern = "CRITIQUE"
            candidates = ["gemini-4-neon", "gemini-4-carbon", "gemini-helium"]
            if not gemini_active:
                candidates = ["codex", "gemini-4-neon", "gemini-4-carbon"]
            esc_target = "gemini-4-carbon"
            rev_target = "gemini-4-neon" if gemini_active else "codex"
        elif complexity in {"high", "critical"}:
            rule_id = "R06_COMPLEX_HARD_DIRECT"
            pattern = "CASCADE"
            candidates = ["gemini-4-neon", "gemini-4-carbon", "gemini-helium"]
            if not gemini_active:
                candidates = ["codex", "gemini-4-neon", "gemini-4-carbon"]
            esc_target = "gemini-4-carbon"
            rev_target = None
        elif not requires_write and task_category in {"read_only_audit", "bug_hunt", "doc_audit", "test_analysis", "research", "memory"}:
            rule_id = "R03_READONLY_TRIAGE_CASCADE"
            pattern = "CASCADE"
            candidates = ["qwen3.5:4b-q4_K_M", "gemini-helium", "gemini-4-neon"]
            esc_target = None if is_background else "gemini-4-neon"
            rev_target = None
        else:
            rule_id = "R04_STANDARD_IMPL_SINGLE_OR_CASCADE"
            pattern = "SINGLE"
            candidates = ["gemini-helium", "gemini-4-neon"]
            if not gemini_active:
                candidates = ["gemini-helium", "codex", "gemini-4-neon"]
            esc_target = "gemini-4-neon"
            rev_target = None

        if prior_escalations >= max_esc:
            esc_target = None

        selected = None
        for cand in candidates:
            canon = "codex" if is_codex_target(cand, cand) else cand
            ok, reason = self._is_candidate_allowed(canon, requires_write, requires_vision, is_background, check_local_resources)
            if ok:
                selected = canon
                break
            rejected.append({"model": cand, "reason": reason})

        # Ensure reviewer never violates Codex prohibition
        if rev_target and is_codex_target(rev_target, rev_target) and gemini_active:
            rejected.append({"model": rev_target, "reason": "codex_blocked_under_gemini_supervisor"})
            rev_target = "gemini-4-neon"

        if not selected:
            return {
                "ok": False,
                "blocked": True,
                "policy_version": self.policy["policy_version"],
                "matched_rule": rule_id,
                "pattern": "BLOCKED",
                "root_supervisor": active_sup,
                "root_model_sticky": True,
                "selected_model": None,
                "selected_provider": None,
                "selected_reasoning": None,
                "escalation_target": None,
                "reviewer_target": None,
                "max_escalations": max_esc,
                "rejected_alternatives": rejected,
                "escalation_reason": "no_healthy_permitted_model_available",
                "quota_status": "unknown",
                "t3_limitations": self.policy.get("t3_limitations", {}),
                "design_review": self.plan_design_review(
                    task_category=task_category,
                    complexity=complexity,
                    risk_level=risk_level,
                    deterministic_capable=deterministic_capable,
                    requires_write=requires_write,
                    architectural_change=architectural_change,
                    deepseek_available=deepseek_available,
                    active_sup=active_sup,
                    gemini_active=gemini_active,
                ),
            }

        caps = self.policy["model_capabilities"][selected]
        if esc_target and esc_target == selected:
            esc_target = "gemini-4-carbon" if selected == "gemini-4-neon" else "gemini-4-neon"

        design_review = self.plan_design_review(
            task_category=task_category,
            complexity=complexity,
            risk_level=risk_level,
            deterministic_capable=deterministic_capable,
            requires_write=requires_write,
            architectural_change=architectural_change,
            deepseek_available=deepseek_available,
            active_sup=active_sup,
            gemini_active=gemini_active,
        )

        return {
            "ok": True,
            "blocked": False,
            "policy_version": self.policy["policy_version"],
            "matched_rule": rule_id,
            "pattern": pattern,
            "root_supervisor": active_sup,
            "root_model_sticky": True,
            "selected_model": selected,
            "selected_provider": caps["provider"],
            "selected_reasoning": self.select_reasoning(selected, complexity, risk_level),
            "escalation_target": esc_target if prior_escalations < max_esc else None,
            "reviewer_target": rev_target,
            "max_escalations": max_esc,
            "rejected_alternatives": rejected,
            "escalation_reason": next(
                (r["reason"] for r in self.policy["decision_rules"] if r["id"] == rule_id), ""
            ),
            "quota_status": caps.get("quota_status", "unknown"),
            "t3_limitations": self.policy.get("t3_limitations", {}),
            "design_review": design_review,
        }


DECISION_GATE_POLICY: dict[str, tuple[str, str, str]] = {
    "read_only_audit": ("worker", "allow", "Read-only inspection permitted within sandbox"),
    "code_edit": ("worker", "allow", "Normal code changes permitted for write-capable worker"),
    "test_validation": ("supervisor", "require_evaluation", "Tests and validation require supervisor evidence check"),
    "security_policy_change": ("user", "require_approval", "Security policy changes require explicit user approval"),
    "git_merge": ("user", "require_approval", "Merge requires existing user authorization policy"),
    "git_push": ("user", "require_approval", "Remote push requires existing user authorization policy"),
    "production_deploy": ("user", "require_approval", "Production deploy requires explicit user approval"),
    "force_push": ("user", "require_approval", "Force push requires explicit user approval"),
    "destructive_reset": ("user", "require_approval", "Destructive reset requires explicit user approval"),
    "codex_dispatch": ("user", "require_approval", "Codex dispatch requires explicit user opt-in under Strict GPT/Codex Opt-In"),
    "hardware_actuation": ("user", "require_approval", "Hardware energy/motion/firmware requires explicit user approval"),
}


_UNTRUSTED_APPROVAL_SOURCES = frozenset({
    "model",
    "model_output",
    "assistant",
    "worker",
    "llm",
    "tool",
    "tool_output",
    "prompt",
})

_SUPERVISOR_SOURCES = frozenset({
    "supervisor",
    "supervisor_token",
    "autonomous_scheduler",
    "cron",
    "cache",
    "env",
})

_EXPLICIT_USER_SOURCES = frozenset({"explicit_user"})


MAX_GRANT_TTL_SEC = 60.0
_LEDGER_PRUNE_GRACE_SEC = 60.0


class ApprovalGrantLedger:
    """Persistent, cross-process, file-locked ledger storing SHA-256 hashes of consumed grant IDs."""

    _thread_lock = threading.Lock()

    def __init__(self, ledger_path: Path):
        self.ledger_path = ledger_path
        self.lock_path = ledger_path.with_suffix(".lock")
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock():
            if not self.ledger_path.exists():
                self._save({"consumed": {}})

    @staticmethod
    def hash_grant_id(grant_id: str) -> str:
        return hashlib.sha256(grant_id.encode("utf-8")).hexdigest()

    @contextmanager
    def _lock(self, timeout_sec: float = 5.0, stale_sec: float = 10.0) -> Iterator[None]:
        with file_lock(self.lock_path, timeout_sec=timeout_sec, stale_sec=stale_sec, thread_lock=self._thread_lock):
            yield

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PermissionError(f"Approval grant ledger unreadable; failing closed: {type(exc).__name__}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("consumed", {}), dict):
            raise PermissionError("Approval grant ledger corrupt; failing closed")
        return data

    def _save(self, data: dict[str, Any]) -> None:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f"{self.ledger_path.name}.", suffix=".tmp", dir=str(self.ledger_path.parent)
        )
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            os.replace(tmp, self.ledger_path)
        finally:
            tmp.unlink(missing_ok=True)

    def try_consume(
        self,
        grant_id: str,
        *,
        action: str,
        scope: str | None = None,
        expires_at: float | None = None,
        now_ts: float | None = None,
    ) -> bool:
        """Atomically record SHA-256(grant_id) if not already consumed; prune only expired entries."""
        digest = self.hash_grant_id(grant_id)
        now = float(time.time() if now_ts is None else now_ts)
        with self._lock():
            data = self._load()
            consumed: dict[str, Any] = data.setdefault("consumed", {})
            # Never prune non-expiring consumed grants; keep a 60s clock-skew grace window.
            expired = [
                k for k, v in consumed.items()
                if isinstance(v, dict)
                and v.get("expires_at") is not None
                and float(v["expires_at"]) < (now - _LEDGER_PRUNE_GRACE_SEC)
            ]
            for k in expired:
                consumed.pop(k, None)
            if digest in consumed:
                return False
            rec: dict[str, Any] = {
                "action": redact_secret_text(action, max_len=80),
                "ts": now,
            }
            if scope:
                rec["scope"] = redact_secret_text(scope, max_len=160)
            if expires_at is not None:
                rec["expires_at"] = float(expires_at)
            consumed[digest] = rec
            self._save(data)
            return True


def evaluate_decision_gate(
    action: str,
    *,
    actor_role: str = "worker",
    is_read_only: bool = False,
    approved_by: str | None = None,
    approval_source: str | None = None,
    approval_grant: dict[str, Any] | None = None,
    expected_scope: str | None = None,
    expected_dispatch_id: str | None = None,
    expected_diff_sha256: str | None = None,
    used_grant_ids: set[str] | None = None,
    grant_ledger: ApprovalGrantLedger | None = None,
    ledger_path: Path | None = None,
    require_grant: bool = True,
    require_provenance: bool = True,
    provenance_verifier: Callable[[dict[str, Any], str, str | None], bool] | None = None,
    now_ts: float | None = None,
    evidence_verified: bool = False,
    codex_permitted: bool = False,
) -> dict[str, Any]:
    """Deterministic, fail-closed authority gate with mandatory grants, 60s max TTL, provenance verifier, anti-replay, and secret redaction."""
    act = redact_secret_text(str(action or "").strip().lower(), max_len=80)
    role = redact_secret_text(str(actor_role or "worker").strip().lower(), max_len=40)
    approver = str(approved_by or "").strip().lower() or None
    source = str(approval_source or "").strip().lower() or None
    exp_scope = redact_secret_text(str(expected_scope or "").strip(), max_len=160) or None
    now = float(time.time() if now_ts is None else now_ts)
    active_ledger = grant_ledger or (ApprovalGrantLedger(ledger_path) if ledger_path is not None else None)

    def _result(authority: str, decision: str, allowed: bool, reason: str, scope: str | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "action": act,
            "actor_role": role,
            "authority": authority,
            "decision": decision,
            "allowed": allowed,
            "reason": redact_secret_text(reason, max_len=160),
        }
        if scope:
            out["scope"] = redact_secret_text(scope, max_len=160)
        return out

    policy = DECISION_GATE_POLICY.get(act)
    if policy is None:
        return _result("user", "require_approval", False, "unknown_action_fail_closed", exp_scope)

    authority, default_decision, reason = policy

    # Reject model/tool output and supervisor sources masquerading as user approval unconditionally.
    if source in _UNTRUSTED_APPROVAL_SOURCES:
        return _result(authority, "deny", False, "model_output_cannot_approve", exp_scope)
    if authority == "user" and source in _SUPERVISOR_SOURCES:
        return _result(authority, "deny", False, "supervisor_cannot_grant_user_approval", exp_scope)
    if authority == "user" and source is not None and source not in _EXPLICIT_USER_SOURCES:
        return _result(authority, "deny", False, "untrusted_approval_provenance", exp_scope)

    # Validate explicit action/scope/expiry/grant_id-bound approval grant when provided.
    grant_id: str | None = None
    grant_scope: str | None = exp_scope
    grant_expires_at: float | None = None
    has_user_provenance = False
    if approval_grant is not None:
        if not isinstance(approval_grant, dict):
            return _result(authority, "deny", False, "invalid_approval_grant", exp_scope)
        g_src = str(approval_grant.get("source") or "").strip().lower()
        if g_src in _UNTRUSTED_APPROVAL_SOURCES:
            return _result(authority, "deny", False, "model_output_cannot_approve", exp_scope)
        if authority == "user":
            if g_src in _SUPERVISOR_SOURCES:
                return _result(authority, "deny", False, "supervisor_cannot_grant_user_approval", exp_scope)
            if require_provenance and g_src not in _EXPLICIT_USER_SOURCES:
                return _result(authority, "deny", False, "missing_user_approval_provenance", exp_scope)
        g_act = str(approval_grant.get("action") or "").strip().lower()
        if g_act != act:
            return _result(authority, "deny", False, "approval_action_mismatch", exp_scope)
        g_scope_raw = str(approval_grant.get("scope") or "").strip()
        if exp_scope is not None and g_scope_raw != exp_scope:
            return _result(authority, "deny", False, "approval_scope_mismatch", exp_scope)
        grant_scope = g_scope_raw or exp_scope
        if expected_dispatch_id is not None:
            if str(approval_grant.get("dispatch_id") or "").strip() != str(expected_dispatch_id).strip():
                return _result(authority, "deny", False, "approval_dispatch_id_mismatch", grant_scope)
        if expected_diff_sha256 is not None:
            if str(approval_grant.get("diff_sha256") or "").strip() != str(expected_diff_sha256).strip():
                return _result(authority, "deny", False, "approval_diff_hash_mismatch", grant_scope)
        if "expires_at" in approval_grant and approval_grant["expires_at"] is not None:
            raw_exp = approval_grant["expires_at"]
            if isinstance(raw_exp, bool) or not isinstance(raw_exp, (int, float)) or not math.isfinite(raw_exp):
                return _result(authority, "deny", False, "invalid_grant_expiry", grant_scope)
            grant_expires_at = float(raw_exp)
            if now >= grant_expires_at:
                return _result(authority, "deny", False, "approval_expired", grant_scope)
            if (grant_expires_at - now) > MAX_GRANT_TTL_SEC:
                return _result(authority, "deny", False, "grant_ttl_too_long", grant_scope)
        elif require_grant and authority == "user":
            return _result(authority, "deny", False, "missing_grant_expiry", grant_scope)
        g_id_raw = str(approval_grant.get("grant_id") or "").strip()
        if g_id_raw:
            grant_id = g_id_raw
            if used_grant_ids is not None and grant_id in used_grant_ids:
                return _result(authority, "deny", False, "approval_already_consumed", grant_scope)
        elif require_grant or active_ledger is not None:
            return _result(authority, "deny", False, "missing_grant_id", grant_scope)
        # Fail-closed: grant MUST declare its own issuer; never inherit outer approved_by.
        approver = str(approval_grant.get("issued_by") or "").strip().lower() or None
        if authority == "user" and approver == "user" and g_src in _EXPLICIT_USER_SOURCES:
            has_user_provenance = True
    elif authority == "user" and approver == "user" and source in _EXPLICIT_USER_SOURCES:
        has_user_provenance = True

    def _consume_and_allow(auth: str, ok_reason: str) -> dict[str, Any]:
        if grant_id:
            if active_ledger is not None:
                if not active_ledger.try_consume(
                    grant_id, action=act, scope=grant_scope, expires_at=grant_expires_at, now_ts=now
                ):
                    return _result(auth, "deny", False, "approval_already_consumed", grant_scope)
            if used_grant_ids is not None:
                used_grant_ids.add(grant_id)
        return _result(auth, "allow", True, ok_reason, grant_scope)

    # Worker cannot escalate itself into supervisor or user approval.
    if approver in _UNTRUSTED_APPROVAL_SOURCES:
        return _result(authority, "deny", False, "worker_or_model_cannot_approve", grant_scope)

    if act == "code_edit" and is_read_only:
        return _result(authority, "deny", False, "read_only_worker_cannot_edit_code", grant_scope)

    def _verify_provenance_or_block() -> dict[str, Any] | None:
        if not has_user_provenance or approval_grant is None:
            return _result(authority, "deny", False, "missing_user_approval_provenance", grant_scope)
        if provenance_verifier is None:
            return _result(authority, "require_approval", False, "unverified_user_provenance", grant_scope)
        try:
            verified = bool(provenance_verifier(approval_grant, act, grant_scope))
        except Exception:
            return _result(authority, "deny", False, "provenance_verification_error", grant_scope)
        if not verified:
            return _result(authority, "deny", False, "invalid_user_provenance_signature", grant_scope)
        return None

    if act == "codex_dispatch":
        if codex_permitted:
            return _consume_and_allow(authority, "codex_opt_in_granted")
        if require_grant and approval_grant is None:
            return _result(authority, "require_approval", False, "approval_grant_required", grant_scope)
        if require_provenance:
            err = _verify_provenance_or_block()
            if err is not None:
                return err
            return _consume_and_allow(authority, "codex_opt_in_granted")
        if approver == "user":
            return _consume_and_allow(authority, "codex_opt_in_granted")
        return _result(authority, "require_approval", False, reason, grant_scope)

    if authority == "worker":
        return _consume_and_allow(authority, reason)

    if authority == "supervisor":
        ok = (role in {"supervisor", "user"} and bool(evidence_verified)) or approver in {"supervisor", "user"}
        if ok:
            return _consume_and_allow(authority, "supervisor_validation_accepted")
        return _result(authority, default_decision, False, reason, grant_scope)

    if require_grant and approval_grant is None:
        return _result(authority, "require_approval", False, "approval_grant_required", grant_scope)
    if require_provenance:
        err = _verify_provenance_or_block()
        if err is not None:
            return err
        return _consume_and_allow(authority, "user_approval_granted")
    if approver == "user":
        return _consume_and_allow(authority, "user_approval_granted")
    return _result(authority, default_decision, False, reason, grant_scope)

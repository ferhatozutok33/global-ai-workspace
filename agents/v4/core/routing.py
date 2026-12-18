"""Hard routing, Strict Codex Quota Preservation, adaptive execution patterns, health tracking, and evidence-based escalation."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from .kanban import KanbanStore
from .resources import check_resources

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
    return s.startswith("gemini") or "hydrogen" in s or "neon" in s or "carbon" in s or s == "antigravity"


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
        if not is_gem and is_codex_target(new_supervisor, new_supervisor) and not explicit_user_switch:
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
            raise CodexQuotaPolicyError(
                f"Background/autonomous Codex call blocked (role={role}, provider={target_provider}, model={target_model})"
            )
        st = self.sync_from_t3_state()
        active = st.get("active_supervisor", "codex")
        if is_gemini_supervisor(active) or not st.get("codex_explicitly_permitted", False):
            raise CodexQuotaPolicyError(
                f"Codex call blocked under Gemini Supervisor '{active}' (role={role}, target={target_provider}/{target_model})"
            )

    def resolve_escalation_target(self, failed_agent: str, reason: str) -> dict[str, Any]:
        """Never escalate or fall back to Codex when Gemini is active; route to Gemini/Qwen or user."""
        st = self.sync_from_t3_state()
        active = st.get("active_supervisor", "codex")
        if is_gemini_supervisor(active) or not st.get("codex_explicitly_permitted", False):
            if "hydrogen" in failed_agent.lower() or "qwen" in failed_agent.lower():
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
                else (["gemini-4-hydrogen", "qwen3.5:4b-q4_K_M"] if gemini_active else [active_sup if active_sup in self.policy["model_capabilities"] else "codex", "gemini-4-hydrogen"])
            )
            esc_target = None
            rev_target = None
        elif risk_level in {"high", "critical"}:
            rule_id = "R05_CRITICAL_CRITIQUE"
            pattern = "CRITIQUE"
            candidates = ["gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen"]
            if not gemini_active:
                candidates = ["codex", "gemini-4-neon", "gemini-4-carbon"]
            esc_target = "gemini-4-carbon"
            rev_target = "gemini-4-neon" if gemini_active else "codex"
        elif complexity in {"high", "critical"}:
            rule_id = "R06_COMPLEX_HARD_DIRECT"
            pattern = "CASCADE"
            candidates = ["gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen"]
            if not gemini_active:
                candidates = ["codex", "gemini-4-neon", "gemini-4-carbon"]
            esc_target = "gemini-4-carbon"
            rev_target = None
        elif not requires_write and task_category in {"read_only_audit", "bug_hunt", "doc_audit", "test_analysis", "research", "memory"}:
            rule_id = "R03_READONLY_TRIAGE_CASCADE"
            pattern = "CASCADE"
            candidates = ["qwen3.5:4b-q4_K_M", "gemini-4-hydrogen", "gemini-4-neon"]
            esc_target = None if is_background else "gemini-4-neon"
            rev_target = None
        else:
            rule_id = "R04_STANDARD_IMPL_SINGLE_OR_CASCADE"
            pattern = "SINGLE"
            candidates = ["gemini-4-hydrogen", "gemini-4-neon"]
            if not gemini_active:
                candidates = ["gemini-4-hydrogen", "codex", "gemini-4-neon"]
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
            }

        caps = self.policy["model_capabilities"][selected]
        if esc_target and esc_target == selected:
            esc_target = "gemini-4-carbon" if selected == "gemini-4-neon" else "gemini-4-neon"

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
        }

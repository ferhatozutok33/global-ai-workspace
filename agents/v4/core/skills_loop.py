"""Continuous skill & policy improvement pipeline with supervisor secret verification and git rollback."""
from __future__ import annotations

import difflib
import hmac
import json
import os
import secrets
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from .routing import ApprovalGrantLedger, evaluate_decision_gate


class SkillImprovementPipeline:
    """Stores structured false-positive/miss feedback and manages versioned, reversible profile updates."""

    def __init__(
        self,
        v4_root: Path,
        *,
        provenance_verifier: Callable[[dict[str, Any], str, str | None], bool] | None = None,
    ):
        self.v4_root = v4_root
        self._provenance_verifier = provenance_verifier
        self.feedback_path = v4_root / "state" / "feedback_memory.json"
        self.auth_secret_path = v4_root / "state" / "supervisor.key"
        self.grant_ledger = ApprovalGrantLedger(v4_root / "state" / "used_grants.json")
        self.proposals_dir = v4_root / "skill_proposals"
        self.feedback_path.parent.mkdir(parents=True, exist_ok=True)
        self.proposals_dir.mkdir(parents=True, exist_ok=True)
        if not self.feedback_path.exists():
            self.feedback_path.write_text("[]", encoding="utf-8")
        if not self.auth_secret_path.exists():
            self.auth_secret_path.write_text(secrets.token_hex(32), encoding="utf-8")

    def _verify_supervisor(self, supervisor_token: str | None) -> None:
        """Require local supervisor secret (outside project sandbox) rather than a plain role string."""
        expected = self.auth_secret_path.read_text(encoding="utf-8").strip()
        provided = supervisor_token or os.environ.get("V4_SUPERVISOR_TOKEN", "")
        if not provided or not hmac.compare_digest(provided, expected):
            raise PermissionError("Supervisor authorization failed: valid supervisor token required")

    def get_supervisor_token(self) -> str:
        """Read local supervisor key (only accessible outside the local worker project sandbox)."""
        return self.auth_secret_path.read_text(encoding="utf-8").strip()

    def record_feedback(
        self,
        profile_name: str,
        cause: str,
        missing_skill: str,
        wrong_tool: str,
        bad_assumption: str,
        proposed_rule: str,
        regression_case: dict[str, Any],
    ) -> dict[str, Any]:
        entries = json.loads(self.feedback_path.read_text(encoding="utf-8"))
        entry = {
            "id": f"fb-{len(entries) + 1}",
            "ts": time.time(),
            "profile": profile_name,
            "cause": cause,
            "missing_skill": missing_skill,
            "wrong_tool": wrong_tool,
            "bad_assumption": bad_assumption,
            "proposed_rule": proposed_rule,
            "regression_case": regression_case,
        }
        entries.append(entry)
        self.feedback_path.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
        return entry

    def propose_profile_update(self, profile_name: str, extra_rule: str, supervisor_token: str | None = None) -> Path:
        self._verify_supervisor(supervisor_token)
        prof_path = self.v4_root / "profiles" / f"{profile_name}.json"
        orig_text = prof_path.read_text(encoding="utf-8")
        data = json.loads(orig_text)
        data["role"] = f"{data['role']} | Rule: {extra_rule}"
        new_text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        diff = "".join(
            difflib.unified_diff(
                orig_text.splitlines(keepends=True),
                new_text.splitlines(keepends=True),
                fromfile=f"profiles/{profile_name}.json",
                tofile=f"profiles/{profile_name}.json",
            )
        )
        prop_file = self.proposals_dir / f"{profile_name}_{int(time.time())}.patch"
        prop_file.write_text(diff, encoding="utf-8")
        return prop_file

    def _enforce_policy_gate(
        self,
        action: str,
        scope: str,
        supervisor_token: str | None,
        approved_by: str | None = None,
        approval_source: str | None = None,
        approval_grant: dict[str, Any] | None = None,
    ) -> None:
        # supervisor_token authenticates the supervisor only; it never counts as user approval.
        self._verify_supervisor(supervisor_token)
        dg = evaluate_decision_gate(
            action,
            actor_role="supervisor",
            approved_by=approved_by,
            approval_source=approval_source,
            approval_grant=approval_grant,
            expected_scope=scope,
            grant_ledger=self.grant_ledger,
            require_grant=True,
            require_provenance=True,
            provenance_verifier=self._provenance_verifier,
        )
        if not dg["allowed"]:
            raise PermissionError(f"Decision gate blocked {action}: {dg['reason']}")

    def apply_profile_rule(
        self,
        profile_name: str,
        extra_rule: str,
        supervisor_token: str | None = None,
        *,
        approved_by: str | None = None,
        approval_source: str | None = None,
        approval_grant: dict[str, Any] | None = None,
    ) -> str:
        """Apply a reversible profile rule update only with valid supervisor key and explicit user grant."""
        self._enforce_policy_gate(
            "security_policy_change",
            f"profile:{profile_name}",
            supervisor_token,
            approved_by=approved_by,
            approval_source=approval_source,
            approval_grant=approval_grant,
        )
        prof_path = self.v4_root / "profiles" / f"{profile_name}.json"
        data = json.loads(prof_path.read_text(encoding="utf-8"))
        data["role"] = f"{data['role']} | Rule: {extra_rule}"
        prof_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.v4_root), "add", f"profiles/{profile_name}.json"], check=True)
        subprocess.run(
            ["git", "-C", str(self.v4_root), "commit", "-m", f"skill-update({profile_name}): {extra_rule[:50]}"],
            check=True,
            capture_output=True,
        )
        return subprocess.check_output(["git", "-C", str(self.v4_root), "rev-parse", "--short", "HEAD"], text=True).strip()

    def rollback_last_update(
        self,
        supervisor_token: str | None = None,
        *,
        approved_by: str | None = None,
        approval_source: str | None = None,
        approval_grant: dict[str, Any] | None = None,
    ) -> str:
        self._enforce_policy_gate(
            "destructive_reset",
            "git:HEAD",
            supervisor_token,
            approved_by=approved_by,
            approval_source=approval_source,
            approval_grant=approval_grant,
        )
        subprocess.run(["git", "-C", str(self.v4_root), "revert", "--no-edit", "HEAD"], check=True, capture_output=True)
        return subprocess.check_output(["git", "-C", str(self.v4_root), "rev-parse", "--short", "HEAD"], text=True).strip()

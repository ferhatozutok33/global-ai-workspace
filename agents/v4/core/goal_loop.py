"""Goal-Driven Development Loop Engine (V4.4 security-hardened): hash-verified file ownership, process-tree timeout cancellation, atomic lock unload, and sealed contracts."""
from __future__ import annotations

import concurrent.futures
import hashlib
import inspect
import json
import os
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from .resources import check_resources, unload_if_unowned
from .reviewer import ReviewCache, enforce_pre_execution_design_gate, max_severity_tier
from .routing import AdaptiveRouter, SupervisorRouter

MODE_DEFAULTS = {
    "FAST": {"iteration_budget": 3, "call_budget": 10, "time_budget_sec": 300},
    "STANDARD": {"iteration_budget": 6, "call_budget": 30, "time_budget_sec": 900},
    "DEEP": {"iteration_budget": 12, "call_budget": 80, "time_budget_sec": 2400},
}

EPHEMERAL_CACHE_PARTS = {".pytest_cache", "__pycache__", ".ruff_cache", ".mypy_cache"}


class GoalIntegrityError(PermissionError):
    """Raised when acceptance criteria, evaluator, fixtures, or references are tampered with."""


class GoalSafetyError(RuntimeError):
    """Raised when rollback or edit would overwrite concurrent user/agent changes."""


class GoalExecutionContext:
    """Tracks cancel_event and spawned child subprocesses so timeout kills process trees immediately."""

    def __init__(self) -> None:
        self.cancel_event = threading.Event()
        self._lock = threading.Lock()
        self._procs: list[subprocess.Popen[Any]] = []

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def run_subprocess(self, cmd: list[str], cwd: Path, timeout_sec: float | None = None) -> subprocess.CompletedProcess[str]:
        if self.cancel_event.is_set():
            raise TimeoutError("Goal execution cancelled")
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=creationflags,
        )
        with self._lock:
            self._procs.append(proc)
        try:
            deadline = time.monotonic() + timeout_sec if timeout_sec is not None else None
            while True:
                if self.cancel_event.is_set():
                    self._kill_proc_tree(proc)
                    raise TimeoutError("Goal subprocess terminated on cancellation/timeout")
                rc = proc.poll()
                if rc is not None:
                    out, err = proc.communicate()
                    return subprocess.CompletedProcess(cmd, rc, out, err)
                if deadline is not None and time.monotonic() >= deadline:
                    self._kill_proc_tree(proc)
                    raise TimeoutError(f"Subprocess exceeded {timeout_sec}s")
                time.sleep(0.05)
        finally:
            with self._lock:
                if proc in self._procs:
                    self._procs.remove(proc)

    @staticmethod
    def _kill_proc_tree(proc: subprocess.Popen[Any]) -> None:
        if proc.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=5)
            else:
                proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def cancel_and_terminate(self) -> None:
        self.cancel_event.set()
        with self._lock:
            procs = list(self._procs)
        for p in procs:
            self._kill_proc_tree(p)


@dataclass
class GoalContract:
    goal_id: str
    mode: str
    objective: str
    scope: str
    reference_inputs: list[str]
    functional_requirements: list[str]
    acceptance_criteria: dict[str, Any]
    hard_constraints: list[str]
    quality_metrics: list[str]
    baseline: dict[str, Any]
    evaluation_method: str
    allowed_tools: list[str]
    allowed_files: list[str]
    protected_paths: list[str] = field(default_factory=list)
    time_budget_sec: int = 900
    iteration_budget: int = 6
    call_budget: int = 30
    resource_limits: dict[str, Any] = field(default_factory=lambda: {"max_concurrent_local": 1, "unload_before_heavy_render": True})
    stop_conditions: list[str] = field(default_factory=lambda: ["all_criteria_passed", "stagnation_3", "budget_exhausted", "user_stop"])
    rollback_strategy: str = "scoped_best_checkpoint"
    final_deliverables: list[str] = field(default_factory=lambda: ["verified_changes", "evaluation_evidence", "checkpoint_ref"])
    seal: str = ""

    def compute_seal(self, project_root: Path | None = None) -> str:
        """Hash acceptance criteria, evaluation config, baseline, reference inputs, and protected evaluator/fixture files."""
        protected_hashes: dict[str, str] = {}
        if project_root is not None:
            for rel in sorted(set(self.protected_paths + self.reference_inputs)):
                p = project_root / rel
                if p.is_file():
                    protected_hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
                elif p.exists():
                    protected_hashes[rel] = "dir_exists"
                else:
                    protected_hashes[rel] = "missing"
        payload = json.dumps(
            {
                "acceptance_criteria": self.acceptance_criteria,
                "hard_constraints": self.hard_constraints,
                "evaluation_method": self.evaluation_method,
                "baseline": self.baseline,
                "reference_inputs": self.reference_inputs,
                "protected_hashes": protected_hashes,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def __post_init__(self) -> None:
        m = self.mode.upper()
        if m not in MODE_DEFAULTS:
            raise ValueError(f"Unsupported mode: {self.mode}")
        self.mode = m


def _git(repo: Path, args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=check, timeout=15)


def _git_head(repo: Path) -> str:
    if not (repo / ".git").exists():
        return ""
    res = _git(repo, ["rev-parse", "--short", "HEAD"], check=False)
    return res.stdout.strip() if res.returncode == 0 else ""


def _git_changed_files(repo: Path) -> list[str]:
    if not (repo / ".git").exists():
        return []
    res = _git(repo, ["status", "--porcelain", "-uall"], check=False)
    files: list[str] = []
    for line in res.stdout.splitlines():
        if len(line) >= 4:
            path_part = line[3:].strip().split(" -> ")[-1].strip('"')
            p = Path(path_part)
            if any(part in EPHEMERAL_CACHE_PARTS for part in p.parts):
                continue
            files.append(p.as_posix())
    return files


def _git_dirty(repo: Path) -> bool:
    return bool(_git_changed_files(repo))


def _snapshot_file_hashes(repo: Path, rel_paths: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for rel in sorted(set(rel_paths)):
        norm = Path(rel).as_posix()
        p = repo / norm
        out[norm] = hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.is_file() else "__MISSING__"
    return out


def _verify_expected_hashes(repo: Path, expected_hashes: dict[str, str]) -> None:
    if not expected_hashes:
        return
    current = _snapshot_file_hashes(repo, list(expected_hashes.keys()))
    drifted = [k for k, v in expected_hashes.items() if current.get(k) != v]
    if drifted:
        raise GoalSafetyError(f"Concurrent user/agent edit detected in allowed_files: {drifted}")


def _check_scope_ownership(repo: Path, allowed_files: list[str], expected_head: str) -> None:
    if not (repo / ".git").exists():
        return
    cur_head = _git_head(repo)
    if expected_head and cur_head != expected_head:
        raise GoalSafetyError(f"External git commit detected ({expected_head} -> {cur_head}); aborting to preserve user changes")
    if allowed_files:
        allowed_norm = {Path(f).as_posix() for f in allowed_files}
        changed = _git_changed_files(repo)
        unexpected = [f for f in changed if f not in allowed_norm]
        if unexpected:
            raise GoalSafetyError(f"Concurrent changes outside allowed_files detected: {unexpected}")


def _git_checkpoint(repo: Path, allowed_files: list[str], expected_head: str, message: str) -> str:
    if not (repo / ".git").exists():
        return ""
    _check_scope_ownership(repo, allowed_files, expected_head)
    if allowed_files:
        _git(repo, ["add", "--", *allowed_files])
    else:
        _git(repo, ["add", "-A"])
    diff = _git(repo, ["diff", "--cached", "--quiet"], check=False)
    if diff.returncode == 0:
        return _git_head(repo)
    _git(repo, ["commit", "-m", message, "-q"])
    return _git_head(repo)


def _git_restore_checkpoint(repo: Path, ref: str, allowed_files: list[str], expected_head: str) -> None:
    if not ref or not (repo / ".git").exists():
        return
    _check_scope_ownership(repo, allowed_files, expected_head)
    if allowed_files:
        tracked_in_ref = set(_git(repo, ["ls-tree", "-r", "--name-only", ref], check=False).stdout.splitlines())
        to_checkout = [f for f in allowed_files if Path(f).as_posix() in tracked_in_ref]
        if to_checkout:
            _git(repo, ["checkout", ref, "--", *to_checkout])
    else:
        _git(repo, ["checkout", ref, "--", "."])


def _invoke_with_optional_ctx(fn: Callable[..., Any], *args: Any, ctx: GoalExecutionContext) -> Any:
    """Pass ctx as keyword arg if callback accepts it; otherwise call with positional args."""
    try:
        sig = inspect.signature(fn)
        if "ctx" in sig.parameters:
            return fn(*args, ctx=ctx)
    except Exception:
        pass
    return fn(*args)


def _run_with_timeout(fn: Callable[[], Any], timeout_sec: float, ctx: GoalExecutionContext) -> tuple[Any, bool]:
    """Run fn under deadline; on timeout cancel ctx/subprocesses and verify thread stopped cleanly."""
    if timeout_sec <= 0:
        err = TimeoutError("Goal time budget exhausted before call")
        err.stopped_cleanly = True  # type: ignore[attr-defined]
        raise err
    done_ev = threading.Event()
    result_box: dict[str, Any] = {}

    def _wrapper() -> None:
        try:
            result_box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001
            result_box["error"] = exc
        finally:
            done_ev.set()

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    fut = pool.submit(_wrapper)
    try:
        fut.result(timeout=timeout_sec)
        if "error" in result_box:
            raise result_box["error"]
        return result_box.get("value"), True
    except concurrent.futures.TimeoutError as exc:
        ctx.cancel_and_terminate()
        stopped_cleanly = done_ev.wait(timeout=3.0)
        pool.shutdown(wait=False, cancel_futures=True)
        err = TimeoutError("Goal step exceeded remaining time budget")
        err.stopped_cleanly = stopped_cleanly  # type: ignore[attr-defined]
        raise err from exc
    finally:
        pool.shutdown(wait=False)


class GoalRunner:
    """Executes bounded, worktree/scope-safe, hash-verified, lock-safe iterative development loops."""

    def __init__(self, v4_root: Path, cfg: dict[str, Any]):
        self.v4_root = v4_root
        self.cfg = cfg
        self.goals_dir = v4_root / "state" / "goals"
        self.goals_dir.mkdir(parents=True, exist_ok=True)
        self.router = SupervisorRouter(v4_root / "state" / "supervisor_state.json", cfg)

    def state_path(self, goal_id: str) -> Path:
        return self.goals_dir / f"{goal_id}.json"

    def load_state(self, goal_id: str) -> dict[str, Any]:
        return json.loads(self.state_path(goal_id).read_text(encoding="utf-8"))

    def save_state(self, state: dict[str, Any]) -> None:
        self.state_path(state["contract"]["goal_id"]).write_text(
            json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    def list_goals(self) -> list[dict[str, Any]]:
        out = []
        for p in sorted(self.goals_dir.glob("*.json")):
            d = json.loads(p.read_text(encoding="utf-8"))
            out.append({
                "goal_id": d["contract"]["goal_id"],
                "mode": d["contract"]["mode"],
                "status": d["status"],
                "iteration": d["current_iteration"],
                "best_score": d["best_score"],
                "best_checkpoint": d["best_checkpoint"],
            })
        return out

    def stop_goal(self, goal_id: str, reason: str = "user_requested_stop") -> dict[str, Any]:
        st = self.load_state(goal_id)
        st["stop_requested"] = True
        st["status"] = "STOPPED"
        st["next_action"] = f"Stopped: {reason}. Resume via v4ctl goal-resume --id {goal_id}"
        unloaded, skip_reason = unload_if_unowned(
            self.cfg["provider"]["endpoint"],
            self.cfg["provider"]["model"],
            owner_id=goal_id,
        )
        st["vram_unloaded"] = unloaded
        st["unload_skipped_reason"] = skip_reason
        self.save_state(st)
        return st

    def _verify_integrity(
        self,
        contract: GoalContract,
        state: dict[str, Any],
        project_root: Path,
        user_approved_change: bool = False,
    ) -> None:
        expected_seal = state["contract"]["seal"]
        current_seal = contract.compute_seal(project_root)
        if current_seal != expected_seal and not user_approved_change:
            raise GoalIntegrityError("Acceptance criteria, evaluator, fixtures, or references modified without user approval")

    def create_isolated_worktree(self, repo: Path, goal_id: str, worktree_path: Path) -> Path:
        branch = f"goal/{goal_id}"
        _git(repo, ["worktree", "add", "-b", branch, str(worktree_path), "HEAD"])
        return worktree_path

    def _handle_timeout_cleanup(
        self,
        project_root: Path,
        contract: GoalContract,
        state: dict[str, Any],
        phase: str,
        exc: TimeoutError,
        post_hashes: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Safely roll back unverified Goal changes on clean timeout, or block if termination/ownership is unverified."""
        stopped_cleanly = bool(getattr(exc, "stopped_cleanly", False))
        state["remaining_budget"]["time_sec"] = 0.0
        state["timeout_clean_stop"] = stopped_cleanly
        if not stopped_cleanly:
            state["status"] = "BLOCKED"
            state["next_action"] = f"Time budget exceeded during {phase}, but worker did not stop cleanly; workspace blocked."
            self.save_state(state)
            return state
        expected_head = state.get("expected_head", "")
        try:
            _check_scope_ownership(project_root, contract.allowed_files, expected_head)
            if post_hashes is not None:
                _verify_expected_hashes(project_root, post_hashes)
            if state.get("best_checkpoint"):
                _git_restore_checkpoint(project_root, state["best_checkpoint"], contract.allowed_files, expected_head)
                state["expected_file_hashes"] = _snapshot_file_hashes(project_root, contract.allowed_files)
        except GoalSafetyError as safety_exc:
            state["status"] = "BLOCKED"
            state["next_action"] = str(safety_exc)
            self.save_state(state)
            return state
        state["status"] = "BUDGET_EXHAUSTED"
        state["next_action"] = f"Time budget exceeded during {phase}; unverified changes rolled back to best checkpoint."
        self.save_state(state)
        return state

    def run_goal(
        self,
        contract: GoalContract,
        project_root: Path,
        evaluate_fn: Callable[..., dict[str, Any]],
        improve_fn: Callable[..., dict[str, Any]],
        diagnose_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        resume: bool = False,
        allow_dirty_start: bool = False,
        stagnation_limit: int = 3,
        design_review_context: dict[str, Any] | None = None,
        review_cache: ReviewCache | None = None,
        trusted_project_id: str | None = None,
    ) -> dict[str, Any]:
        """Run or resume a Goal Contract loop safely."""
        self.router.get_state()
        exec_ctx = GoalExecutionContext()

        # Finding #8: DEEP mode floor can NEVER be downgraded by caller-supplied context.
        eff_ctx: dict[str, Any] | None = None
        if design_review_context is None:
            if contract.mode == "DEEP":
                eff_ctx = {
                    "task_category": "architecture",
                    "complexity": "high",
                    "risk_level": "high",
                    "requires_write": True,
                    "architectural_change": True,
                    "scope": list(contract.allowed_files),
                    "execution_scope": list(contract.allowed_files),
                }
        elif isinstance(design_review_context, dict) and design_review_context:
            eff_ctx = dict(design_review_context)
            if contract.mode == "DEEP":
                eff_ctx["complexity"] = max_severity_tier("high", str(eff_ctx.get("complexity", "low")))
                eff_ctx["risk_level"] = max_severity_tier("high", str(eff_ctx.get("risk_level", "low")))
                eff_ctx["requires_write"] = True
                eff_ctx["architectural_change"] = True
        else:
            eff_ctx = design_review_context

        if eff_ctx is not None:
            active_cache = review_cache or ReviewCache(self.v4_root / "state" / "review_cache.json")
            dr_check = enforce_pre_execution_design_gate(
                AdaptiveRouter(self.router),
                eff_ctx,
                review_cache=active_cache,
                trusted_project_id=str(trusted_project_id or project_root.name).strip(),
                trusted_base_revision=_git_head(project_root) or None,
                trusted_execution_scope=list(contract.allowed_files),
            )
            if not dr_check["allowed"]:
                return {
                    "status": "BLOCKED",
                    "reason": "design_review_gate_blocked",
                    "design_review": dr_check["design_review"],
                    "design_review_gate": dr_check["gate"],
                    "scope_delta": dr_check["scope_delta"],
                    "attestation": dr_check.get("attestation"),
                    "next_action": "Verify findings, record attested ReviewCache entry, revise plan if BLOCKING/HIGH confirmed, or complete required expert review before starting goal loop.",
                }
        else:
            dr_check = None

        if not resume and _git_dirty(project_root) and not allow_dirty_start:
            return {
                "status": "BLOCKED",
                "reason": "dirty_working_tree_detected_preserve_user_changes",
                "next_action": "Commit/stash user changes or use create_isolated_worktree().",
            }

        sp = self.state_path(contract.goal_id)
        if resume and sp.exists():
            state = self.load_state(contract.goal_id)
            if state.get("status") == "BLOCKED" and state.get("timeout_clean_stop") is False:
                return state
            self._verify_integrity(contract, state, project_root)
            expected_head = state.get("expected_head", "")
            try:
                _check_scope_ownership(project_root, contract.allowed_files, expected_head)
                _verify_expected_hashes(project_root, state.get("expected_file_hashes", {}))
            except GoalSafetyError as exc:
                state["status"] = "BLOCKED"
                state["next_action"] = str(exc)
                self.save_state(state)
                return state
            state["stop_requested"] = False
            state["status"] = "RUNNING"
            self.save_state(state)
        else:
            contract.seal = contract.compute_seal(project_root)
            base_eval, _ = _run_with_timeout(
                lambda: _invoke_with_optional_ctx(evaluate_fn, project_root, ctx=exec_ctx),
                float(contract.time_budget_sec),
                exec_ctx,
            )
            base_ref = _git_head(project_root)
            state = {
                "contract": asdict(contract),
                "project_root": str(project_root),
                "status": "RUNNING",
                "stop_requested": False,
                "current_iteration": 0,
                "best_score": float(base_eval.get("score", 0.0)),
                "best_checkpoint": base_ref,
                "expected_head": base_ref,
                "expected_file_hashes": _snapshot_file_hashes(project_root, contract.allowed_files),
                "latest_evaluation": base_eval,
                "failed_criteria": base_eval.get("failed_criteria", []),
                "experiment_history": [{"iter": 0, "kind": "baseline", "eval": base_eval, "checkpoint": base_ref}],
                "remaining_budget": {
                    "iterations": contract.iteration_budget,
                    "calls": contract.call_budget,
                    "time_sec": float(contract.time_budget_sec),
                },
                "qwen_calls": 0,
                "next_action": "Begin iteration 1",
            }
            if dr_check is not None:
                state["design_review"] = dr_check["design_review"]
                state["design_review_gate"] = dr_check["gate"]
                state["scope_delta"] = dr_check["scope_delta"]
            self.save_state(state)
            if base_eval.get("passed"):
                state["status"] = "ACHIEVED"
                state["next_action"] = "Already passing at baseline; skipped unnecessary worker/Qwen calls."
                self.save_state(state)
                return state

        initial_rem_time = float(state["remaining_budget"]["time_sec"])
        t_session_start = time.monotonic()
        no_progress_streak = 0
        seen_signatures: list[str] = []

        while (
            state["remaining_budget"]["iterations"] > 0
            and state["remaining_budget"]["calls"] > 0
            and state["remaining_budget"]["time_sec"] > 0
        ):
            rem_time = initial_rem_time - (time.monotonic() - t_session_start)
            state["remaining_budget"]["time_sec"] = round(max(0.0, rem_time), 3)
            if rem_time <= 0:
                state["status"] = "BUDGET_EXHAUSTED"
                state["next_action"] = "Time budget exhausted; best verified checkpoint preserved."
                break
            st_disk = self.load_state(contract.goal_id)
            if st_disk.get("stop_requested"):
                state["status"] = "STOPPED"
                break

            res = check_resources(self.cfg, autonomous=False, for_inference=False)
            if not res["ok"]:
                state["status"] = "BLOCKED"
                state["next_action"] = f"Resource guard blocked: {res['reasons']}"
                break

            self._verify_integrity(contract, state, project_root)
            try:
                _check_scope_ownership(project_root, contract.allowed_files, state.get("expected_head", ""))
                _verify_expected_hashes(project_root, state.get("expected_file_hashes", {}))
            except GoalSafetyError as exc:
                state["status"] = "BLOCKED"
                state["next_action"] = str(exc)
                self.save_state(state)
                return state

            diag_info: dict[str, Any] = {"skipped_qwen": True}
            if diagnose_fn is not None and state["latest_evaluation"].get("failed_criteria"):
                try:
                    diag_info, _ = _run_with_timeout(lambda: diagnose_fn(state["latest_evaluation"]), rem_time, exec_ctx)
                except TimeoutError:
                    state["remaining_budget"]["time_sec"] = 0.0
                    state["status"] = "BUDGET_EXHAUSTED"
                    state["next_action"] = "Time budget exceeded during diagnose; best checkpoint preserved."
                    break
                if not diag_info.get("skipped_qwen", True):
                    state["qwen_calls"] += 1
                    state["remaining_budget"]["calls"] -= 1
                    if state["remaining_budget"]["calls"] <= 0:
                        state["status"] = "BUDGET_EXHAUSTED"
                        state["next_action"] = "Call budget exhausted after diagnose; best verified checkpoint preserved."
                        break

            it = state["current_iteration"] + 1
            state["current_iteration"] = it
            state["remaining_budget"]["iterations"] -= 1
            state["remaining_budget"]["calls"] -= 1

            rem_time = initial_rem_time - (time.monotonic() - t_session_start)
            try:
                imp, _ = _run_with_timeout(
                    lambda: _invoke_with_optional_ctx(improve_fn, project_root, it, {"eval": state["latest_evaluation"], "diag": diag_info}, ctx=exec_ctx),
                    rem_time,
                    exec_ctx,
                )
            except TimeoutError as exc:
                return self._handle_timeout_cleanup(project_root, contract, state, "improve", exc)

            if isinstance(imp, dict) and imp.get("target_provider") == "codex":
                self.router.assert_dispatch_allowed(target_provider="codex", role="worker")

            self._verify_integrity(contract, state, project_root)
            # Snapshot allowed_files right after improve_fn so external edits during evaluate_fn are caught too
            post_improve_hashes = _snapshot_file_hashes(project_root, contract.allowed_files)

            rem_time = initial_rem_time - (time.monotonic() - t_session_start)
            try:
                ev, _ = _run_with_timeout(
                    lambda: _invoke_with_optional_ctx(evaluate_fn, project_root, ctx=exec_ctx),
                    rem_time,
                    exec_ctx,
                )
            except TimeoutError as exc:
                return self._handle_timeout_cleanup(project_root, contract, state, "evaluate", exc, post_hashes=post_improve_hashes)

            # Verify no user edit happened to allowed_files while evaluate_fn ran
            try:
                _verify_expected_hashes(project_root, post_improve_hashes)
            except GoalSafetyError as exc:
                state["status"] = "BLOCKED"
                state["next_action"] = str(exc)
                self.save_state(state)
                return state

            score = float(ev.get("score", 0.0))
            failed = ev.get("failed_criteria", [])
            sig = json.dumps({"failed": failed, "err": ev.get("error_signature", "")}, sort_keys=True)
            seen_signatures.append(sig)
            expected_head = state.get("expected_head", "")

            try:
                if ev.get("passed"):
                    ckpt = _git_checkpoint(project_root, contract.allowed_files, expected_head, f"goal({contract.goal_id}): iter {it} achieved")
                    state["best_score"] = score
                    state["best_checkpoint"] = ckpt
                    state["expected_head"] = ckpt
                    state["expected_file_hashes"] = _snapshot_file_hashes(project_root, contract.allowed_files)
                    state["latest_evaluation"] = ev
                    state["failed_criteria"] = []
                    state["status"] = "ACHIEVED"
                    state["next_action"] = "All acceptance criteria passed; run final independent verification."
                    state["remaining_budget"]["time_sec"] = round(max(0.0, initial_rem_time - (time.monotonic() - t_session_start)), 3)
                    state["experiment_history"].append({"iter": it, "status": "ACHIEVED", "eval": ev, "checkpoint": ckpt})
                    self.save_state(state)
                    return state

                if score > state["best_score"]:
                    ckpt = _git_checkpoint(project_root, contract.allowed_files, expected_head, f"goal({contract.goal_id}): iter {it} improved score={score}")
                    state["best_score"] = score
                    state["best_checkpoint"] = ckpt
                    state["expected_head"] = ckpt
                    state["expected_file_hashes"] = _snapshot_file_hashes(project_root, contract.allowed_files)
                    state["latest_evaluation"] = ev
                    state["failed_criteria"] = failed
                    no_progress_streak = 0
                    action = "kept_improvement"
                else:
                    if state["best_checkpoint"]:
                        _git_restore_checkpoint(project_root, state["best_checkpoint"], contract.allowed_files, expected_head)
                    state["expected_file_hashes"] = _snapshot_file_hashes(project_root, contract.allowed_files)
                    no_progress_streak += 1
                    action = "rolled_back_to_best"
            except GoalSafetyError as exc:
                state["status"] = "BLOCKED"
                state["next_action"] = str(exc)
                self.save_state(state)
                return state

            state["experiment_history"].append({
                "iter": it,
                "action": action,
                "score": score,
                "failed_criteria": failed,
                "best_checkpoint": state["best_checkpoint"],
            })
            state["remaining_budget"]["time_sec"] = round(max(0.0, initial_rem_time - (time.monotonic() - t_session_start)), 3)
            self.save_state(state)

            if no_progress_streak >= stagnation_limit or (len(seen_signatures) >= stagnation_limit and len(set(seen_signatures[-stagnation_limit:])) == 1):
                state["status"] = "STAGNATED"
                state["next_action"] = "Stagnation detected (no measurable progress); change approach or escalate (no Codex under Gemini)."
                self.save_state(state)
                return state

        if state["status"] == "RUNNING":
            state["status"] = "BUDGET_EXHAUSTED"
            state["next_action"] = "Iteration, call, or time budget exhausted; best verified checkpoint preserved."
        self.save_state(state)
        return state

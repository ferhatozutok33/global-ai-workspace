"""Idle-aware, priority-fair, deduplicated project task scheduler and autonomous runner."""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from .kanban import KanbanStore, compute_fingerprint
from .resources import ResourceBusyError, _pid_alive, check_resources, get_lock_owner, unload_ollama_model
from .reviewer import SupervisorReviewer
from .sandbox import SKIP_DIRS, git_short_head
from .static_scan import scan_python_candidates
from .telemetry import TelemetryStore
from .tools import ToolDispatcher
from .worker import run_worker_task


def _git_head(root: Path) -> str:
    return git_short_head(root, fallback="nogit")


def _project_tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file() and not any(part in SKIP_DIRS for part in p.relative_to(root).parts):
            try:
                st = p.stat()
                h.update(f"{p.relative_to(root).as_posix()}:{st.st_mtime_ns}:{st.st_size}".encode("utf-8"))
            except OSError:
                continue
    return h.hexdigest()[:16]


def _build_candidates(proj: dict[str, Any], rev: str) -> list[tuple[str, str, str]]:
    pid = proj["id"]
    root = Path(proj["root_path"])
    candidates: list[tuple[str, str, str]] = [
        ("bug_hunter", f"Bug hunt in {pid}", f"Inspect project {pid} (rev {rev}) for verifiable bugs only. Return no_findings=true if clean."),
        ("doc_auditor", f"Doc audit in {pid}", f"Check documentation vs current project files in {pid}."),
        ("code_auditor", f"Code & log audit in {pid}", f"Summarize key modules, logs, and complexity hotspots in {pid}."),
        ("test_analyst", f"Test gap check in {pid}", f"List files and inspect test coverage gaps in {pid}."),
    ]
    if any((root / name).exists() for name in ("STATUS.md", "PROJECT_CONTEXT.md", "DEVIR.md", "INDEX.md")):
        candidates.append(("memory_curator", f"Memory consistency in {pid}", f"Check project memory files in {pid} for inconsistencies or stale pointers."))
    if rev != "nogit":
        candidates.append(("bug_hunter", f"Git diff review in {pid} ({rev})", f"Use git_log and git_diff to inspect recent changes in {pid} (rev {rev})."))
    return candidates


def run_scheduler_cycle(
    cfg: dict[str, Any],
    projects_cfg: dict[str, Any],
    kanban: KanbanStore,
    dry_run: bool = True,
    autonomous: bool = False,
    ignore_idle: bool = False,
) -> dict[str, Any]:
    """Generate candidate tasks fairly across registered projects without rescanning unchanged files."""
    if autonomous and not cfg.get("scheduler", {}).get("autonomous_enabled", False):
        return {"ok": False, "paused": True, "reasons": ["autonomous_disabled_by_config"], "planned": []}

    res = check_resources(cfg, autonomous=autonomous, mid_run=False, ignore_idle=ignore_idle)
    if not res["ok"]:
        return {"ok": False, "paused": True, "reasons": res["reasons"], "planned": []}

    registered = [p for p in projects_cfg.get("projects", []) if p.get("enabled", False)]
    registered.sort(key=lambda x: int(x.get("priority", 5)))
    max_tasks = int(cfg.get("scheduler", {}).get("max_tasks_per_run", 3))
    planned: list[dict[str, Any]] = []

    existing = kanban._load()["seen_task_fingerprints"] if dry_run else {}
    for proj in registered:
        if len(planned) >= max_tasks:
            break
        pid = proj["id"]
        root = Path(proj["root_path"])
        if not root.exists():
            continue
        rev = _git_head(root)
        digest = _project_tree_digest(root)

        for profile, title, prompt in _build_candidates(proj, rev):
            if len(planned) >= max_tasks:
                break
            fp = compute_fingerprint(pid, profile, rev, digest)
            if dry_run:
                planned.append({
                    "project_id": pid,
                    "profile": profile,
                    "title": title,
                    "fingerprint": fp,
                    "would_skip_duplicate": fp in existing,
                    "dry_run": True,
                })
            else:
                res_enq = kanban.enqueue(pid, profile, title, prompt, fp, priority=int(proj.get("priority", 5)))
                if res_enq.get("enqueued"):
                    planned.append({"project_id": pid, "profile": profile, "fingerprint": fp, **res_enq})

    return {"ok": True, "paused": False, "dry_run": dry_run, "planned": planned}


def run_autonomous_cycle(
    v4_root: Path,
    cfg: dict[str, Any],
    projects_cfg: dict[str, Any],
    ignore_idle: bool = False,
) -> dict[str, Any]:
    """Execute one bounded autonomous cycle: recover orphans -> plan -> atomic claim -> run -> save Needs Review."""
    kanban = KanbanStore(v4_root / "state" / "kanban.json")
    reviewer = SupervisorReviewer(v4_root / "state" / "metrics.json", kanban)
    summary_path = v4_root / "state" / "last_autonomous_run.json"

    lock_owner = get_lock_owner()
    kanban.recover_orphaned_running(_pid_alive, lock_owner=lock_owner)
    if lock_owner is not None:
        out = {"ts": time.time(), "status": "PAUSED", "reasons": ["inference_lock_busy"], "executed": []}
        summary_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
        return out

    sched = run_scheduler_cycle(cfg, projects_cfg, kanban, dry_run=False, autonomous=True, ignore_idle=ignore_idle)

    if not sched["ok"]:
        out = {"ts": time.time(), "status": "PAUSED", "reasons": sched["reasons"], "executed": []}
        summary_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
        return out

    pending = kanban.list_tasks(state="Pending")
    if not pending:
        out = {"ts": time.time(), "status": "IDLE_NO_WORK", "reasons": ["no_pending_tasks_model_not_loaded"], "executed": []}
        summary_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
        return out

    proj_map = {p["id"]: p for p in projects_cfg.get("projects", []) if p.get("enabled", False)}
    max_tasks = int(cfg.get("scheduler", {}).get("max_tasks_per_run", 3))
    executed: list[dict[str, Any]] = []

    # Group pending tasks by profile context_size first to avoid 9-10s context-switch reloads
    profile_cache: dict[str, dict[str, Any]] = {}

    def _get_profile(name: str) -> dict[str, Any]:
        if name not in profile_cache:
            pfile = v4_root / "profiles" / f"{name}.json"
            profile_cache[name] = json.loads(pfile.read_text(encoding="utf-8")) if pfile.exists() else {}
        return profile_cache[name]

    def _ctx_sort_key(t: dict[str, Any]) -> tuple[int, int]:
        ctx = int(_get_profile(t["profile"]).get("context_size", cfg["provider"]["default_context"]))
        return (ctx, int(t.get("priority", 5)))

    pending_grouped = sorted(pending, key=_ctx_sort_key)

    for task in pending_grouped[:max_tasks]:
        proj = proj_map.get(task["project_id"])
        if not proj:
            kanban.transition(task["id"], "Blocked", review_note="Project disabled or missing")
            continue
        prof = _get_profile(task["profile"])
        prompt_to_run = task["prompt"]
        if task["profile"] == "bug_hunter":
            sc = scan_python_candidates(Path(proj["root_path"]), v4_root / "state" / f"static_{proj['id']}.json")
            # Ruff clean/cache-hit NEVER proves absence of algorithmic or project-specific logic bugs;
            # unchanged projects are already deduplicated via Kanban task fingerprints.
            if sc.get("candidates"):
                prompt_to_run += (
                    f"\nDeterministic static candidates ({sc.get('status')}; verify with read_file before reporting): "
                    f"{json.dumps(sc['candidates'][:10], ensure_ascii=False)}"
                )
            elif sc.get("status") == "no_python_files":
                prompt_to_run += "\nNote: No Python files found for Ruff static scan; inspect project logic/files directly."
            else:
                prompt_to_run += (
                    f"\nNote: Ruff static scan ({sc.get('status')}) found 0 lint/security candidates; "
                    "still verify algorithmic/logic/contract defects via read_file."
                )
        if get_lock_owner() is not None:
            executed.append({"task_id": task["id"], "profile": task["profile"], "state": "Pending", "reason": "inference_lock_busy"})
            break

        claimed = kanban.claim_task(task["id"], owner_pid=os.getpid(), owner_tag="autonomous_scheduler")
        if not claimed:
            continue

        try:
            res = run_worker_task(
                cfg=cfg,
                profile=prof,
                project_root=Path(proj["root_path"]),
                reports_dir=v4_root / "reports",
                task_prompt=prompt_to_run,
                autonomous=True,
                ignore_idle=ignore_idle,
            )
        except ResourceBusyError:
            kanban.release_claim(task["id"], "Pending", review_note="deferred_inference_lock_busy")
            executed.append({"task_id": task["id"], "profile": task["profile"], "state": "Pending", "reason": "inference_lock_busy"})
            break
        except Exception as exc:
            kanban.release_claim(task["id"], "Pending", review_note=f"recovered_worker_error:{type(exc).__name__}")
            executed.append({"task_id": task["id"], "profile": task["profile"], "state": "Pending", "reason": f"worker_error:{type(exc).__name__}"})
            break

        reviewer.record_execution(res)
        met = res.get("metrics", {})
        TelemetryStore(v4_root / "state" / "telemetry.jsonl").record({
            "task_id": task["id"],
            "project_id": task["project_id"],
            "task_category": task["profile"],
            "complexity": "medium",
            "risk_level": "low",
            "supervisor": "autonomous_scheduler",
            "selected_worker": cfg["provider"]["model"],
            "execution_pattern": "CASCADE" if res.get("escalate") else "SINGLE",
            "reasoning_effort": prof.get("thinking", False),
            "routing_reason": "autonomous_read_only_cycle",
            "escalated": bool(res.get("escalate")),
            "escalation_reason": res.get("escalation_reason", ""),
            "context_tokens": met.get("prompt_tokens"),
            "output_tokens": met.get("output_tokens"),
            "elapsed_sec": met.get("latency_sec"),
            "load_sec": met.get("load_sec"),
            "tool_calling_ok": met.get("tool_calls_ok", 0) > 0 if met.get("tool_calls_total", 0) > 0 else None,
            "structured_output_ok": met.get("schema_valid"),
            "verification_status": "UNVERIFIED",
            "model_calls": 1,
        })
        if res["status"] == "COMPLETED":
            disp = ToolDispatcher(Path(proj["root_path"]), v4_root / "reports", [], cfg.get("security", {}))
            rep_path = disp.write_report(f"{task['id']}_{task['profile']}.json", {"task": task, "result": res})
            kanban.release_claim(task["id"], "Needs Review", report_path=str(rep_path))
            executed.append({"task_id": task["id"], "profile": task["profile"], "state": "Needs Review", "report": str(rep_path)})
        elif res["status"] in {"PAUSED", "BLOCKED"}:
            kanban.release_claim(task["id"], "Pending", review_note=res.get("escalation_reason", ""))
            executed.append({"task_id": task["id"], "profile": task["profile"], "state": "Pending", "reason": res.get("escalation_reason", "")})
            break
        else:
            kanban.release_claim(task["id"], "Blocked", review_note=res.get("escalation_reason", ""))
            executed.append({"task_id": task["id"], "profile": task["profile"], "state": "Blocked", "reason": res.get("escalation_reason", "")})

    if cfg["provider"].get("unload_on_autonomous_pause", True):
        unload_ollama_model(cfg["provider"]["endpoint"], cfg["provider"]["model"])

    out = {"ts": time.time(), "status": "COMPLETED", "executed": executed}
    summary_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    return out

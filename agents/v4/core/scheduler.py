"""Idle-aware, priority-fair, deduplicated project task scheduler and autonomous runner."""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .kanban import KanbanStore, compute_fingerprint
from .resources import ResourceBusyError, _pid_alive, check_resources, get_lock_owner, unload_ollama_model
from .reviewer import SupervisorReviewer, is_profile_read_only, max_severity_tier
from .sandbox import SKIP_DIRS, git_short_head
from .static_scan import scan_python_candidates
from .telemetry import TelemetryStore
from .tools import ToolDispatcher
from .worker import run_worker_task


def check_ollama_available(endpoint: str, timeout_sec: float = 2.0) -> tuple[bool, str]:
    """Low-cost pre-flight probe to verify Ollama daemon reachability before claiming tasks."""
    url = f"{endpoint.rstrip('/')}/api/tags"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(url, method="GET")
        with opener.open(req, timeout=timeout_sec) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                return False, f"ollama_unavailable:http_{status}"
            return True, "ok"
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError) as exc:
        return False, f"ollama_unavailable:{type(exc).__name__}"


def _git_head(root: Path) -> str:
    return git_short_head(root, fallback="nogit")


def _project_tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    pending = [root]
    files = []
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name in SKIP_DIRS:
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if not hasattr(entry, "is_junction") or not entry.is_junction():
                                pending.append(folder / entry.name)
                        elif entry.is_file():
                            files.append((folder / entry.name, entry.stat()))
                    except OSError:
                        continue
        except OSError:
            continue
    # Preserve the original global Path ordering, including on Windows.
    for p, st in sorted(files, key=lambda item: item[0]):
        h.update(f"{p.relative_to(root).as_posix()}:{st.st_mtime_ns}:{st.st_size}".encode("utf-8"))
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

    res = check_resources(cfg, autonomous=autonomous, mid_run=False, ignore_idle=ignore_idle, for_inference=not dry_run)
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
    max_run_age_sec = float(cfg.get("scheduler", {}).get("max_task_duration_sec", 900))
    kanban.recover_orphaned_running(_pid_alive, lock_owner=lock_owner, max_run_age_sec=max_run_age_sec)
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

    if cfg.get("provider", {}).get("type", "ollama") == "ollama":
        ok_ollama, ollama_reason = check_ollama_available(cfg["provider"]["endpoint"])
        if not ok_ollama:
            out = {"ts": time.time(), "status": "PAUSED", "reasons": [ollama_reason], "executed": []}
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
        dispatch_id = claimed["dispatch_id"]

        try:
            lp = v4_root / "state" / "qwen_learning.jsonl"
            if not lp.exists():
                lp = Path.home() / ".agents" / "v4" / "state" / "qwen_learning.jsonl"
            # Finding #10: Build trusted task-level floor; task["design_review_context"] can ONLY raise severity or attach attestation.
            profile_write_capable = not is_profile_read_only(prof)
            base_dr = {
                "task_category": str(task.get("profile", "read_only_audit")),
                "complexity": str(task.get("complexity", "medium")),
                "risk_level": str(task.get("risk_level", "medium" if profile_write_capable else "low")),
                "requires_write": bool(task.get("requires_write", profile_write_capable)),
                "architectural_change": bool(task.get("architectural_change", False)),
            }
            supplied = task.get("design_review_context")
            if isinstance(supplied, dict):
                dr_ctx = dict(supplied)
                dr_ctx["complexity"] = max_severity_tier(base_dr["complexity"], str(dr_ctx.get("complexity", "low")))
                dr_ctx["risk_level"] = max_severity_tier(base_dr["risk_level"], str(dr_ctx.get("risk_level", "low")))
                dr_ctx["requires_write"] = bool(base_dr["requires_write"] or dr_ctx.get("requires_write", False))
                dr_ctx["architectural_change"] = bool(base_dr["architectural_change"] or dr_ctx.get("architectural_change", False))
            else:
                dr_ctx = base_dr
            prof_name = str(task.get("profile") or "")
            auto_mem_query = task.get("memory_query")
            if not auto_mem_query and prof_name in {"memory_curator", "doc_auditor", "research_agent"}:
                auto_mem_query = str(task.get("title") or "").strip()[:120] or None
            task_ctx_files = task.get("context_files") if isinstance(task.get("context_files"), list) else None
            res = run_worker_task(
                cfg=cfg,
                profile=prof,
                project_root=Path(proj["root_path"]),
                reports_dir=v4_root / "reports",
                task_prompt=prompt_to_run,
                autonomous=True,
                ignore_idle=ignore_idle,
                context_files=task_ctx_files,
                memory_query=auto_mem_query,
                enable_learning_hints=bool(cfg.get("worker", {}).get("enable_learning_hints", False)),
                learning_path=lp,
                design_review_context=dr_ctx,
                trusted_project_id=str(task.get("project_id") or Path(proj["root_path"]).name).strip(),
            )
        except ResourceBusyError:
            receipt = kanban.complete_dispatch(
                task["id"], dispatch_id, "Pending", outcome="deferred", review_note="deferred_inference_lock_busy"
            )
            executed.append({
                "task_id": task["id"],
                "dispatch_id": dispatch_id,
                "profile": task["profile"],
                "state": receipt["task"]["state"],
                "dispatch_status": receipt["status"],
                "reason": "inference_lock_busy",
            })
            break
        except Exception as exc:
            receipt = kanban.complete_dispatch(
                task["id"],
                dispatch_id,
                "Pending",
                outcome="deferred",
                review_note=f"recovered_worker_error:{type(exc).__name__}",
            )
            executed.append({
                "task_id": task["id"],
                "dispatch_id": dispatch_id,
                "profile": task["profile"],
                "state": receipt["task"]["state"],
                "dispatch_status": receipt["status"],
                "reason": f"worker_error:{type(exc).__name__}",
            })
            break

        if res["status"] == "COMPLETED":
            disp = ToolDispatcher(Path(proj["root_path"]), v4_root / "reports", [], cfg.get("security", {}))
            rep_path = disp.write_report(
                f"{task['id']}_{dispatch_id}_{task['profile']}.json",
                {"task": task, "dispatch_id": dispatch_id, "result": res},
            )
            receipt = kanban.complete_dispatch(
                task["id"], dispatch_id, "Needs Review", outcome="succeeded", report_path=str(rep_path)
            )
            if receipt["accepted"]:
                executed.append({
                    "task_id": task["id"],
                    "dispatch_id": dispatch_id,
                    "profile": task["profile"],
                    "state": "Needs Review",
                    "report": str(rep_path),
                })
            else:
                executed.append({
                    "task_id": task["id"],
                    "dispatch_id": dispatch_id,
                    "profile": task["profile"],
                    "state": receipt["task"]["state"],
                    "dispatch_status": receipt["status"],
                })
        elif res["status"] in {"PAUSED", "BLOCKED"}:
            receipt = kanban.complete_dispatch(
                task["id"], dispatch_id, "Pending", outcome="deferred", review_note=res.get("escalation_reason", "")
            )
            executed.append({
                "task_id": task["id"],
                "dispatch_id": dispatch_id,
                "profile": task["profile"],
                "state": receipt["task"]["state"],
                "dispatch_status": receipt["status"],
                "reason": res.get("escalation_reason", ""),
            })
            break
        else:
            receipt = kanban.complete_dispatch(
                task["id"], dispatch_id, "Blocked", outcome="failed", review_note=res.get("escalation_reason", "")
            )
            executed.append({
                "task_id": task["id"],
                "dispatch_id": dispatch_id,
                "profile": task["profile"],
                "state": receipt["task"]["state"],
                "dispatch_status": receipt["status"],
                "reason": res.get("escalation_reason", ""),
            })

        if receipt["accepted"]:
            reviewer.record_execution(res)
            met = res.get("metrics", {})
            TelemetryStore(v4_root / "state" / "telemetry.jsonl").record({
                "task_id": task["id"],
                "dispatch_id": dispatch_id,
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
                "worker_metrics": met,
            })

    if cfg["provider"].get("unload_on_autonomous_pause", True):
        unload_ollama_model(cfg["provider"]["endpoint"], cfg["provider"]["model"])

    out = {"ts": time.time(), "status": "COMPLETED", "executed": executed}
    summary_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    return out

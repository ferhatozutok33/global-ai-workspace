"""Global AI Workspace V4 CLI (v4ctl)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from core.goal_loop import GoalRunner
from core.kanban import KanbanStore
from core.memory_index import audit_memory_consistency, search_memory_passages
from core.resources import check_resources, unload_ollama_model
from core.reviewer import SupervisorReviewer
from core.routing import AdaptiveRouter, SupervisorRouter
from core.scheduler import run_autonomous_cycle, run_scheduler_cycle
from core.security_scan import run_gitleaks_scan, run_osv_scan
from core.skills_loop import SkillImprovementPipeline
from core.telemetry import (
    ObservationWindow,
    QwenLearningStore,
    TelemetryStore,
    evaluate_routing_offline,
    generate_weekly_report,
    get_profile_versions,
)
from core.worker import run_worker_task

V4_ROOT = Path(__file__).resolve().parent
CFG_PATH = V4_ROOT / "config" / "v4_config.json"
PROJ_PATH = V4_ROOT / "config" / "projects.json"


def _load_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def _save_json(p: Path, data: dict) -> None:
    p.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(prog="v4ctl", description="Global AI Workspace V4 Control CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show V4 status, resources, Kanban, and autonomous state")
    sub.add_parser("auto-on", help="Enable autonomous scheduler")
    sub.add_parser("auto-off", help="Disable autonomous scheduler")
    sub.add_parser("stop", help="Stop Qwen / unload Ollama model from VRAM")
    sub.add_parser("unload", help="Alias for stop")
    sub.add_parser("pending", help="List Needs Review reports awaiting Codex verification")
    sub.add_parser("last-run", help="Show last autonomous run report")
    sub.add_parser("metrics", help="Show resource and performance metrics")
    sub.add_parser("project-list", help="List registered and candidate projects")

    p_add = sub.add_parser("project-add", help="Register or enable a project")
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--path", required=True)
    p_add.add_argument("--priority", type=int, default=2)

    p_rem = sub.add_parser("project-remove", help="Disable/remove a project")
    p_rem.add_argument("--id", required=True)

    p_run = sub.add_parser("run", help="Run a manual local worker task")
    p_run.add_argument("--profile", required=True)
    p_run.add_argument("--project-root", required=True)
    p_run.add_argument("--prompt", required=True)
    p_run.add_argument("--large-context", action="store_true")
    p_run.add_argument("--backend", choices=["ollama", "strata"], default=None)

    p_sched = sub.add_parser("scheduler", help="Run scheduler (dry-run by default; --autonomous runs cycle)")
    p_sched.add_argument("--apply", action="store_true")
    p_sched.add_argument("--autonomous", action="store_true")
    p_sched.add_argument("--ignore-idle", action="store_true")

    p_rev = sub.add_parser("review", help="Supervisor review of a Needs Review task")
    p_rev.add_argument("--task-id", required=True)
    p_rev.add_argument("--verdict", required=True, choices=["true_positive", "false_positive", "duplicate", "valid_no_findings"])
    p_rev.add_argument("--note", default="")

    sub.add_parser("rollback", help="Rollback last V4 skill/profile git commit")

    p_sup = sub.add_parser("supervisor", help="View or switch active Supervisor (Strict Codex Quota Preservation)")
    p_sup.add_argument("--set", dest="set_sup", help="Set active supervisor (e.g. gemini-4-hydrogen, codex)")
    p_sup.add_argument("--explicit-codex", action="store_true", help="Explicit user permission to re-enable Codex")

    p_gs = sub.add_parser("goal-status", help="List goals or inspect a Goal Contract state")
    p_gs.add_argument("--id", dest="goal_id", default=None)

    p_gstop = sub.add_parser("goal-stop", help="Stop an active Goal loop and unload VRAM")
    p_gstop.add_argument("--id", dest="goal_id", required=True)
    p_gstop.add_argument("--reason", default="user_requested_stop")

    p_gres = sub.add_parser("goal-resume", help="Inspect checkpoint and readiness to resume a Goal")
    p_gres.add_argument("--id", dest="goal_id", required=True)

    p_gl = sub.add_parser("sec-gitleaks", help="On-demand redacted secret scan (dir or git)")
    p_gl.add_argument("--path", required=True)
    p_gl.add_argument("--mode", choices=["dir", "git"], default="dir")

    p_osv = sub.add_parser("sec-osv", help="On-demand dependency CVE scan (offline-first)")
    p_osv.add_argument("--path", required=True)
    p_osv.add_argument("--lockfile", default=None)
    p_osv.add_argument("--update-db", action="store_true")

    p_route = sub.add_parser("route", help="Adaptive per-step routing recommendation (V4.5)")
    p_route.add_argument("--category", default="coding")
    p_route.add_argument("--complexity", choices=["trivial", "low", "medium", "high", "critical"], default="medium")
    p_route.add_argument("--risk", choices=["low", "medium", "high", "critical"], default="medium")
    p_route.add_argument("--deterministic", action="store_true")
    p_route.add_argument("--requires-write", action="store_true")
    p_route.add_argument("--vision", action="store_true")
    p_route.add_argument("--explicit-model", default=None)
    p_route.add_argument("--justified-budget", action="store_true")

    sub.add_parser("obs-status", help="Show 7-day observation window status")
    sub.add_parser("weekly-report", help="Generate weekly learning and routing report from local telemetry")
    sub.add_parser("eval-routing", help="Offline comparison of routing strategies on observed telemetry")

    p_ms = sub.add_parser("mem-search", help="On-demand SQLite FTS5 Markdown passage search (fail-closed privacy)")
    p_ms.add_argument("--root", default=str(Path.home() / ".agents" / "memory"))
    p_ms.add_argument("--query", required=True)
    p_ms.add_argument("--limit", type=int, default=5)

    p_ma = sub.add_parser("mem-audit", help="Deterministic Markdown link, date, and immutable policy pre-check")
    p_ma.add_argument("--root", default=str(Path.home() / ".agents" / "memory"))

    args = parser.parse_args()
    cfg = _load_json(CFG_PATH)
    kanban = KanbanStore(V4_ROOT / "state" / "kanban.json")
    reviewer = SupervisorReviewer(V4_ROOT / "state" / "metrics.json", kanban)
    router = SupervisorRouter(V4_ROOT / "state" / "supervisor_state.json", cfg, kanban=kanban)

    if args.cmd == "status":
        gr = GoalRunner(V4_ROOT, cfg)
        print(json.dumps({
            "supervisor": router.get_state(),
            "autonomous_enabled": cfg.get("scheduler", {}).get("autonomous_enabled", False),
            "resources": check_resources(cfg, autonomous=False),
            "kanban": kanban.dashboard_summary(),
            "needs_review_count": len(kanban.list_tasks(state="Needs Review")),
            "goals_count": len(gr.list_goals()),
        }, indent=2, ensure_ascii=False))
        return 0

    if args.cmd in {"auto-on", "auto-off"}:
        cfg.setdefault("scheduler", {})["autonomous_enabled"] = args.cmd == "auto-on"
        _save_json(CFG_PATH, cfg)
        print(json.dumps({"autonomous_enabled": cfg["scheduler"]["autonomous_enabled"]}))
        return 0

    if args.cmd in {"stop", "unload"}:
        ok = unload_ollama_model(cfg["provider"]["endpoint"], cfg["provider"]["model"])
        print(json.dumps({"vram_unloaded": ok}))
        return 0 if ok else 1

    if args.cmd == "pending":
        print(json.dumps(kanban.list_tasks(state="Needs Review"), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "last-run":
        p = V4_ROOT / "state" / "last_autonomous_run.json"
        print(p.read_text(encoding="utf-8") if p.exists() else json.dumps({"status": "NO_RUN_YET"}))
        return 0

    if args.cmd == "metrics":
        print(json.dumps({"resources": check_resources(cfg), "metrics": reviewer.summary()}, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "project-list":
        print(PROJ_PATH.read_text(encoding="utf-8"))
        return 0

    if args.cmd == "project-add":
        root = Path(args.path).resolve()
        if not root.exists():
            print(json.dumps({"ok": False, "error": f"Path not found: {root}"}))
            return 1
        pdata = _load_json(PROJ_PATH)
        pdata["projects"] = [p for p in pdata.get("projects", []) if p["id"] != args.id]
        pdata["projects"].append({"id": args.id, "root_path": str(root), "enabled": True, "priority": args.priority})
        _save_json(PROJ_PATH, pdata)
        print(json.dumps({"ok": True, "added": args.id, "root_path": str(root)}))
        return 0

    if args.cmd == "project-remove":
        pdata = _load_json(PROJ_PATH)
        pdata["projects"] = [p for p in pdata.get("projects", []) if p["id"] != args.id]
        _save_json(PROJ_PATH, pdata)
        print(json.dumps({"ok": True, "removed": args.id}))
        return 0

    if args.cmd == "run":
        prof = _load_json(V4_ROOT / "profiles" / f"{args.profile}.json")
        from core.worker import resolve_provider_cfg
        sel_pcfg = resolve_provider_cfg(cfg, backend=args.backend)
        res = run_worker_task(
            cfg=cfg,
            profile=prof,
            project_root=Path(args.project_root),
            reports_dir=V4_ROOT / "reports",
            task_prompt=args.prompt,
            large_context=args.large_context,
            autonomous=False,
            backend=args.backend,
        )
        reviewer.record_execution(res)
        met = res.get("metrics", {})
        TelemetryStore(V4_ROOT / "state" / "telemetry.jsonl").record({
            "task_id": f"manual-{args.profile}",
            "project_id": Path(args.project_root).name,
            "task_category": args.profile,
            "complexity": "medium",
            "risk_level": "low",
            "supervisor": router.get_state(sync=False).get("active_supervisor", "UNKNOWN"),
            "selected_worker": sel_pcfg["model"],
            "execution_pattern": "CASCADE" if res.get("escalate") else "SINGLE",
            "reasoning_effort": prof.get("thinking", False),
            "routing_reason": "manual_v4ctl_run",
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
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("status") == "COMPLETED" else 1

    if args.cmd == "scheduler":
        proj_cfg = _load_json(PROJ_PATH)
        if args.autonomous:
            out = run_autonomous_cycle(V4_ROOT, cfg, proj_cfg, ignore_idle=args.ignore_idle)
        else:
            out = run_scheduler_cycle(cfg, proj_cfg, kanban, dry_run=not args.apply, autonomous=False)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "review":
        sup_state = router.get_state()
        out = reviewer.review_task(
            args.task_id,
            args.verdict,
            args.note,
            reviewer_provider=sup_state.get("active_supervisor", ""),
            router=router,
        )
        tinfo = out.get("task", {})
        prof_name = str(tinfo.get("profile", "unknown"))
        pvers = get_profile_versions(V4_ROOT)
        kind_map = {
            "true_positive": "true_positive",
            "false_positive": "false_positive",
            "duplicate": "user_or_supervisor_correction",
            "valid_no_findings": "valid_no_findings",
        }
        QwenLearningStore(V4_ROOT / "state" / "qwen_learning.jsonl").add_example(
            kind=kind_map[args.verdict],
            task_type=prof_name,
            prior_behavior=f"profile={prof_name} task={args.task_id}",
            verified_outcome=tinfo.get("state", "Verified"),
            root_cause=args.note or args.verdict,
            correct_behavior="Verified findings only; no false positives" if args.verdict in {"false_positive", "duplicate"} else "Confirmed expected evidence-backed output",
            actionable_feedback=args.note or f"Verdict recorded: {args.verdict}",
            qwen_profile=prof_name,
            profile_version=pvers.get(prof_name, "unknown"),
            is_verified=True,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "rollback":
        pipe = SkillImprovementPipeline(V4_ROOT)
        rev = pipe.rollback_last_update(supervisor_token=pipe.get_supervisor_token())
        print(json.dumps({"reverted_to": rev}))
        return 0

    if args.cmd == "supervisor":
        if args.set_sup:
            out = router.set_supervisor(args.set_sup, explicit_user_switch=args.explicit_codex)
        else:
            out = router.get_state()
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "goal-status":
        gr = GoalRunner(V4_ROOT, cfg)
        out = gr.load_state(args.goal_id) if args.goal_id else {"goals": gr.list_goals()}
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "goal-stop":
        gr = GoalRunner(V4_ROOT, cfg)
        print(json.dumps(gr.stop_goal(args.goal_id, args.reason), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "goal-resume":
        gr = GoalRunner(V4_ROOT, cfg)
        st = gr.load_state(args.goal_id)
        print(json.dumps({
            "goal_id": args.goal_id,
            "status": st["status"],
            "best_checkpoint": st["best_checkpoint"],
            "failed_criteria": st["failed_criteria"],
            "remaining_budget": st["remaining_budget"],
            "next_action": st["next_action"],
        }, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "sec-gitleaks":
        out = run_gitleaks_scan(Path(args.path), mode=args.mode)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out.get("ok") else 1

    if args.cmd == "sec-osv":
        out = run_osv_scan(Path(args.path), lockfile=args.lockfile, offline=not args.update_db, update_db=args.update_db)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out.get("ok") else 1

    if args.cmd == "route":
        ar = AdaptiveRouter(router)
        out = ar.route_step(
            task_category=args.category,
            complexity=args.complexity,
            risk_level=args.risk,
            deterministic_capable=args.deterministic,
            requires_write=args.requires_write,
            requires_vision=args.vision,
            explicit_user_model=args.explicit_model,
            justified_budget=args.justified_budget,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out.get("ok") else 1

    if args.cmd == "obs-status":
        print(json.dumps(ObservationWindow(V4_ROOT).start_or_load(), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "weekly-report":
        print(json.dumps(generate_weekly_report(V4_ROOT), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "eval-routing":
        recs = TelemetryStore(V4_ROOT / "state" / "telemetry.jsonl").load_all()
        print(json.dumps(evaluate_routing_offline(recs), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "mem-search":
        out = search_memory_passages(Path(args.root), args.query, cache_dir=V4_ROOT / "state", limit=args.limit)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "mem-audit":
        out = audit_memory_consistency(Path(args.root))
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Global AI Workspace V4 CLI (v4ctl)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from core.coordination import select_diff_scoped_tests
from core.goal_loop import GoalRunner
from core.kanban import KanbanStore
from core.memory_index import audit_memory_consistency, search_lessons, search_memory_passages
from core.resources import check_resources, cleanup_idle_opencode_processes, unload_ollama_model
from core.reviewer import SupervisorReviewer, compute_plan_scope_delta, evaluate_design_review_gate, is_profile_read_only, max_severity_tier
from core.routing import AdaptiveRouter, SupervisorRouter, evaluate_decision_gate
from core.scheduler import run_autonomous_cycle, run_scheduler_cycle
from core.security_scan import run_gitleaks_scan, run_osv_scan
from core.skills_loop import SkillImprovementPipeline
from core.telemetry import (
    ObservationWindow,
    QwenLearningStore,
    TelemetryStore,
    task_efficiency,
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
    p_run.add_argument("--complexity", choices=["trivial", "low", "medium", "high", "critical"], default="medium")
    p_run.add_argument("--risk", choices=["low", "medium", "high", "critical"], default="low")
    p_run.add_argument("--architectural-change", action="store_true")
    p_run.add_argument("--design-review-file", default=None)
    p_run.add_argument("--context-files", default=None, help="Comma-separated relative paths for targeted context pack")
    p_run.add_argument("--memory-query", default=None, help="FTS5 Markdown memory query to inject into context pack")
    p_run.add_argument("--lesson-query", default=None, help="Verified lesson query to inject into context pack")
    p_run.add_argument("--repo-map", action="store_true", help="Include bounded Python AST repo map in context pack")

    p_sched = sub.add_parser("scheduler", help="Run scheduler (dry-run by default; --autonomous runs cycle)")
    p_sched.add_argument("--apply", action="store_true")
    p_sched.add_argument("--autonomous", action="store_true")
    p_sched.add_argument("--ignore-idle", action="store_true")

    p_rev = sub.add_parser("review", help="Supervisor review of a Needs Review task")
    p_rev.add_argument("--task-id", required=True)
    p_rev.add_argument("--verdict", required=True, choices=["true_positive", "false_positive", "duplicate", "valid_no_findings"])
    p_rev.add_argument("--note", default="")

    p_rb = sub.add_parser("rollback", help="Rollback last V4 skill/profile git commit")
    p_rb.add_argument("--approved-by", default=None)
    p_rb.add_argument("--approval-source", default=None)
    p_rb.add_argument("--grant-json", default=None)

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
    p_route.add_argument("--architectural-change", action="store_true")
    p_route.add_argument("--deepseek-unavailable", action="store_true")

    sub.add_parser("obs-status", help="Show 7-day observation window status")
    sub.add_parser("efficiency", help="Measured local worker costs across all recorded tasks")
    sub.add_parser("weekly-report", help="Generate weekly learning and routing report from local telemetry")
    sub.add_parser("eval-routing", help="Offline comparison of routing strategies on observed telemetry")

    p_ms = sub.add_parser("mem-search", help="On-demand SQLite FTS5 Markdown passage search (fail-closed privacy)")
    p_ms.add_argument("--root", default=str(Path.home() / ".agents" / "memory"))
    p_ms.add_argument("--query", required=True)
    p_ms.add_argument("--limit", type=int, default=5)

    p_ls = sub.add_parser("lesson-search", help="Bounded canonical FTS5 lesson retrieval (verified + active + scope-isolated)")
    p_ls.add_argument("--root", default=str(Path.home() / ".agents" / "memory"))
    p_ls.add_argument("--query", required=True)
    p_ls.add_argument("--project", default=None)
    p_ls.add_argument("--type", dest="lesson_type", choices=["lesson", "visual_lesson"], default=None)
    p_ls.add_argument("--category", default=None)
    p_ls.add_argument("--limit", type=int, default=3)
    p_ls.add_argument("--max-chars", type=int, default=2200)

    p_ma = sub.add_parser("mem-audit", help="Deterministic Markdown link, date, and immutable policy pre-check")
    p_ma.add_argument("--root", default=str(Path.home() / ".agents" / "memory"))

    p_oc = sub.add_parser("cleanup-opencode", help="Safely terminate idle T3-managed OpenCode server processes")
    p_oc.add_argument("--dry-run", action="store_true")

    p_rc = sub.add_parser("review-cache", help="Check or record deterministic DeepSeek/expert review cache")
    p_rc.add_argument("--base-rev", required=True)
    p_rc.add_argument("--diff-hash", required=True)
    p_rc.add_argument("--scope", nargs="+", required=True)
    p_rc.add_argument("--policy-version", default=None)
    p_rc.add_argument("--model", default="opencode/deepseek-v4.1-flash-free")
    p_rc.add_argument("--artifact-kind", choices=["code", "design_plan"], default="code")
    p_rc.add_argument("--force", action="store_true")
    p_rc.add_argument("--record-verdict", default=None)
    p_rc.add_argument("--findings-count", type=int, default=0)
    p_rc.add_argument("--unverified", action="store_true")
    p_rc.add_argument("--provider", default="")
    p_rc.add_argument("--variant", default="")
    p_rc.add_argument("--session-id", default="")
    p_rc.add_argument("--findings-file", default=None)
    p_rc.add_argument("--expert-model", default="")
    p_rc.add_argument("--expert-session-id", default="")
    p_rc.add_argument("--expert-verified", action="store_true")
    p_rc.add_argument("--project-id", default="")

    p_dr = sub.add_parser("design-review", help="Pre-code independent design review gate and scope delta")
    p_dr.add_argument("--action", choices=["gate", "delta"], required=True)
    p_dr.add_argument("--findings-json", default=None)
    p_dr.add_argument("--findings-file", default=None)
    p_dr.add_argument("--deepseek-unavailable", action="store_true")
    p_dr.add_argument("--expert-required", action="store_true")
    p_dr.add_argument("--expert-done", action="store_true")
    p_dr.add_argument("--prev-scopes-json", default="{}")
    p_dr.add_argument("--prev-scopes-file", default=None)
    p_dr.add_argument("--curr-scopes-json", default="{}")
    p_dr.add_argument("--curr-scopes-file", default=None)

    p_gate = sub.add_parser("gate", help="Deterministic fail-closed decision gate check for orchestration actions")
    p_gate.add_argument("--action", required=True)
    p_gate.add_argument("--actor-role", default="worker")
    p_gate.add_argument("--read-only", action="store_true")
    p_gate.add_argument("--approved-by", default=None)
    p_gate.add_argument("--approval-source", default=None)
    p_gate.add_argument("--grant-json", default=None)
    p_gate.add_argument("--expected-scope", default=None)
    p_gate.add_argument("--require-grant", action="store_true")
    p_gate.add_argument("--ledger-path", default=None)
    p_gate.add_argument("--evidence-verified", action="store_true")
    p_gate.add_argument("--codex-permitted", action="store_true")

    p_ts = sub.add_parser("test-select", help="Select minimal diff-scoped pytest files via ripwire + AST fallback")
    p_ts.add_argument("--repo", default=str(V4_ROOT))
    p_ts.add_argument("--base", default="HEAD")
    p_ts.add_argument("--files", default=None, help="Comma-separated changed relative paths (overrides git diff)")
    p_ts.add_argument("--run", action="store_true", help="Run pytest on selected tests immediately")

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
        lp = V4_ROOT / "state" / "qwen_learning.jsonl"
        if not lp.exists():
            lp = Path.home() / ".agents" / "v4" / "state" / "qwen_learning.jsonl"
        # Finding #9: Derive write capability & floor risk from profile permissions; CLI flags can ONLY raise severity.
        profile_write_capable = not is_profile_read_only(prof)
        floor_risk = "medium" if profile_write_capable else "low"
        floor_complexity = "medium" if profile_write_capable else "low"
        if args.design_review_file:
            try:
                dr_ctx = json.loads(Path(args.design_review_file).read_text(encoding="utf-8-sig"))
                if not isinstance(dr_ctx, dict):
                    raise ValueError("design-review-file must contain a JSON object")
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                print(json.dumps({"ok": False, "status": "INVALID_DESIGN_REVIEW_CONTEXT", "error": str(exc)}, indent=2, ensure_ascii=False))
                return 2
            dr_ctx["complexity"] = max_severity_tier(max_severity_tier(floor_complexity, args.complexity), str(dr_ctx.get("complexity", "low")))
            dr_ctx["risk_level"] = max_severity_tier(max_severity_tier(floor_risk, args.risk), str(dr_ctx.get("risk_level", "low")))
            dr_ctx["requires_write"] = bool(profile_write_capable or dr_ctx.get("requires_write", False))
            dr_ctx["architectural_change"] = bool(args.architectural_change or dr_ctx.get("architectural_change", False))
        else:
            dr_ctx = {
                "task_category": str(args.profile),
                "complexity": max_severity_tier(floor_complexity, args.complexity),
                "risk_level": max_severity_tier(floor_risk, args.risk),
                "requires_write": profile_write_capable,
                "architectural_change": args.architectural_change,
            }
        ctx_files = [s.strip() for s in str(args.context_files).split(",") if s.strip()] if args.context_files else None
        res = run_worker_task(
            cfg=cfg,
            profile=prof,
            project_root=Path(args.project_root),
            reports_dir=V4_ROOT / "reports",
            task_prompt=args.prompt,
            large_context=args.large_context,
            autonomous=False,
            backend=args.backend,
            context_files=ctx_files,
            memory_query=args.memory_query,
            lesson_query=args.lesson_query,
            include_repo_map=bool(args.repo_map),
            enable_learning_hints=bool(cfg.get("worker", {}).get("enable_learning_hints", False)),
            learning_path=lp,
            design_review_context=dr_ctx,
            trusted_project_id=Path(args.project_root).name,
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
            "worker_metrics": met,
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
        grant = None
        if args.grant_json:
            try:
                grant = json.loads(args.grant_json)
            except json.JSONDecodeError as exc:
                print(json.dumps({"ok": False, "error": f"invalid_grant_json:{type(exc).__name__}"}))
                return 2
        pipe = SkillImprovementPipeline(V4_ROOT)
        try:
            rev = pipe.rollback_last_update(
                supervisor_token=pipe.get_supervisor_token(),
                approved_by=args.approved_by,
                approval_source=args.approval_source,
                approval_grant=grant,
            )
        except PermissionError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 2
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
            architectural_change=args.architectural_change,
            deepseek_available=not args.deepseek_unavailable,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out.get("ok") else 1

    if args.cmd == "obs-status":
        print(json.dumps(ObservationWindow(V4_ROOT).start_or_load(), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "efficiency":
        rows = TelemetryStore(V4_ROOT / "state" / "telemetry.jsonl").load_all()
        print(json.dumps(task_efficiency(rows), indent=2))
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

    if args.cmd == "lesson-search":
        out = search_lessons(
            Path(args.root),
            args.query,
            cache_dir=V4_ROOT / "state",
            project=args.project,
            lesson_type=args.lesson_type,
            category=args.category,
            limit=args.limit,
            max_total_chars=args.max_chars,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "mem-audit":
        out = audit_memory_consistency(Path(args.root))
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "cleanup-opencode":
        out = cleanup_idle_opencode_processes(dry_run=args.dry_run)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out.get("ok") else 1

    if args.cmd == "review-cache":
        pol_ver = args.policy_version or str(cfg.get("version") or "4.5.0")
        if args.record_verdict:
            loaded_findings = None
            if args.findings_file:
                try:
                    loaded_findings = json.loads(Path(args.findings_file).read_text(encoding="utf-8-sig"))
                except (OSError, json.JSONDecodeError) as exc:
                    print(json.dumps({"ok": False, "error": str(exc)}, indent=2, ensure_ascii=False))
                    return 2
            out = reviewer.record_review_cache(
                base_revision=args.base_rev,
                diff_hash=args.diff_hash,
                scope=args.scope,
                policy_version=pol_ver,
                verdict=args.record_verdict,
                findings_count=args.findings_count,
                reviewer_model=args.model,
                artifact_kind=args.artifact_kind,
                verified=not args.unverified,
                provider=args.provider,
                variant=args.variant,
                review_session_id=args.session_id,
                findings=loaded_findings,
                expert_review_model=args.expert_model,
                expert_review_session_id=args.expert_session_id,
                expert_review_verified=args.expert_verified,
                project_id=args.project_id,
            )
        else:
            out = reviewer.check_review_cache(
                base_revision=args.base_rev,
                diff_hash=args.diff_hash,
                scope=args.scope,
                policy_version=pol_ver,
                reviewer_model=args.model,
                artifact_kind=args.artifact_kind,
                force=args.force,
            )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "design-review":
        if args.action == "gate":
            try:
                if args.findings_file:
                    raw_findings = Path(args.findings_file).read_text(encoding="utf-8-sig")
                    findings = json.loads(raw_findings)
                elif args.findings_json is not None:
                    findings = json.loads(args.findings_json)
                else:
                    findings = None
                out = evaluate_design_review_gate(
                    findings,
                    deepseek_available=not args.deepseek_unavailable,
                    expert_review_required=args.expert_required,
                    expert_review_done=args.expert_done,
                )
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                print(json.dumps({"ok": False, "status": "INVALID_INPUT", "ready_for_implementation": False, "error": str(exc)}, indent=2, ensure_ascii=False))
                return 2
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0 if out.get("ready_for_implementation") else 2
        try:
            raw_prev = Path(args.prev_scopes_file).read_text(encoding="utf-8-sig") if args.prev_scopes_file else args.prev_scopes_json
            raw_curr = Path(args.curr_scopes_file).read_text(encoding="utf-8-sig") if args.curr_scopes_file else args.curr_scopes_json
            out = compute_plan_scope_delta(json.loads(raw_prev), json.loads(raw_curr))
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2, ensure_ascii=False))
            return 2
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "gate":
        grant = None
        if args.grant_json:
            try:
                grant = json.loads(args.grant_json)
            except json.JSONDecodeError as exc:
                print(json.dumps({"allowed": False, "decision": "deny", "reason": f"invalid_grant_json:{type(exc).__name__}"}))
                return 2
        out = evaluate_decision_gate(
            args.action,
            actor_role=args.actor_role,
            is_read_only=args.read_only,
            approved_by=args.approved_by,
            approval_source=args.approval_source,
            approval_grant=grant,
            expected_scope=args.expected_scope,
            ledger_path=Path(args.ledger_path) if args.ledger_path else (V4_ROOT / "state" / "used_grants.json"),
            require_grant=True,
            require_provenance=True,
            evidence_verified=args.evidence_verified,
            codex_permitted=args.codex_permitted,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out.get("allowed") else 2

    if args.cmd == "test-select":
        import subprocess
        import sys

        files = [s.strip() for s in str(args.files).split(",") if s.strip()] if args.files else None
        out = select_diff_scoped_tests(Path(args.repo), base_ref=args.base, changed_files=files)
        if args.run:
            targets = out["selected_tests"] if out["selected_tests"] else (["tests"] if out["fallback_full_suite"] else [])
            if targets:
                proc = subprocess.run(
                    [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", *targets, "-q"],
                    cwd=str(Path(args.repo).resolve()),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                out["pytest_exit_code"] = proc.returncode
                out["pytest_summary"] = (proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else proc.stderr.strip()[:200])
                print(json.dumps(out, indent=2, ensure_ascii=False))
                return proc.returncode
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

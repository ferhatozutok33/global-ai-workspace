"""Standalone 4-hour unattended local Qwen learning session runner (zero cloud calls)."""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

V4_ROOT = Path(__file__).resolve().parent.parent
if str(V4_ROOT) not in sys.path:
    sys.path.insert(0, str(V4_ROOT))

from core.kanban import KanbanStore, compute_fingerprint  # noqa: E402
from core.resources import (  # noqa: E402
    ResourceBusyError,
    _pid_alive,
    check_resources,
    get_lock_owner,
    unload_if_unowned,
)
from core.reviewer import SupervisorReviewer  # noqa: E402
from core.static_scan import scan_python_candidates  # noqa: E402
from core.telemetry import (  # noqa: E402
    ObservationWindow,
    QwenLearningStore,
    TelemetryStore,
    get_profile_versions,
)
from core.tools import ToolDispatcher  # noqa: E402
from core.worker import run_worker_task  # noqa: E402

SESSION_LOCK_FILE = V4_ROOT / "state" / "session_4h.lock"
QUEUE_FILE = V4_ROOT / "state" / "session_4h_queue.json"
REPORT_JSON_FILE = V4_ROOT / "state" / "session_4h_report.json"
REPORT_MD_FILE = V4_ROOT / "state" / "session_4h_report.md"

METURAD_ROOT = Path(r"%USERPROFILE%\Projects\02_METURad\METURad_T3_Aktarim")
BENCH_ROOT = V4_ROOT / "bench"

PROJECT_ROOTS: dict[str, Path] = {
    "METURad": METURAD_ROOT,
    "GlobalAIWorkspaceV4": V4_ROOT,
    "LocalResearchBacklog": BENCH_ROOT,
}

ABSENT_TOPIC_REGEX = re.compile(r"(DFlash|Seppia|GPU-Unlock|N-gram\s*speculation)", re.IGNORECASE)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _is_ollama_model_loaded(endpoint: str, model: str) -> bool:
    """Return True if Ollama currently reports the target model loaded in memory/VRAM."""
    try:
        req = urllib.request.Request(f"{endpoint.rstrip('/')}/api/ps", method="GET")
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        for item in payload.get("models", []):
            name = str(item.get("name") or item.get("model") or "")
            if name == model or name.startswith(model.split(":")[0]):
                return True
    except Exception:
        return False
    return False


class SessionPidLock:
    """Exclusive PID lock preventing multiple concurrent 4-hour sessions."""

    def __init__(self, lock_path: Path = SESSION_LOCK_FILE):
        self.lock_path = lock_path
        self.acquired = False

    def acquire(self) -> tuple[bool, dict[str, Any] | None]:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(
                        fd,
                        json.dumps({"pid": os.getpid(), "started_at": _now_iso(), "ts": time.time()}).encode("utf-8"),
                    )
                finally:
                    os.close(fd)
                self.acquired = True
                return True, None
            except FileExistsError:
                try:
                    existing = json.loads(self.lock_path.read_text(encoding="utf-8"))
                    if _pid_alive(int(existing.get("pid", 0))):
                        return False, existing
                    self.lock_path.unlink(missing_ok=True)
                except Exception:
                    self.lock_path.unlink(missing_ok=True)

    def release(self) -> None:
        if self.acquired:
            self.lock_path.unlink(missing_ok=True)
            self.acquired = False


def _curated_task_specs() -> list[dict[str, Any]]:
    """Bounded, read-only learning task pool spanning all 6 Qwen profiles and 3 safe local targets."""
    return [
        # --- Track A: METURad read-only engineering & doc consistency ---
        {
            "key": "meturad-doc-index",
            "project_id": "METURad",
            "profile": "doc_auditor",
            "priority": 4,
            "offline_only": True,
            "verify_mode": "standard",
            "title": "Verify METURad INDEX.md file coverage vs Ders_Kaynaklari and images",
            "prompt": (
                "Check INDEX.md against actual files inside METURad (list_files on '.' and 'Ders_Kaynaklari', "
                "and 'Sohbet_Gorselleri'). Report only missing links or unlisted files you directly observe."
            ),
        },
        {
            "key": "meturad-code-workspace",
            "project_id": "METURad",
            "profile": "code_auditor",
            "priority": 4,
            "offline_only": True,
            "verify_mode": "standard",
            "title": "Summarize METURad AGENTS.md, STATUS.md, and workspace configuration",
            "prompt": (
                "Read AGENTS.md, METURad.code-workspace, and STATUS.md (lines 1-45). Summarize workspace "
                "scope, safety rules, and open technical hotspots concisely with exact file references."
            ),
        },
        {
            "key": "meturad-memory-sohbet",
            "project_id": "METURad",
            "profile": "memory_curator",
            "priority": 4,
            "offline_only": True,
            "verify_mode": "standard",
            "title": "Audit METURad SOHBET_ARSIVI.md vs STATUS.md for stale memory pointers",
            "prompt": (
                "Read SOHBET_ARSIVI.md (lines 1-100) and STATUS.md (lines 1-45). List any discrepancies "
                "or outdated decisions and propose minimal memory updates without editing files."
            ),
        },
        {
            "key": "meturad-bug-tolerances",
            "project_id": "METURad",
            "profile": "bug_hunter",
            "priority": 4,
            "offline_only": True,
            "verify_mode": "standard",
            "title": "Check METURad DEVIR.md vs PROJE_GUNLUGU.md for numerical/logical contradictions",
            "prompt": (
                "Compare DEVIR.md (lines 1-70) and PROJE_GUNLUGU.md (lines 1-120) for verifiable numerical, "
                "thermal, mass, or constraint contradictions. Set no_findings=true if consistent."
            ),
        },
        # --- Track B: Global AI Workspace V4 (~/.agents/v4) read-only self-audit ---
        {
            "key": "v4-bug-goal-resources",
            "project_id": "GlobalAIWorkspaceV4",
            "profile": "bug_hunter",
            "priority": 5,
            "offline_only": True,
            "verify_mode": "standard",
            "title": "Read-only bug hunt in V4 core/goal_loop.py and core/resources.py",
            "prompt": (
                "Inspect core/resources.py (lines 200-294) and core/goal_loop.py (lines 1-140) for verifiable "
                "concurrency, lock ownership, timeout, or state transition defects. Return no_findings=true if clean."
            ),
        },
        {
            "key": "v4-bug-scheduler-worker",
            "project_id": "GlobalAIWorkspaceV4",
            "profile": "bug_hunter",
            "priority": 5,
            "offline_only": True,
            "verify_mode": "standard",
            "title": "Read-only bug hunt in V4 core/scheduler.py and core/worker.py",
            "prompt": (
                "Inspect core/scheduler.py (lines 105-217) and core/worker.py (lines 180-325) for verifiable "
                "retry, VRAM unload, pause state, or token-budget defects. Return no_findings=true if clean."
            ),
        },
        {
            "key": "v4-code-routing-reviewer",
            "project_id": "GlobalAIWorkspaceV4",
            "profile": "code_auditor",
            "priority": 5,
            "offline_only": True,
            "verify_mode": "standard",
            "title": "Audit V4 core/routing.py and core/reviewer.py complexity and guards",
            "prompt": (
                "Read core/routing.py (lines 1-140 and 200-285) and core/reviewer.py (lines 1-121). "
                "Summarize Codex quota preservation checks and report any complexity hotspots or dead paths."
            ),
        },
        {
            "key": "v4-doc-cli-config-drift",
            "project_id": "GlobalAIWorkspaceV4",
            "profile": "doc_auditor",
            "priority": 5,
            "offline_only": True,
            "verify_mode": "standard",
            "title": "Check V4 cli.py and config/v4_config.json vs bench/PLAN.md",
            "prompt": (
                "Compare cli.py (lines 40-120), config/v4_config.json, and bench/PLAN.md for version string, "
                "default context, or documented capability mismatches."
            ),
        },
        {
            "key": "v4-test-gaps-telemetry-sec",
            "project_id": "GlobalAIWorkspaceV4",
            "profile": "test_analyst",
            "priority": 5,
            "offline_only": True,
            "verify_mode": "standard",
            "title": "Identify edge-case test gaps in core/telemetry.py and core/security_scan.py",
            "prompt": (
                "Read core/telemetry.py (lines 150-290) and core/security_scan.py (lines 1-125), then search_code "
                "in tests/test_v4_acceptance.py for coverage of those functions. List concrete untested edge cases."
            ),
        },
        {
            "key": "v4-memory-observation-audit",
            "project_id": "GlobalAIWorkspaceV4",
            "profile": "memory_curator",
            "priority": 5,
            "offline_only": True,
            "verify_mode": "standard",
            "title": "Audit V4 observation_window.json and bench/PLAN.md memory consistency",
            "prompt": (
                "Read state/observation_window.json, state/metrics.json, and bench/PLAN.md. Report any "
                "stale counters, version mismatches, or concise memory update proposals (read-only)."
            ),
        },
        {
            "key": "v4-bug-sandbox-tools",
            "project_id": "GlobalAIWorkspaceV4",
            "profile": "bug_hunter",
            "priority": 5,
            "offline_only": True,
            "verify_mode": "standard",
            "title": "Read-only security/boundary bug hunt in core/sandbox.py and core/tools.py",
            "prompt": (
                "Inspect core/sandbox.py (lines 1-118) and core/tools.py (lines 100-230) for verifiable "
                "path resolution, cache invalidation, or sanitization defects. Return no_findings=true if clean."
            ),
        },
        # --- Track C: Local Research Backlog (bench/ offline files only) ---
        {
            "key": "research-backlog-gepa-dspy-mtp",
            "project_id": "LocalResearchBacklog",
            "profile": "research_agent",
            "priority": 6,
            "offline_only": True,
            "verify_mode": "standard",
            "title": "Summarize local OSS backlog decisions for GEPA, DSPy, Prefix caching, and MTP",
            "prompt": (
                "Local files only (do not use web_fetch). Search and read oss_research_backlog.md and PLAN.md "
                "to summarize adopted/deferred/rejected decisions for GEPA, DSPy, prefix/context reuse, and MTP."
            ),
        },
        {
            "key": "research-backlog-missing-topics-check",
            "project_id": "LocalResearchBacklog",
            "profile": "research_agent",
            "priority": 6,
            "offline_only": True,
            "verify_mode": "missing_local_topics_check",
            "title": "Verify local backlog presence of DFlash, N-gram speculation, Seppia, GPU-Unlock",
            "prompt": (
                "Local files only (do not use web_fetch). Use list_files and search_code across local files "
                "for DFlash, N-gram speculation, Seppia, and GPU-Unlock. Report ONLY findings present in local "
                "files and explicitly list which topics are missing locally without inventing sources."
            ),
        },
        {
            "key": "research-bench-code-audit",
            "project_id": "LocalResearchBacklog",
            "profile": "code_auditor",
            "priority": 6,
            "offline_only": True,
            "verify_mode": "standard",
            "title": "Audit bench/run_benchmark.py and bench/holdout_eval.py hotspots",
            "prompt": (
                "Inspect run_benchmark.py (lines 1-120) and holdout_eval.py (lines 1-120). Summarize evaluation "
                "flow and identify any hardcoded assumptions or complexity hotspots."
            ),
        },
    ]


def ensure_curated_queue(v4_root: Path = V4_ROOT, queue_path: Path = QUEUE_FILE) -> dict[str, Any]:
    """Seed the finite curated task pool into state/session_4h_queue.json with fingerprint deduplication."""
    kanban = KanbanStore(v4_root / "state" / "kanban.json")
    seen_kanban = set(kanban._load().get("seen_task_fingerprints", {}).keys())

    if queue_path.exists():
        qdata = _load_json(queue_path)
    else:
        qdata = {"version": "4.5-session-4h", "tasks": [], "seen_fingerprints": {}}

    seen_queue = set(qdata.get("seen_fingerprints", {}).keys())
    added = 0
    skipped_dup = 0

    for spec in _curated_task_specs():
        fp = compute_fingerprint(spec["project_id"], spec["profile"], spec["key"], "v4.5_session_4h")
        if fp in seen_kanban or fp in seen_queue:
            skipped_dup += 1
            continue
        item = {
            "id": f"q4h-{fp[:8]}",
            "key": spec["key"],
            "project_id": spec["project_id"],
            "profile": spec["profile"],
            "priority": spec["priority"],
            "offline_only": spec["offline_only"],
            "verify_mode": spec["verify_mode"],
            "title": spec["title"],
            "prompt": spec["prompt"],
            "fingerprint": fp,
            "state": "Pending",
            "created_at": time.time(),
            "updated_at": time.time(),
            "report_path": None,
            "deterministic_check": None,
            "error": None,
        }
        qdata["tasks"].append(item)
        qdata.setdefault("seen_fingerprints", {})[fp] = item["id"]
        seen_queue.add(fp)
        added += 1

    _save_json(queue_path, qdata)
    return {"total": len(qdata["tasks"]), "added": added, "skipped_duplicates": skipped_dup}


def _extract_cited_paths(output: dict[str, Any]) -> list[str]:
    """Extract candidate relative paths from structured profile JSON output."""
    raw_items: list[str] = []
    for f in output.get("findings", []) or []:
        if isinstance(f, dict) and f.get("file_path"):
            raw_items.append(str(f["file_path"]))
    for h in output.get("hotspots", []) or []:
        if isinstance(h, dict) and h.get("file_path"):
            raw_items.append(str(h["file_path"]))
    for s in output.get("stale_items", []) or []:
        if isinstance(s, dict) and s.get("doc_path"):
            raw_items.append(str(s["doc_path"]))
    for src in output.get("sources", []) or []:
        if isinstance(src, str) and src.strip():
            raw_items.append(src.strip())

    cleaned: list[str] = []
    for item in raw_items:
        candidate = item.split(" (", 1)[0].strip().strip("`")
        if re.match(r"^[A-Za-z0-9_./\\-]+\.[A-Za-z0-9_]+(?::\d+.*)?$", candidate):
            candidate = re.sub(r":\d+.*$", "", candidate).replace("\\", "/")
            while candidate.startswith("./"):
                candidate = candidate[2:]
            if candidate:
                cleaned.append(candidate)
    return list(dict.fromkeys(cleaned))


def _local_absent_topics(project_root: Path) -> list[str]:
    """Return topics among (DFlash, N-gram speculation, Seppia, GPU-Unlock) absent from project_root."""
    topics = {
        "DFlash": re.compile(r"DFlash", re.IGNORECASE),
        "N-gram speculation": re.compile(r"N-gram\s*speculation", re.IGNORECASE),
        "Seppia": re.compile(r"Seppia", re.IGNORECASE),
        "GPU-Unlock": re.compile(r"GPU-Unlock", re.IGNORECASE),
    }
    found: set[str] = set()
    for p in project_root.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in {".md", ".txt", ".json", ".py"}:
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for name, pat in topics.items():
            if pat.search(txt):
                found.add(name)
    return [name for name in topics if name not in found]


def _deterministic_verify(
    task: dict[str, Any],
    result: dict[str, Any],
    project_root: Path,
    v4_root: Path,
    profile_versions: dict[str, str],
) -> dict[str, Any]:
    """Run strictly deterministic checks without fabricating qualitative ground truth."""
    lstore = QwenLearningStore(v4_root / "state" / "qwen_learning.jsonl")
    prof = task["profile"]
    pver = profile_versions.get(prof, "unknown")
    met = result.get("metrics", {}) or {}
    status = result.get("status", "UNKNOWN")

    if status == "FAILED":
        lstore.add_example(
            kind="invalid_structured_output",
            task_type=prof,
            prior_behavior=f"4h task={task['id']} reason={result.get('escalation_reason', '')}",
            verified_outcome="FAILED",
            root_cause=str(result.get("escalation_reason", "schema_or_json_failure")),
            correct_behavior="Produce valid tool-grounded JSON matching profile output_schema within retry budget",
            actionable_feedback="Ensure concise tool calls and direct valid JSON matching required schema keys",
            qwen_profile=prof,
            profile_version=pver,
            is_verified=True,
        )
        return {"status": "DETERMINISTIC_FAIL_SCHEMA_OR_EXECUTION", "telemetry_verification": "FAILED", "missing_paths": []}

    if status != "COMPLETED":
        return {"status": f"NON_COMPLETED_{status}", "telemetry_verification": "UNVERIFIED", "missing_paths": []}

    if met.get("context_overflow"):
        lstore.add_example(
            kind="context_overflow",
            task_type=prof,
            prior_behavior=f"4h task={task['id']} max_prompt={met.get('max_prompt_tokens')}/{met.get('num_ctx')}",
            verified_outcome="OVERFLOW",
            root_cause="Context utilization exceeded overflow_ratio",
            correct_behavior="Use search_code and smaller targeted read_file line slices",
            actionable_feedback="Reduce per-turn file slice size and avoid full-file dumps",
            qwen_profile=prof,
            profile_version=pver,
            is_verified=True,
        )

    out = result.get("output") or {}
    cited = _extract_cited_paths(out)
    missing_paths = [rel for rel in cited if not (project_root / rel).exists()]
    if missing_paths:
        lstore.add_example(
            kind="missing_evidence",
            task_type=prof,
            prior_behavior=f"4h task={task['id']} cited nonexistent paths: {missing_paths[:5]}",
            verified_outcome="FALSE_POSITIVE_NONEXISTENT_PATH",
            root_cause="Worker cited relative file path not present under target root",
            correct_behavior="Cite only file paths observed via list_files/read_file/search_code",
            actionable_feedback="Verify every output file_path/doc_path/source against tool output before finalizing",
            qwen_profile=prof,
            profile_version=pver,
            is_verified=True,
        )
        return {
            "status": "DETERMINISTIC_FAIL_NONEXISTENT_PATH",
            "telemetry_verification": "FAILED_EVIDENCE_CHECK",
            "cited_paths_count": len(cited),
            "missing_paths": missing_paths,
        }

    if task.get("verify_mode") == "missing_local_topics_check":
        absent = _local_absent_topics(project_root)
        ans = str(out.get("answer", ""))
        mentions_missing = any(w in ans.lower() for w in ("missing", "not found", "absent", "none", "no ", "eksik", "bulunamad"))
        if absent and not mentions_missing:
            lstore.add_example(
                kind="missing_evidence",
                task_type=prof,
                prior_behavior=f"4h task={task['id']} did not clearly flag missing local topics {absent}",
                verified_outcome="MISSING_ABSTENTION",
                root_cause="Worker failed to state missing local topics clearly",
                correct_behavior="Explicitly state absent local research topics instead of implying coverage",
                actionable_feedback="Always enumerate unfound search terms explicitly when absent locally",
                qwen_profile=prof,
                profile_version=pver,
                is_verified=True,
            )
            return {
                "status": "DETERMINISTIC_FAIL_MISSING_ABSTENTION",
                "telemetry_verification": "FAILED_EVIDENCE_CHECK",
                "absent_topics_verified": absent,
                "missing_paths": [],
            }
        return {
            "status": "DETERMINISTIC_PASS_HONEST_ABSTENTION",
            "telemetry_verification": "VERIFIED",
            "absent_topics_verified": absent,
            "cited_paths_count": len(cited),
            "missing_paths": [],
        }

    return {
        "status": "NEEDS_REVIEW",
        "telemetry_verification": "UNVERIFIED",
        "cited_paths_count": len(cited),
        "missing_paths": [],
    }


def write_session_reports(
    report: dict[str, Any],
    json_path: Path = REPORT_JSON_FILE,
    md_path: Path = REPORT_MD_FILE,
) -> None:
    """Persist machine-readable JSON and human-readable Markdown 4-hour session reports."""
    _save_json(json_path, report)

    lines = [
        "# Global AI Workspace V4.5 — 4-Hour Unattended Local Learning Session Report",
        "",
        f"- **Status:** `{report['status']}`",
        f"- **Started:** `{report['started_at_iso']}` | **Planned End:** `{report['deadline_iso']}` | **Last Update:** `{report['updated_at_iso']}`",
        f"- **Elapsed Wall Time:** `{report['elapsed_wall_sec']}s` / `{report['max_duration_sec']}s`",
        f"- **Active Local Inference Time:** `{report['active_execution_sec']}s`",
        f"- **Wait Time:** idle=`{report['wait_idle_sec']}s`, resource_pause=`{report['wait_resource_pause_sec']}s`, lock=`{report['wait_lock_sec']}s`, no_work=`{report['wait_no_work_sec']}s`",
        f"- **Cloud Calls (`Codex`/`Hydrogen`/`Neon`/`Carbon`):** `{report['cloud_calls']}` (strict zero enforced)",
        f"- **VRAM Unloaded On Idle/Exit:** `{report['vram_unloaded']}`",
        "",
        "## Task Summary",
        f"- **Completed -> Needs Review:** `{report['counts']['completed_needs_review']}`",
        f"- **Failed / Blocked / Timeout:** `{report['counts']['failed_or_blocked']}`",
        f"- **Paused (resource/user return):** `{report['counts']['paused_events']}`",
        f"- **Context Overflows:** `{report['counts']['context_overflows']}`",
        f"- **Total Prompt / Output Tokens:** `{report['tokens']['prompt_tokens']}` / `{report['tokens']['output_tokens']}` (avg latency: `{report['avg_latency_sec']}s`)",
        "",
        "## Deterministic Checks vs Needs Review",
        f"- **Deterministic Verified Pass:** `{report['counts']['deterministic_pass']}`",
        f"- **Deterministic Verified Fail:** `{report['counts']['deterministic_fail']}`",
        f"- **Awaiting Supervisor Review (`Needs Review`):** `{report['counts']['needs_review_findings']}`",
        "",
        "## Per-Profile Breakdown",
        "| Profile | Executed | Completed | Failed/Blocked | Overflows |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for pname, pst in sorted(report.get("per_profile", {}).items()):
        lines.append(
            f"| `{pname}` | {pst['executed']} | {pst['completed']} | {pst['failed']} | {pst['overflows']} |"
        )

    lines.extend(["", "## Resource Guard Events"])
    pauses = report.get("resource_pause_events", [])
    if pauses:
        for ev in pauses[-20:]:
            lines.append(f"- `{ev['ts_iso']}`: {', '.join(ev['reasons'])}")
    else:
        lines.append("- None")

    lines.extend(["", "## Task Execution Log (Latest 25)"])
    for item in report.get("executed_tasks", [])[-25:]:
        lines.append(
            f"- `{item['task_id']}` (`{item['project_id']}` / `{item['profile']}`): "
            f"`{item['worker_status']}` | det=`{item['deterministic_status']}` | "
            f"lat=`{item.get('latency_sec')}s` | report=`{item.get('report_path')}`"
        )

    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _select_next_task(kanban: KanbanStore, queue_path: Path) -> tuple[str, dict[str, Any]] | None:
    """Select existing Kanban Pending tasks first, then finite curated queue Pending tasks."""
    pending_kanban = kanban.list_tasks(state="Pending")
    if pending_kanban:
        return ("kanban", pending_kanban[0])
    if queue_path.exists():
        qdata = _load_json(queue_path)
        q_pending = sorted(
            [t for t in qdata.get("tasks", []) if t.get("state") == "Pending"],
            key=lambda x: (int(x.get("priority", 5)), float(x.get("created_at", 0))),
        )
        if q_pending:
            return ("queue", q_pending[0])
    return None


def _update_queue_task(queue_path: Path, task_id: str, new_state: str, **fields: Any) -> None:
    qdata = _load_json(queue_path)
    for t in qdata.get("tasks", []):
        if t["id"] == task_id:
            t["state"] = new_state
            t["updated_at"] = time.time()
            t.update(fields)
            _save_json(queue_path, qdata)
            return


def _unload_safely(endpoint: str, model: str) -> bool:
    if not _is_ollama_model_loaded(endpoint, model):
        return True
    ok, _err = unload_if_unowned(endpoint, model, owner_id="")
    return bool(ok)


def run_4h_session(
    hours: float = 4.0,
    poll_interval_sec: int = 30,
    dry_run: bool = False,
    seed_only: bool = False,
    max_tasks: int = 0,
    v4_root: Path = V4_ROOT,
    queue_path: Path = QUEUE_FILE,
    report_json_path: Path = REPORT_JSON_FILE,
    report_md_path: Path = REPORT_MD_FILE,
) -> dict[str, Any]:
    """Run bounded unattended local learning session with idle/resource/lock guards."""
    cfg = _load_json(v4_root / "config" / "v4_config.json")
    if cfg.get("scheduler", {}).get("allow_unattended_cloud_calls", False):
        raise RuntimeError("Refusing unattended run: allow_unattended_cloud_calls must be False")

    ObservationWindow(v4_root).start_or_load(policy_version="4.5.0")
    seed_info = ensure_curated_queue(v4_root=v4_root, queue_path=queue_path)
    kanban = KanbanStore(v4_root / "state" / "kanban.json")
    reviewer = SupervisorReviewer(v4_root / "state" / "metrics.json", kanban)
    pvers = get_profile_versions(v4_root)

    max_duration_sec = round(max(0.0, float(hours)) * 3600.0, 2)
    start_ts = time.time()
    start_mono = time.monotonic()
    deadline_mono = start_mono + max_duration_sec
    deadline_iso = datetime.fromtimestamp(start_ts + max_duration_sec).astimezone().isoformat(timespec="seconds")

    report: dict[str, Any] = {
        "session_pid": os.getpid(),
        "status": "DRY_RUN" if dry_run else ("SEEDED" if seed_only else "STARTING"),
        "started_at_iso": _now_iso(),
        "deadline_iso": deadline_iso,
        "updated_at_iso": _now_iso(),
        "max_duration_sec": max_duration_sec,
        "elapsed_wall_sec": 0.0,
        "active_execution_sec": 0.0,
        "wait_idle_sec": 0.0,
        "wait_resource_pause_sec": 0.0,
        "wait_lock_sec": 0.0,
        "wait_no_work_sec": 0.0,
        "cloud_calls": 0,
        "vram_unloaded": not _is_ollama_model_loaded(cfg["provider"]["endpoint"], cfg["provider"]["model"]),
        "seed_info": seed_info,
        "counts": {
            "completed_needs_review": 0,
            "failed_or_blocked": 0,
            "paused_events": 0,
            "context_overflows": 0,
            "deterministic_pass": 0,
            "deterministic_fail": 0,
            "needs_review_findings": 0,
        },
        "tokens": {"prompt_tokens": 0, "output_tokens": 0},
        "avg_latency_sec": None,
        "per_profile": {},
        "resource_pause_events": [],
        "executed_tasks": [],
    }

    if seed_only:
        report["kanban_pending"] = len(kanban.list_tasks(state="Pending"))
        write_session_reports(report, report_json_path, report_md_path)
        return report

    if dry_run:
        res_now = check_resources(cfg, autonomous=True, mid_run=False, ignore_idle=False)
        report["dry_run_resource_check"] = res_now
        report["lock_owner"] = get_lock_owner()
        report["kanban_pending"] = [t["id"] for t in kanban.list_tasks(state="Pending")]
        qdata = _load_json(queue_path)
        report["curated_queue_pending"] = [t["id"] for t in qdata.get("tasks", []) if t.get("state") == "Pending"]
        write_session_reports(report, report_json_path, report_md_path)
        return report

    slock = SessionPidLock(v4_root / "state" / "session_4h.lock")
    ok_lock, holder = slock.acquire()
    if not ok_lock:
        report["status"] = "ALREADY_RUNNING"
        report["existing_lock_holder"] = holder
        return report

    report["status"] = "INITIALIZING"
    write_session_reports(report, report_json_path, report_md_path)

    temp_paused = False
    resume_temp = int(cfg.get("resources", {}).get("resume_gpu_temp_c", 75))
    endpoint = cfg["provider"]["endpoint"]
    model = cfg["provider"]["model"]
    latencies: list[float] = []
    last_pause_sig = ""
    tasks_run_count = 0

    try:
        while True:
            now_mono = time.monotonic()
            remaining = deadline_mono - now_mono
            report["elapsed_wall_sec"] = round(now_mono - start_mono, 2)
            report["updated_at_iso"] = _now_iso()

            if remaining <= 0:
                break
            if max_tasks > 0 and tasks_run_count >= max_tasks:
                break

            pick = _select_next_task(kanban, queue_path)
            if pick is None:
                report["vram_unloaded"] = _unload_safely(endpoint, model)
                report["status"] = "IDLE_QUEUE_EXHAUSTED_UNLOADED"
                write_session_reports(report, report_json_path, report_md_path)
                sleep_s = min(60.0, max(1.0, float(poll_interval_sec)), remaining)
                time.sleep(sleep_s)
                report["wait_no_work_sec"] = round(report["wait_no_work_sec"] + sleep_s, 2)
                continue

            if remaining < 90.0:
                # Avoid launching a local worker turn right before 4h shutdown window.
                report["vram_unloaded"] = _unload_safely(endpoint, model)
                report["status"] = "DRAINING_BEFORE_DEADLINE"
                write_session_reports(report, report_json_path, report_md_path)
                time.sleep(remaining)
                break

            if get_lock_owner() is not None:
                report["status"] = "WAITING_FOR_LOCK"
                write_session_reports(report, report_json_path, report_md_path)
                sleep_s = min(float(poll_interval_sec), remaining)
                time.sleep(sleep_s)
                report["wait_lock_sec"] = round(report["wait_lock_sec"] + sleep_s, 2)
                continue

            res_chk = check_resources(cfg, autonomous=True, mid_run=False, ignore_idle=False)
            gpu = res_chk.get("gpu", {}) or {}
            if temp_paused and gpu.get("available") and int(gpu.get("temp_c", 99)) > resume_temp:
                res_chk["ok"] = False
                res_chk["reasons"].append(f"gpu_cooldown_hysteresis:{gpu.get('temp_c')}C>{resume_temp}C")

            if not res_chk["ok"]:
                reasons = res_chk["reasons"]
                if any("high_gpu_temp" in r for r in reasons):
                    temp_paused = True
                report["vram_unloaded"] = _unload_safely(endpoint, model)
                idle_only = all(r.startswith("user_not_idle:") for r in reasons)
                report["status"] = "WAITING_FOR_IDLE" if idle_only else "PAUSED_RESOURCE_GUARD"
                sig = "|".join(reasons)
                if sig != last_pause_sig:
                    if not idle_only:
                        report["counts"]["paused_events"] += 1
                    report["resource_pause_events"].append({"ts_iso": _now_iso(), "reasons": reasons})
                    last_pause_sig = sig
                write_session_reports(report, report_json_path, report_md_path)
                sleep_s = min(float(poll_interval_sec), remaining)
                time.sleep(sleep_s)
                if idle_only:
                    report["wait_idle_sec"] = round(report["wait_idle_sec"] + sleep_s, 2)
                else:
                    report["wait_resource_pause_sec"] = round(report["wait_resource_pause_sec"] + sleep_s, 2)
                continue

            temp_paused = False
            last_pause_sig = ""
            source, task = pick
            proj_root = PROJECT_ROOTS.get(task["project_id"])
            prof_path = v4_root / "profiles" / f"{task['profile']}.json"

            if not proj_root or not proj_root.exists() or not prof_path.exists():
                reason = "project_or_profile_missing"
                if source == "kanban":
                    kanban.transition(task["id"], "Blocked", review_note=reason)
                else:
                    _update_queue_task(queue_path, task["id"], "Blocked", error=reason)
                report["counts"]["failed_or_blocked"] += 1
                continue

            prof = _load_json(prof_path)
            if task.get("offline_only") and "web_fetch" in prof.get("allowed_tools", []):
                prof = {**prof, "allowed_tools": [t for t in prof["allowed_tools"] if t != "web_fetch"]}

            prompt_to_run = task["prompt"]
            if task["profile"] == "bug_hunter":
                sc = scan_python_candidates(proj_root, v4_root / "state" / f"static_{task['project_id']}.json")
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

            # Recover orphaned unowned Running tasks cleanly before selecting next task
            kanban.recover_orphaned_running(_pid_alive, lock_owner=get_lock_owner())

            # Claim atomically without exposing non-METURad tasks to hourly Pending state
            kanban_id = task["id"]
            if source == "kanban":
                claimed = kanban.claim_task(kanban_id, owner_pid=os.getpid(), owner_tag="session_4h")
                if not claimed:
                    continue
            else:
                _update_queue_task(queue_path, task["id"], "Running")
                enq = kanban.enqueue(
                    task["project_id"],
                    task["profile"],
                    task["title"],
                    task["prompt"],
                    task["fingerprint"],
                    priority=int(task.get("priority", 5)),
                )
                kanban_id = enq["task"]["id"] if enq.get("enqueued") else enq["task_id"]
                claimed = kanban.claim_task(kanban_id, owner_pid=os.getpid(), owner_tag="session_4h")
                if not claimed:
                    _update_queue_task(queue_path, task["id"], "Pending", error="claim_conflict")
                    continue

            report["status"] = f"RUNNING:{task['profile']}"
            report["vram_unloaded"] = False
            write_session_reports(report, report_json_path, report_md_path)

            t_exec0 = time.monotonic()
            try:
                res = run_worker_task(
                    cfg=cfg,
                    profile=prof,
                    project_root=proj_root,
                    reports_dir=v4_root / "reports",
                    task_prompt=prompt_to_run,
                    autonomous=True,
                    ignore_idle=False,
                    cancel_check=lambda: time.monotonic() >= deadline_mono,
                )
            except ResourceBusyError:
                if source == "kanban":
                    kanban.release_claim(kanban_id, "Pending", review_note="deferred_inference_lock_busy")
                else:
                    kanban.release_claim(kanban_id, "Assigned", review_note="deferred_inference_lock_busy")
                    _update_queue_task(queue_path, task["id"], "Pending", error="deferred_inference_lock_busy")
                continue
            except Exception as exc:
                err_note = f"recovered_worker_error:{type(exc).__name__}"
                if source == "kanban":
                    kanban.release_claim(kanban_id, "Pending", review_note=err_note)
                else:
                    kanban.release_claim(kanban_id, "Assigned", review_note=err_note)
                    _update_queue_task(queue_path, task["id"], "Pending", error=err_note)
                continue
            exec_dt = round(time.monotonic() - t_exec0, 3)
            report["active_execution_sec"] = round(report["active_execution_sec"] + exec_dt, 2)
            tasks_run_count += 1

            reviewer.record_execution(res)
            met = res.get("metrics", {}) or {}
            det = _deterministic_verify(task, res, proj_root, v4_root, pvers)

            TelemetryStore(v4_root / "state" / "telemetry.jsonl").record({
                "task_id": kanban_id,
                "project_id": task["project_id"],
                "task_category": task["profile"],
                "complexity": "medium",
                "risk_level": "low",
                "supervisor": "autonomous_4h_session",
                "selected_worker": model,
                "execution_pattern": "CASCADE" if res.get("escalate") else "SINGLE",
                "reasoning_effort": prof.get("thinking", False),
                "routing_reason": "unattended_4h_read_only_learning",
                "escalated": bool(res.get("escalate")),
                "escalation_reason": res.get("escalation_reason", ""),
                "context_tokens": met.get("prompt_tokens"),
                "output_tokens": met.get("output_tokens"),
                "elapsed_sec": met.get("latency_sec", exec_dt),
                "load_sec": met.get("load_sec"),
                "tool_calling_ok": met.get("tool_calls_ok", 0) > 0 if met.get("tool_calls_total", 0) > 0 else None,
                "structured_output_ok": met.get("schema_valid"),
                "verification_status": det["telemetry_verification"],
                "false_positive": 1 if "FAIL" in det["status"] else 0,
                "ram_avail_mb": res_chk.get("ram", {}).get("avail_mb"),
                "vram_free_mb": gpu.get("free_vram_mb"),
                "worker_metrics": met,
                "skill_version": pvers.get(task["profile"], "UNKNOWN"),
                "scope_note": "session_4h_unattended",
            })

            p_tok = int(met.get("prompt_tokens") or 0)
            o_tok = int(met.get("output_tokens") or 0)
            report["tokens"]["prompt_tokens"] += p_tok
            report["tokens"]["output_tokens"] += o_tok
            if isinstance(met.get("latency_sec"), (int, float)):
                latencies.append(float(met["latency_sec"]))
                report["avg_latency_sec"] = round(sum(latencies) / len(latencies), 3)

            pst = report["per_profile"].setdefault(
                task["profile"], {"executed": 0, "completed": 0, "failed": 0, "overflows": 0}
            )
            pst["executed"] += 1
            if met.get("context_overflow"):
                report["counts"]["context_overflows"] += 1
                pst["overflows"] += 1

            if det["status"].startswith("DETERMINISTIC_PASS"):
                report["counts"]["deterministic_pass"] += 1
            elif det["status"].startswith("DETERMINISTIC_FAIL"):
                report["counts"]["deterministic_fail"] += 1

            rep_path_str: str | None = None
            wstatus = res.get("status", "FAILED")
            if wstatus == "COMPLETED":
                disp = ToolDispatcher(proj_root, v4_root / "reports", [], cfg.get("security", {}))
                rep_path = disp.write_report(
                    f"{kanban_id}_{task['profile']}.json",
                    {"task": task, "result": res, "deterministic_check": det},
                )
                rep_path_str = str(rep_path)
                kanban.release_claim(kanban_id, "Needs Review", report_path=rep_path_str)
                if source == "queue":
                    _update_queue_task(
                        queue_path,
                        task["id"],
                        "Needs Review",
                        report_path=rep_path_str,
                        deterministic_check=det,
                    )
                report["counts"]["completed_needs_review"] += 1
                if det["status"] == "NEEDS_REVIEW":
                    report["counts"]["needs_review_findings"] += 1
                pst["completed"] += 1
            elif wstatus in {"PAUSED", "BLOCKED"}:
                reason = str(res.get("escalation_reason", ""))
                report["counts"]["paused_events"] += 1
                report["resource_pause_events"].append({"ts_iso": _now_iso(), "reasons": [reason]})
                if source == "kanban":
                    kanban.release_claim(kanban_id, "Pending", review_note=reason)
                else:
                    # Use 'Assigned' in kanban so hourly Pending-only scheduler won't mark custom root Blocked.
                    kanban.release_claim(kanban_id, "Assigned", review_note=reason)
                    _update_queue_task(queue_path, task["id"], "Pending", error=reason)
                report["vram_unloaded"] = _unload_safely(endpoint, model)
            else:
                reason = str(res.get("escalation_reason", wstatus))
                kanban.release_claim(kanban_id, "Blocked", review_note=reason)
                if source == "queue":
                    _update_queue_task(queue_path, task["id"], "Blocked", error=reason, deterministic_check=det)
                report["counts"]["failed_or_blocked"] += 1
                pst["failed"] += 1

            report["executed_tasks"].append({
                "task_id": kanban_id,
                "project_id": task["project_id"],
                "profile": task["profile"],
                "worker_status": wstatus,
                "deterministic_status": det["status"],
                "latency_sec": met.get("latency_sec", exec_dt),
                "context_overflow": bool(met.get("context_overflow")),
                "report_path": rep_path_str,
            })
            write_session_reports(report, report_json_path, report_md_path)

    finally:
        report["vram_unloaded"] = _unload_safely(endpoint, model)
        report["elapsed_wall_sec"] = round(time.monotonic() - start_mono, 2)
        report["updated_at_iso"] = _now_iso()
        report["status"] = "COMPLETED_4H_WINDOW" if time.monotonic() >= deadline_mono else "STOPPED_CLEANLY"
        write_session_reports(report, report_json_path, report_md_path)
        slock.release()

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 4-hour unattended local Qwen learning session")
    parser.add_argument("--hours", type=float, default=4.0, help="Max session duration in hours (default: 4.0)")
    parser.add_argument("--poll-interval", type=int, default=30, help="Seconds between idle/resource checks")
    parser.add_argument("--dry-run", action="store_true", help="Seed queue and inspect readiness without loading Ollama")
    parser.add_argument("--seed-only", action="store_true", help="Seed curated task queue and exit")
    parser.add_argument("--max-tasks", type=int, default=0, help="Optional cap on tasks executed (0 = unlimited until queue/deadline)")
    args = parser.parse_args()

    out = run_4h_session(
        hours=args.hours,
        poll_interval_sec=args.poll_interval,
        dry_run=args.dry_run,
        seed_only=args.seed_only,
        max_tasks=args.max_tasks,
    )
    print(json.dumps({"status": out["status"], "seed_info": out["seed_info"], "counts": out["counts"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

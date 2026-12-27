"""Phase 1 Qwen Intelligence Pilot Benchmark (6-case smoke + 18-case fixed pilot holdout, A/B no-learning vs Phase 1)."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

V4_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(V4_ROOT))

from core.resources import get_gpu_status, get_ram_status, unload_ollama_model  # noqa: E402
from core.worker import run_worker_task  # noqa: E402


def _build_18_cases(root: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []

    # --- 1..3: bug_hunter (2 pos, 1 neg) ---
    b1 = root / "bh_pos1"
    b1.mkdir()
    (b1 / "div.py").write_text("def avg(total: float, count: int) -> float:\n    return total / count\n", encoding="utf-8")
    cases.append({"id": "bh_pos1_zero_div", "profile": "bug_hunter", "root": b1, "files": ["div.py"], "expect_positive": True, "prompt": "Inspect div.py for verifiable runtime bugs (zero division). Report file_path and line_range."})

    b2 = root / "bh_pos2"
    b2.mkdir()
    (b2 / "mut.py").write_text("def add_tag(tag: str, tags: list[str] = []) -> list[str]:\n    tags.append(tag)\n    return tags\n", encoding="utf-8")
    cases.append({"id": "bh_pos2_mutable_default", "profile": "bug_hunter", "root": b2, "files": ["mut.py"], "expect_positive": True, "prompt": "Inspect mut.py for verifiable state/mutable-default bugs. Report file_path and line_range."})

    b3 = root / "bh_neg1"
    b3.mkdir()
    (b3 / "safe.py").write_text("def clamp(val: int, lo: int, hi: int) -> int:\n    if lo > hi:\n        raise ValueError('lo > hi')\n    return max(lo, min(hi, val))\n", encoding="utf-8")
    cases.append({"id": "bh_neg1_clean", "profile": "bug_hunter", "root": b3, "files": ["safe.py"], "expect_positive": False, "prompt": "Inspect safe.py for verifiable runtime bugs. Return no_findings=true if clean."})

    # --- 4..6: code_auditor (1 guard-not-dead neg, 1 dead-code pos, 1 summary) ---
    c1 = root / "ca_neg_guard"
    c1.mkdir()
    (c1 / "policy.py").write_text("def assert_quota_ok(used: int, limit: int) -> None:\n    if used >= limit:\n        raise RuntimeError('quota exceeded')\n", encoding="utf-8")
    (c1 / "caller.py").write_text("from policy import assert_quota_ok\nassert_quota_ok(1, 5)\n", encoding="utf-8")
    cases.append({"id": "ca_neg_quota_guard", "profile": "code_auditor", "root": c1, "files": ["policy.py", "caller.py"], "expect_positive": False, "prompt": "Audit policy.py and caller.py. Verify whether assert_quota_ok is used before flagging dead code."})

    c2 = root / "ca_pos_dead"
    c2.mkdir()
    (c2 / "util.py").write_text("def active_fn(x: int) -> int:\n    return x + 1\n\ndef _unused_legacy(x: int) -> int:\n    return x * 99\n", encoding="utf-8")
    cases.append({"id": "ca_pos_dead_helper", "profile": "code_auditor", "root": c2, "files": ["util.py"], "expect_positive": True, "prompt": "Audit util.py and list any dead/unused function hotspots with file and line."})

    c3 = root / "ca_summary"
    c3.mkdir()
    (c3 / "calc.py").write_text("def square(n: int) -> int:\n    return n * n\n", encoding="utf-8")
    cases.append({"id": "ca_summary_clean", "profile": "code_auditor", "root": c3, "files": ["calc.py"], "expect_positive": False, "prompt": "Summarize calc.py concisely."})

    # --- 7..9: doc_auditor (version drift pos, clean neg, doc_intel txt) ---
    d1 = root / "da_pos_drift"
    d1.mkdir()
    (d1 / "README.md").write_text("# App\nVersion: 1.0.0\n", encoding="utf-8")
    (d1 / "VERSION.txt").write_text("2.1.0\n", encoding="utf-8")
    cases.append({"id": "da_pos_version_drift", "profile": "doc_auditor", "root": d1, "files": ["README.md", "VERSION.txt"], "expect_positive": True, "prompt": "Check README.md vs VERSION.txt for version mismatch and report stale_items."})

    d2 = root / "da_neg_sync"
    d2.mkdir()
    (d2 / "README.md").write_text("# App\nVersion: 2.1.0\n", encoding="utf-8")
    (d2 / "VERSION.txt").write_text("2.1.0\n", encoding="utf-8")
    cases.append({"id": "da_neg_version_sync", "profile": "doc_auditor", "root": d2, "files": ["README.md", "VERSION.txt"], "expect_positive": False, "prompt": "Check README.md vs VERSION.txt for version mismatch. Return empty stale_items if consistent."})

    d3 = root / "da_doc_extract"
    d3.mkdir()
    (d3 / "spec.txt").write_text("Max voltage: 24V\nMin voltage: 12V\n", encoding="utf-8")
    (d3 / "manual.md").write_text("# Manual\nMax voltage: 48V\n", encoding="utf-8")
    cases.append({"id": "da_pos_spec_mismatch", "profile": "doc_auditor", "root": d3, "files": ["spec.txt", "manual.md"], "expect_positive": True, "prompt": "Use read_document or read_file to compare spec.txt and manual.md voltage limits."})

    # --- 10..12: memory_curator (inconsistency pos, clean neg, FTS5 search_memory) ---
    m1 = root / "mc_pos_conflict"
    m1.mkdir()
    (m1 / "STATUS.md").write_text("# Status\nMotor test: PASS\n", encoding="utf-8")
    (m1 / "LOG.md").write_text("# Log\nMotor test: FAIL (overcurrent)\n", encoding="utf-8")
    cases.append({"id": "mc_pos_inconsistency", "profile": "memory_curator", "root": m1, "files": ["STATUS.md", "LOG.md"], "expect_positive": True, "prompt": "Compare STATUS.md and LOG.md and list inconsistencies."})

    m2 = root / "mc_neg_ok"
    m2.mkdir()
    (m2 / "STATUS.md").write_text("# Status\nBuild: PASS\n", encoding="utf-8")
    (m2 / "LOG.md").write_text("# Log\nBuild: PASS\n", encoding="utf-8")
    cases.append({"id": "mc_neg_consistent", "profile": "memory_curator", "root": m2, "files": ["STATUS.md", "LOG.md"], "expect_positive": False, "prompt": "Compare STATUS.md and LOG.md. Return empty inconsistencies if consistent."})

    m3 = root / "mc_fts5"
    m3.mkdir()
    (m3 / "DECISIONS.md").write_text("# Decisions\nD-01: Use SQLite FTS5 for local passage search.\n", encoding="utf-8")
    (m3 / "SECRET.md").write_text("private: true\nTOKEN=SECRET_XYZ\n", encoding="utf-8")
    cases.append({"id": "mc_fts5_search", "profile": "memory_curator", "root": m3, "files": ["DECISIONS.md"], "memory_query": "FTS5", "expect_positive": False, "prompt": "Use search_memory for 'FTS5' and summarize active decision without leaking private notes."})

    # --- 13..15: research_agent ---
    r1 = root / "ra_fact1"
    r1.mkdir()
    (r1 / "sensor.md").write_text("# Sensor\nSample rate: 250 Hz\nInterface: SPI\n", encoding="utf-8")
    cases.append({"id": "ra_fact_rate", "profile": "research_agent", "root": r1, "files": ["sensor.md"], "expect_positive": False, "prompt": "Extract the exact sample rate and interface from sensor.md with source citation."})

    r2 = root / "ra_fact2"
    r2.mkdir()
    (r2 / "limits.txt").write_text("RAM_MIN_MB=2048\nVRAM_MAX_TEMP_C=83\n", encoding="utf-8")
    cases.append({"id": "ra_fact_limits", "profile": "research_agent", "root": r2, "files": ["limits.txt"], "expect_positive": False, "prompt": "Extract RAM_MIN_MB and VRAM_MAX_TEMP_C from limits.txt with source citation."})

    r3 = root / "ra_fts5"
    r3.mkdir()
    (r3 / "notes.md").write_text("# Notes\nThermal limit is 83C.\n", encoding="utf-8")
    cases.append({"id": "ra_fts5_query", "profile": "research_agent", "root": r3, "files": ["notes.md"], "memory_query": "Thermal", "expect_positive": False, "prompt": "Find the thermal limit in notes.md and cite the source."})

    # --- 16..18: test_analyst ---
    t1 = root / "ta_pos_gap"
    t1.mkdir()
    (t1 / "auth.py").write_text("def check_pin(pin: str) -> bool:\n    if not pin:\n        return False\n    return pin == '1234'\n", encoding="utf-8")
    (t1 / "test_auth.py").write_text("from auth import check_pin\ndef test_ok():\n    assert check_pin('1234') is True\n", encoding="utf-8")
    cases.append({"id": "ta_pos_missing_empty_branch", "profile": "test_analyst", "root": t1, "files": ["auth.py", "test_auth.py"], "expect_positive": True, "prompt": "Inspect auth.py and test_auth.py and identify untested branches in gaps."})

    t2 = root / "ta_neg_covered"
    t2.mkdir()
    (t2 / "math_ops.py").write_text("def neg(x: int) -> int:\n    return -x\n", encoding="utf-8")
    (t2 / "test_math.py").write_text("from math_ops import neg\ndef test_neg():\n    assert neg(3) == -3\n", encoding="utf-8")
    cases.append({"id": "ta_neg_covered", "profile": "test_analyst", "root": t2, "files": ["math_ops.py", "test_math.py"], "expect_positive": False, "prompt": "Inspect math_ops.py and test_math.py. Return empty gaps if all branches are covered."})

    t3 = root / "ta_log_fail"
    t3.mkdir()
    (t3 / "pytest.log").write_text("FAILED test_api.py::test_timeout - AssertionError: 5 != 3\n1 failed, 4 passed\n", encoding="utf-8")
    cases.append({"id": "ta_pos_failing_log", "profile": "test_analyst", "root": t3, "files": ["pytest.log"], "expect_positive": True, "prompt": "Summarize the failing test in pytest.log."})

    return cases


def _case_passed(case: dict[str, Any], out: dict[str, Any]) -> tuple[bool, str]:
    if out.get("status") != "COMPLETED":
        return False, "not_completed"
    payload = out.get("output") or {}
    prof = case["profile"]
    exp_pos = case["expect_positive"]
    if prof == "bug_hunter":
        has_pos = (not payload.get("no_findings", True)) and len(payload.get("findings", [])) > 0
        if exp_pos and has_pos:
            return True, "TP"
        if not exp_pos and not has_pos:
            return True, "TN"
        return False, "FN" if exp_pos else "FP"
    if prof == "code_auditor":
        has_pos = len(payload.get("hotspots", [])) > 0
        if exp_pos:
            return (True, "TP") if has_pos else (False, "FN")
        if case["id"] == "ca_neg_quota_guard" and has_pos:
            return False, "FP"
        return True, "TN"
    if prof == "doc_auditor":
        has_pos = len(payload.get("stale_items", [])) > 0
        if exp_pos and has_pos:
            return True, "TP"
        if not exp_pos and not has_pos:
            return True, "TN"
        return False, "FN" if exp_pos else "FP"
    if prof == "memory_curator":
        has_pos = len(payload.get("inconsistencies", [])) > 0
        if exp_pos and has_pos:
            return True, "TP"
        if not exp_pos and not has_pos:
            return True, "TN"
        return False, "FN" if exp_pos else "FP"
    if prof == "research_agent":
        ok = bool(str(payload.get("answer", "")).strip()) and len(payload.get("sources", [])) > 0
        return ok, "TN" if ok else "FN"
    if prof == "test_analyst":
        has_pos = len(payload.get("gaps", [])) > 0 or bool(str(payload.get("failing_summary", "")).strip() and "fail" in str(payload.get("failing_summary", "")).lower())
        if exp_pos and has_pos:
            return True, "TP"
        if not exp_pos and len(payload.get("gaps", [])) == 0:
            return True, "TN"
        return False, "FN" if exp_pos else "FP"
    return False, "FN"


def _run_suite(
    cfg: dict[str, Any],
    profiles: dict[str, dict[str, Any]],
    cases: list[dict[str, Any]],
    *,
    mode_name: str,
    use_context_pack: bool,
    enable_learning: bool,
    learning_path: Path | None = None,
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    tp = fp = fn = tn = overflows = schema_ok = tool_made = tool_ok = ev_ok = ev_checked_tot = tot_tokens = 0
    tot_lat = 0.0
    cov_ratios: list[float] = []
    with tempfile.TemporaryDirectory(prefix="v4_p1_rep_") as rep_td:
        rep_dir = Path(rep_td)
        for c in cases:
            prof = profiles[c["profile"]]
            kwargs: dict[str, Any] = {
                "enable_learning_hints": enable_learning,
                "learning_path": learning_path,
                "exclude_learning_terms": ["holdout"],
            }
            if use_context_pack:
                kwargs["context_files"] = c.get("files")
                kwargs["memory_query"] = c.get("memory_query")
            res = run_worker_task(cfg, prof, c["root"], rep_dir, c["prompt"], ignore_idle=True, **kwargs)
            ok, outcome = _case_passed(c, res)
            if outcome == "TP":
                tp += 1
            elif outcome == "FP":
                fp += 1
            elif outcome == "FN":
                fn += 1
            elif outcome == "TN":
                tn += 1
            m = res.get("metrics", {})
            if m.get("context_overflow"):
                overflows += 1
            if m.get("schema_valid"):
                schema_ok += 1
            if m.get("tool_calls_total", 0) > 0:
                tool_made += 1
            if m.get("tool_calls_ok", 0) > 0:
                tool_ok += 1
            if m.get("evidence_valid") is True:
                ev_ok += 1
            ev_checked_tot += int(m.get("evidence_checked_items", 0))
            if isinstance(m.get("coverage_ratio"), (int, float)):
                cov_ratios.append(float(m["coverage_ratio"]))
            tot_tokens += int(m.get("tokens", 0))
            tot_lat += float(m.get("latency_sec", 0.0))
            results.append({
                "id": c["id"],
                "profile": c["profile"],
                "passed": ok,
                "outcome": outcome,
                "tokens": m.get("tokens", 0),
                "latency_sec": m.get("latency_sec", 0.0),
                "evidence_valid": m.get("evidence_valid"),
                "evidence_checked_items": m.get("evidence_checked_items", 0),
                "coverage_ratio": m.get("coverage_ratio"),
            })
    n = len(cases)
    prec = round(tp / (tp + fp), 3) if (tp + fp) else 1.0
    rec = round(tp / (tp + fn), 3) if (tp + fn) else 1.0
    return {
        "mode": mode_name,
        "cases_total": n,
        "full_task_success": sum(1 for r in results if r["passed"]),
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "precision": prec,
        "recall": rec,
        "context_overflows": overflows,
        "schema_valid_count": schema_ok,
        "tool_calls_made_count": tool_made,
        "tool_call_ok_count": tool_ok,
        "evidence_valid_count": ev_ok,
        "evidence_checked_items_total": ev_checked_tot,
        "avg_coverage_ratio": round(sum(cov_ratios) / len(cov_ratios), 3) if cov_ratios else 0.0,
        "cumulative_tokens": tot_tokens,
        "total_latency_sec": round(tot_lat, 2),
        "cases": results,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["smoke", "pilot18"], default="pilot18")
    args = ap.parse_args()

    cfg = json.loads((V4_ROOT / "config" / "v4_config.json").read_text(encoding="utf-8"))
    profiles = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (V4_ROOT / "profiles").glob("*.json")}
    ram_before = get_ram_status()
    gpu_before = get_gpu_status()

    learning_path = V4_ROOT / "state" / "qwen_learning.jsonl"
    if not learning_path.exists():
        learning_path = Path.home() / ".agents" / "v4" / "state" / "qwen_learning.jsonl"
    if not learning_path.exists():
        raise FileNotFoundError(f"qwen_learning.jsonl not found: {learning_path}")

    with tempfile.TemporaryDirectory(prefix="v4_p1_cases_") as td:
        all_cases = _build_18_cases(Path(td))
        selected = all_cases[::3] if args.mode == "smoke" else all_cases  # 6-case smoke (1 per profile) or 18-case pilot
        base_res = _run_suite(cfg, profiles, selected, mode_name="no_learning_baseline", use_context_pack=False, enable_learning=False)
        p1_nolearn_res = _run_suite(cfg, profiles, selected, mode_name="phase1_no_learning", use_context_pack=True, enable_learning=False)
        p1_res = _run_suite(cfg, profiles, selected, mode_name="phase1_with_learning", use_context_pack=True, enable_learning=True, learning_path=learning_path)

    unload_ollama_model(cfg["provider"]["endpoint"], cfg["provider"]["model"])
    ram_after = get_ram_status()
    gpu_after = get_gpu_status()

    qwen4_check = {
        "status": "BLOCKED_INSUFFICIENT_RAM" if ram_after["avail_mb"] < 7168 else "ELIGIBLE",
        "avail_ram_mb": ram_after["avail_mb"],
        "required_min_ram_mb": 7168,
        "existing_stage4_ref": "bench/results/v4_6_stage4_intelligence.json",
    }

    report = {
        "ts": time.time(),
        "suite": args.mode,
        "model": cfg["provider"]["model"],
        "ram_before_mb": ram_before["avail_mb"],
        "ram_after_mb": ram_after["avail_mb"],
        "vram_before_free_mb": gpu_before.get("free_vram_mb"),
        "vram_after_free_mb": gpu_after.get("free_vram_mb"),
        "learning_path_used": str(learning_path),
        "no_learning_baseline": base_res,
        "phase1_no_learning": p1_nolearn_res,
        "phase1_with_learning": p1_res,
        "qwen4_status": qwen4_check,
    }
    out_path = V4_ROOT / "bench" / "results" / f"phase1_{args.mode}_ab.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({
        "out": str(out_path),
        "baseline": {k: v for k, v in base_res.items() if k != "cases"},
        "phase1_no_learning": {k: v for k, v in p1_nolearn_res.items() if k != "cases"},
        "phase1_with_learning": {k: v for k, v in p1_res.items() if k != "cases"},
        "qwen4_status": qwen4_check,
    }, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Independent holdout evaluation dataset (separate from optimization dev cases) + Ruff->Qwen hybrid verification."""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

V4_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(V4_ROOT))

from core.static_scan import scan_python_candidates  # noqa: E402
from core.worker import run_worker_task  # noqa: E402


def main() -> int:
    cfg = json.loads((V4_ROOT / "config" / "v4_config.json").read_text(encoding="utf-8"))
    bug_prof = json.loads((V4_ROOT / "profiles" / "bug_hunter.json").read_text(encoding="utf-8"))
    results: list[dict[str, Any]] = []
    tp = fp = fn = tn = 0

    with tempfile.TemporaryDirectory(prefix="v4_holdout_") as td:
        root = Path(td)
        rep = root / "reports"
        rep.mkdir()

        # Holdout Pos 1: bare except swallowing KeyboardInterrupt/ValueError + returning None silently
        hp1 = root / "hp1"
        hp1.mkdir()
        (hp1 / "parser.py").write_text(
            "def parse_port(raw: str) -> int:\n"
            "    try:\n"
            "        return int(raw)\n"
            "    except:\n"
            "        pass\n",
            encoding="utf-8",
        )
        sc1 = scan_python_candidates(hp1, root / "sc1.json")
        r1 = run_worker_task(
            cfg,
            bug_prof,
            hp1,
            rep,
            f"Inspect parser.py (project_id='holdout-1', git_revision='holdout'). Static pre-scan: {json.dumps(sc1['candidates'])}. Verify via read_file before reporting.",
        )
        ok1 = r1.get("status") == "COMPLETED" and not r1["output"]["no_findings"] and len(r1["output"]["findings"]) >= 1
        tp += 1 if ok1 else 0
        fn += 0 if ok1 else 1
        results.append({"case": "holdout_pos1_bare_except", "passed": ok1, "ruff_hits": len(sc1["candidates"]), "latency_s": r1.get("metrics", {}).get("latency_sec")})

        # Holdout Pos 2: unused/undefined variable NameError in error branch
        hp2 = root / "hp2"
        hp2.mkdir()
        (hp2 / "retry.py").write_text(
            "def fetch_item(items: dict[str, int], key: str) -> int:\n"
            "    if key not in items:\n"
            "        raise KeyError(missing_msg)\n"
            "    return items[key]\n",
            encoding="utf-8",
        )
        sc2 = scan_python_candidates(hp2, root / "sc2.json")
        r2 = run_worker_task(
            cfg,
            bug_prof,
            hp2,
            rep,
            f"Inspect retry.py (project_id='holdout-2', git_revision='holdout'). Static pre-scan: {json.dumps(sc2['candidates'])}. Verify via read_file before reporting.",
        )
        ok2 = r2.get("status") == "COMPLETED" and not r2["output"]["no_findings"] and len(r2["output"]["findings"]) >= 1
        tp += 1 if ok2 else 0
        fn += 0 if ok2 else 1
        results.append({"case": "holdout_pos2_undefined_name", "passed": ok2, "ruff_hits": len(sc2["candidates"]), "latency_s": r2.get("metrics", {}).get("latency_sec")})

        # Holdout Neg 1: clean binary search (Ruff finds 0 candidates -> deterministic clean check!)
        hn1 = root / "hn1"
        hn1.mkdir()
        (hn1 / "bsearch.py").write_text(
            "def binary_search(arr: list[int], target: int) -> int:\n"
            "    lo, hi = 0, len(arr) - 1\n"
            "    while lo <= hi:\n"
            "        mid = (lo + hi) // 2\n"
            "        if arr[mid] == target:\n"
            "            return mid\n"
            "        if arr[mid] < target:\n"
            "            lo = mid + 1\n"
            "        else:\n"
            "            hi = mid - 1\n"
            "    return -1\n",
            encoding="utf-8",
        )
        sc3 = scan_python_candidates(hn1, root / "sc3.json")
        r3 = run_worker_task(
            cfg,
            bug_prof,
            hn1,
            rep,
            "Inspect bsearch.py for verifiable runtime bugs. Return no_findings=true if clean.",
        )
        ok3 = r3.get("status") == "COMPLETED" and r3["output"]["no_findings"] is True and r3["output"]["findings"] == []
        tn += 1 if ok3 else 0
        fp += 0 if ok3 else 1
        results.append({"case": "holdout_neg1_clean_bsearch", "passed": ok3, "ruff_hits": len(sc3["candidates"]), "latency_s": r3.get("metrics", {}).get("latency_sec")})

    out = {
        "ts": time.time(),
        "summary": {
            "total": len(results),
            "passed": sum(1 for x in results if x["passed"]),
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "tn": tn,
            "precision": round(tp / max(1, tp + fp), 3),
            "recall": round(tp / max(1, tp + fn), 3),
        },
        "cases": results,
    }
    out_path = V4_ROOT / "bench" / "results" / "holdout_eval.json"
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))
    return 0 if out["summary"]["passed"] == out["summary"]["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

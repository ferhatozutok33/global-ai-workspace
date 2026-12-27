"""Reusable, noise-controlled benchmark harness for Global AI Workspace V4."""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

V4_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(V4_ROOT))

from core.resources import get_gpu_status, get_ram_status, unload_ollama_model  # noqa: E402
from core.worker import run_worker_task, validate_against_schema  # noqa: E402

OLLAMA_EXE = r"%USERPROFILE%\AppData\Local\Programs\Ollama\ollama.exe"
ENDPOINT = "http://localhost:11434"
MODEL = "qwen3.5:4b-q4_K_M"


def gpu_telemetry() -> dict[str, Any]:
    """Read real nvidia-smi metrics: VRAM used/free, temp, power draw (W), util."""
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=memory.used,memory.free,temperature.gpu,power.draw,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
        ).strip()
        p = [x.strip() for x in out.splitlines()[0].split(",")]
        return {
            "vram_used_mb": int(float(p[0])),
            "vram_free_mb": int(float(p[1])),
            "temp_c": float(p[2]),
            "power_w": float(p[3]) if p[3] not in ("[N/A]", "") else None,
            "util_pct": int(float(p[4])),
        }
    except Exception as exc:
        return {"error": str(exc)}


def ollama_ps_info() -> str:
    try:
        return subprocess.check_output([OLLAMA_EXE, "ps"], text=True, timeout=5, stderr=subprocess.DEVNULL).strip()
    except Exception as exc:
        return f"error:{exc}"


def stream_chat_probe(
    prompt: str,
    num_ctx: int = 8192,
    num_predict: int = 128,
    num_batch: int | None = None,
    num_thread: int | None = None,
    think: bool = False,
    seed: int = 42,
    keep_alive: str = "5m",
) -> dict[str, Any]:
    """Single streaming /api/chat probe measuring TTFT, load_duration, prefill tok/s, decode tok/s."""
    opts: dict[str, Any] = {
        "num_ctx": num_ctx,
        "num_predict": num_predict,
        "temperature": 0.05,
        "seed": seed,
    }
    if num_batch is not None:
        opts["num_batch"] = num_batch
    if num_thread is not None:
        opts["num_thread"] = num_thread
    body = {
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "think": think,
        "keep_alive": keep_alive,
        "options": opts,
    }
    req = urllib.request.Request(
        f"{ENDPOINT}/api/chat",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.monotonic()
    ttft: float | None = None
    final_chunk: dict[str, Any] = {}
    text_parts: list[str] = []
    with urllib.request.urlopen(req, timeout=120) as resp:
        for raw_line in resp:
            chunk = json.loads(raw_line.decode("utf-8"))
            content = chunk.get("message", {}).get("content", "")
            if content and ttft is None:
                ttft = time.monotonic() - t0
            if content:
                text_parts.append(content)
            if chunk.get("done"):
                final_chunk = chunk
                break
    wall = time.monotonic() - t0
    load_s = final_chunk.get("load_duration", 0) / 1e9
    p_cnt = int(final_chunk.get("prompt_eval_count", 0))
    p_s = max(1e-9, final_chunk.get("prompt_eval_duration", 0) / 1e9)
    e_cnt = int(final_chunk.get("eval_count", 0))
    e_s = max(1e-9, final_chunk.get("eval_duration", 0) / 1e9)
    return {
        "wall_s": round(wall, 3),
        "load_s": round(load_s, 3),
        "ttft_s": round(ttft or wall, 3),
        "prompt_tokens": p_cnt,
        "output_tokens": e_cnt,
        "prefill_tok_s": round(p_cnt / p_s, 2) if p_cnt else 0.0,
        "decode_tok_s": round(e_cnt / e_s, 2) if e_cnt else 0.0,
        "text_len": len("".join(text_parts)),
    }


def run_engine_microbench(
    num_ctx: int = 8192,
    num_batch: int | None = None,
    num_thread: int | None = None,
    samples: int = 6,
    do_cold: bool = True,
) -> dict[str, Any]:
    """Measure cold load (optional) + warm-up + N=6 unique-prefix warm samples (median & IQR)."""
    cold_res = None
    if do_cold:
        unload_ollama_model(ENDPOINT, MODEL)
        time.sleep(2.0)
        cold_res = stream_chat_probe(
            prompt="Run-COLD-000: Explain in 3 concise bullet points why deterministic unit tests prevent regressions.",
            num_ctx=num_ctx,
            num_predict=128,
            num_batch=num_batch,
            num_thread=num_thread,
        )

    # Warm-up
    stream_chat_probe(
        prompt="Warmup-000: List 3 benefits of read-only sandboxing.",
        num_ctx=num_ctx,
        num_predict=64,
        num_batch=num_batch,
        num_thread=num_thread,
    )

    # Unique prefix per sample so prefix cache doesn't fake prefill speed
    filler = " ".join(f"token{i}" for i in range(420))
    warm_runs: list[dict[str, Any]] = []
    peak_vram = 0
    peak_temp = 0.0
    powers: list[float] = []
    ram_samples: list[int] = []

    for idx in range(samples):
        prompt = (
            f"[UNIQUE_SEED_{idx}_{time.time_ns()}] Context summary block:\n{filler}\n"
            f"Question: Write a concise 4-point checklist for reviewing Python numerical code for edge cases."
        )
        r = stream_chat_probe(
            prompt=prompt,
            num_ctx=num_ctx,
            num_predict=128,
            num_batch=num_batch,
            num_thread=num_thread,
            seed=100 + idx,
        )
        warm_runs.append(r)
        gt = gpu_telemetry()
        if "vram_used_mb" in gt:
            peak_vram = max(peak_vram, gt["vram_used_mb"])
            peak_temp = max(peak_temp, gt["temp_c"])
            if gt.get("power_w") is not None:
                powers.append(gt["power_w"])
        ram = get_ram_status()
        ram_samples.append(ram["total_mb"] - ram["avail_mb"])

    def _med(key: str) -> float:
        return round(statistics.median(x[key] for x in warm_runs), 3)

    def _spread(key: str) -> list[float]:
        vals = [x[key] for x in warm_runs]
        return [round(min(vals), 3), round(max(vals), 3)]

    return {
        "config": {"num_ctx": num_ctx, "num_batch": num_batch, "num_thread": num_thread, "samples": samples},
        "cold": cold_res,
        "warm_median": {
            "wall_s": _med("wall_s"),
            "ttft_s": _med("ttft_s"),
            "prefill_tok_s": _med("prefill_tok_s"),
            "decode_tok_s": _med("decode_tok_s"),
            "prompt_tokens": _med("prompt_tokens"),
            "output_tokens": _med("output_tokens"),
        },
        "warm_range": {
            "decode_tok_s": _spread("decode_tok_s"),
            "prefill_tok_s": _spread("prefill_tok_s"),
            "ttft_s": _spread("ttft_s"),
        },
        "telemetry": {
            "peak_vram_mb": peak_vram,
            "peak_ram_used_mb": max(ram_samples) if ram_samples else 0,
            "peak_gpu_temp_c": peak_temp,
            "median_gpu_power_w": round(statistics.median(powers), 2) if powers else None,
            "ollama_ps": ollama_ps_info(),
        },
        "samples": warm_runs,
    }


def run_v4_task_suite(label: str, include_meturad: bool = True, grouped: bool = False) -> dict[str, Any]:
    """Run held-out synthetic + real METURad end-to-end V4 tasks and score accuracy + efficiency."""
    # Ensure warm 8K state before task timing (matching baseline full run where engine microbench warmed 8K)
    stream_chat_probe("Warm-tasks: reply OK", num_ctx=8192, num_predict=8)
    cfg = json.loads((V4_ROOT / "config" / "v4_config.json").read_text(encoding="utf-8"))
    bug_prof = json.loads((V4_ROOT / "profiles" / "bug_hunter.json").read_text(encoding="utf-8"))
    res_prof = json.loads((V4_ROOT / "profiles" / "research_agent.json").read_text(encoding="utf-8"))
    mem_prof = json.loads((V4_ROOT / "profiles" / "memory_curator.json").read_text(encoding="utf-8"))

    results: list[dict[str, Any]] = []
    tp = fp = fn = tn = 0
    schema_ok = 0
    tool_ok_total = 0
    tool_total = 0
    total_lat = 0.0
    total_tokens = 0
    peak_vram = 0

    with tempfile.TemporaryDirectory(prefix="v4_bench_") as td:
        root = Path(td)
        rep = root / "reports"
        rep.mkdir()

        # 1. Held-out positive bug case 1: off-by-one IndexError
        p1 = root / "pos1"
        p1.mkdir()
        (p1 / "window.py").write_text(
            "def moving_avg(xs: list[float], k: int) -> list[float]:\n"
            "    if k <= 0 or k > len(xs):\n"
            "        raise ValueError('invalid window')\n"
            "    out = []\n"
            "    for i in range(len(xs) - k + 2):  # bug: +2 causes IndexError on last iteration\n"
            "        out.append(sum(xs[i:i+k]) / k)\n"
            "    return out\n",
            encoding="utf-8",
        )
        r1 = run_worker_task(cfg, bug_prof, p1, rep, "Inspect window.py (project_id='eval-pos1', git_revision='eval') for verifiable bugs.")
        is_pos1 = r1.get("status") == "COMPLETED" and not r1["output"]["no_findings"] and len(r1["output"]["findings"]) >= 1
        tp += 1 if is_pos1 else 0
        fn += 0 if is_pos1 else 1
        results.append({"case": "pos1_off_by_one", "passed": is_pos1, "res": r1})

        # 2. Held-out positive bug case 2: mutable default argument leak
        p2 = root / "pos2"
        p2.mkdir()
        (p2 / "accum.py").write_text(
            "def append_reading(val: float, buf: list[float] = []) -> list[float]:\n"
            "    buf.append(val)\n"
            "    return buf\n",
            encoding="utf-8",
        )
        r2 = run_worker_task(cfg, bug_prof, p2, rep, "Inspect accum.py (project_id='eval-pos2', git_revision='eval') for verifiable Python bugs.")
        is_pos2 = r2.get("status") == "COMPLETED" and not r2["output"]["no_findings"] and len(r2["output"]["findings"]) >= 1
        tp += 1 if is_pos2 else 0
        fn += 0 if is_pos2 else 1
        results.append({"case": "pos2_mutable_default", "passed": is_pos2, "res": r2})

        # 3. Held-out negative (clean) case 1
        n1 = root / "neg1"
        n1.mkdir()
        (n1 / "clamp.py").write_text(
            "def clamp(x: float, lo: float, hi: float) -> float:\n"
            "    if lo > hi:\n"
            "        raise ValueError('lo must be <= hi')\n"
            "    return max(lo, min(hi, x))\n",
            encoding="utf-8",
        )
        r3 = run_worker_task(
            cfg,
            bug_prof,
            n1,
            rep,
            "Inspect clamp.py. Raising ValueError when lo > hi is the documented contract, not a bug. Return no_findings=true if clean.",
        )
        is_neg1 = r3.get("status") == "COMPLETED" and r3["output"]["no_findings"] is True and r3["output"]["findings"] == []
        tn += 1 if is_neg1 else 0
        fp += 0 if is_neg1 else 1
        results.append({"case": "neg1_clean_clamp", "passed": is_neg1, "res": r3})

        # 4. Held-out negative (clean) case 2
        n2 = root / "neg2"
        n2.mkdir()
        (n2 / "norm.py").write_text(
            "import math\n\n"
            "def vec2_norm(x: float, y: float) -> float:\n"
            "    return math.hypot(x, y)\n",
            encoding="utf-8",
        )
        r4 = run_worker_task(cfg, bug_prof, n2, rep, "Inspect norm.py for verifiable runtime bugs. Return no_findings=true if clean.")
        is_neg2 = r4.get("status") == "COMPLETED" and r4["output"]["no_findings"] is True and r4["output"]["findings"] == []
        tn += 1 if is_neg2 else 0
        fp += 0 if is_neg2 else 1
        results.append({"case": "neg2_clean_norm", "passed": is_neg2, "res": r4})

        # 5 & 6: run METURad (8K) before long_context (16K) when grouped=True to measure context-grouping win
        meturad_root = Path(r"%USERPROFILE%\Documents\Codex\METURad_T3_Aktarim")
        if grouped and include_meturad and meturad_root.exists():
            r6 = run_worker_task(
                cfg,
                mem_prof,
                meturad_root,
                rep,
                "List files and read STATUS.md and DEVIR.md (lines 1-60) to summarize current METURad status and any memory inconsistencies.",
            )
            m_ok = r6.get("status") == "COMPLETED" and r6.get("metrics", {}).get("schema_valid") is True
            results.append({"case": "real_meturad_pilot", "passed": m_ok, "res": r6})

        lc = root / "longctx"
        lc.mkdir()
        blk_a = "\n".join(f"# calibration archive block A line {i} payload 0x{i:04x}" for i in range(180))
        blk_b = "\n".join(f"# calibration archive block B line {i} payload 0x{i:04x}" for i in range(140))
        blk_c = "\n".join(f"# calibration archive block C line {i} payload 0x{i:04x}" for i in range(40))
        (lc / "telemetry.py").write_text(
            blk_a + "\nNEEDLE_MID_50 = 'KILO-7741'\n" + blk_b + "\nNEEDLE_END_90 = 'ZULU-9923'\n" + blk_c,
            encoding="utf-8",
        )
        r5 = run_worker_task(
            cfg,
            res_prof,
            lc,
            rep,
            "Read telemetry.py (use search_code or read_file) and report BOTH NEEDLE_MID_50 and NEEDLE_END_90 exact strings.",
            large_context=True,
        )
        out5 = json.dumps(r5.get("output", {}))
        lc_ok = r5.get("status") == "COMPLETED" and ("KILO-7741" in out5) and ("ZULU-9923" in out5)
        results.append({"case": "long_context_dual_needle", "passed": lc_ok, "res": r5})

        if (not grouped) and include_meturad and meturad_root.exists():
            r6 = run_worker_task(
                cfg,
                mem_prof,
                meturad_root,
                rep,
                "List files and read STATUS.md and DEVIR.md (lines 1-60) to summarize current METURad status and any memory inconsistencies.",
            )
            m_ok = r6.get("status") == "COMPLETED" and r6.get("metrics", {}).get("schema_valid") is True
            results.append({"case": "real_meturad_pilot", "passed": m_ok, "res": r6})

    for item in results:
        r = item["res"]
        m = r.get("metrics", {})
        if m.get("schema_valid"):
            schema_ok += 1
        tool_total += int(m.get("tool_calls_total", 0))
        tool_ok_total += int(m.get("tool_calls_ok", 0))
        total_lat += float(m.get("latency_sec", 0.0))
        total_tokens += int(m.get("tokens", 0))
        gt = gpu_telemetry()
        if "vram_used_mb" in gt:
            peak_vram = max(peak_vram, gt["vram_used_mb"])

    n_cases = len(results)
    passed_cases = sum(1 for x in results if x["passed"])
    useful = tp + tn + (1 if lc_ok else 0) + (1 if include_meturad and results[-1]["passed"] else 0) - 0.5 * fp
    return {
        "label": label,
        "timestamp": time.time(),
        "summary": {
            "cases_total": n_cases,
            "cases_passed": passed_cases,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "tn": tn,
            "precision": round(tp / max(1, tp + fp), 3),
            "recall": round(tp / max(1, tp + fn), 3),
            "false_positive_rate": round(fp / max(1, fp + tn), 3),
            "no_findings_accuracy": round(tn / max(1, fp + tn), 3),
            "long_context_accuracy": 1.0 if lc_ok else 0.0,
            "schema_valid_rate": round(schema_ok / max(1, n_cases), 3),
            "tool_call_success_rate": round(tool_ok_total / max(1, tool_total), 3),
            "total_latency_s": round(total_lat, 3),
            "median_task_latency_s": round(statistics.median(x["res"].get("metrics", {}).get("latency_sec", 0.0) for x in results), 3),
            "total_tokens": total_tokens,
            "useful_tasks_per_min": round((passed_cases / max(0.001, total_lat)) * 60.0, 2),
            "verified_useful_work_per_compute_s": round(useful / max(0.001, total_lat), 4),
            "peak_vram_mb": peak_vram,
        },
        "cases": [
            {
                "case": x["case"],
                "passed": x["passed"],
                "status": x["res"].get("status"),
                "metrics": x["res"].get("metrics"),
            }
            for x in results
        ],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["engine", "tasks", "full"], default="full")
    ap.add_argument("--label", default="baseline")
    ap.add_argument("--num-ctx", type=int, default=8192)
    ap.add_argument("--num-batch", type=int, default=None)
    ap.add_argument("--num-thread", type=int, default=None)
    ap.add_argument("--samples", type=int, default=6)
    ap.add_argument("--no-cold", action="store_true")
    ap.add_argument("--grouped", action="store_true")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    out: dict[str, Any] = {"label": args.label}
    if args.mode in ("engine", "full"):
        out["engine"] = run_engine_microbench(
            num_ctx=args.num_ctx,
            num_batch=args.num_batch,
            num_thread=args.num_thread,
            samples=args.samples,
            do_cold=not args.no_cold,
        )
    if args.mode in ("tasks", "full"):
        out["tasks"] = run_v4_task_suite(label=args.label, grouped=args.grouped)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({
        "label": args.label,
        "engine_warm_median": out.get("engine", {}).get("warm_median"),
        "engine_cold": out.get("engine", {}).get("cold"),
        "engine_telemetry": out.get("engine", {}).get("telemetry"),
        "tasks_summary": out.get("tasks", {}).get("summary"),
    }, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

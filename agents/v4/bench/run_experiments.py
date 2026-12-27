"""Controlled single-variable inference experiments (interleaved A/B/A)."""
from __future__ import annotations

import json
import statistics
import time
from pathlib import Path
from typing import Any

from run_benchmark import ENDPOINT, MODEL, gpu_telemetry, stream_chat_probe

RESULTS_DIR = Path(__file__).resolve().parent / "results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)


def run_ab_probe(label: str, num_ctx: int = 8192, num_batch: int | None = None, num_thread: int | None = None, samples: int = 6) -> dict[str, Any]:
    # Warm-up 1 call so load_duration doesn't pollute warm medians
    w = stream_chat_probe(f"Warm-{label}-{time.time_ns()}: Say OK.", num_ctx=num_ctx, num_predict=16, num_batch=num_batch, num_thread=num_thread)
    filler = " ".join(f"tok{i}" for i in range(420))
    runs = []
    peak_vram = 0
    for i in range(samples):
        p = f"[EXP_{label}_{i}_{time.time_ns()}]\n{filler}\nGive 4 concise bullets on Python memory safety."
        r = stream_chat_probe(p, num_ctx=num_ctx, num_predict=128, num_batch=num_batch, num_thread=num_thread, seed=200 + i)
        runs.append(r)
        gt = gpu_telemetry()
        peak_vram = max(peak_vram, gt.get("vram_used_mb", 0))
    return {
        "label": label,
        "warmup_load_s": w["load_s"],
        "median_prefill_tok_s": round(statistics.median(x["prefill_tok_s"] for x in runs), 2),
        "median_decode_tok_s": round(statistics.median(x["decode_tok_s"] for x in runs), 2),
        "median_ttft_s": round(statistics.median(x["ttft_s"] for x in runs), 3),
        "median_wall_s": round(statistics.median(x["wall_s"] for x in runs), 3),
        "peak_vram_mb": peak_vram,
    }


def main() -> int:
    log: dict[str, Any] = {"ts": time.time(), "experiments": {}}

    # Exp 1: Context tiers & context-switch reload penalty (4096 vs 8192 vs 16384)
    c_8k_pre = run_ab_probe("ctrl_8k_pre", num_ctx=8192, samples=6)
    e_4k = run_ab_probe("cand_4k", num_ctx=4096, samples=6)
    e_16k = run_ab_probe("cand_16k", num_ctx=16384, samples=6)
    c_8k_post = run_ab_probe("ctrl_8k_post", num_ctx=8192, samples=6)
    log["experiments"]["exp1_context_tiers"] = {
        "ctrl_8k_pre": c_8k_pre,
        "cand_4k": e_4k,
        "cand_16k": e_16k,
        "ctrl_8k_post": c_8k_post,
        "context_switch_reload_s": {
            "8k_to_4k": e_4k["warmup_load_s"],
            "4k_to_16k": e_16k["warmup_load_s"],
            "16k_to_8k": c_8k_post["warmup_load_s"],
        },
    }

    # Exp 2: num_batch (512 vs 1024 control vs 2048) at 8192 ctx
    b_ctrl1 = run_ab_probe("batch_ctrl_1024_a", num_ctx=8192, num_batch=1024, samples=6)
    b_512 = run_ab_probe("batch_512", num_ctx=8192, num_batch=512, samples=6)
    b_2048 = run_ab_probe("batch_2048", num_ctx=8192, num_batch=2048, samples=6)
    b_ctrl2 = run_ab_probe("batch_ctrl_1024_b", num_ctx=8192, num_batch=1024, samples=6)
    log["experiments"]["exp2_num_batch"] = {
        "ctrl_1024_a": b_ctrl1,
        "cand_512": b_512,
        "cand_2048": b_2048,
        "ctrl_1024_b": b_ctrl2,
    }

    # Exp 3: num_thread (4 vs 8 control vs 12) at 8192 ctx
    t_ctrl1 = run_ab_probe("thread_ctrl_8_a", num_ctx=8192, num_thread=8, samples=6)
    t_4 = run_ab_probe("thread_4", num_ctx=8192, num_thread=4, samples=6)
    t_12 = run_ab_probe("thread_12", num_ctx=8192, num_thread=12, samples=6)
    t_ctrl2 = run_ab_probe("thread_ctrl_8_b", num_ctx=8192, num_thread=8, samples=6)
    log["experiments"]["exp3_num_thread"] = {
        "ctrl_8_a": t_ctrl1,
        "cand_4": t_4,
        "cand_12": t_12,
        "ctrl_8_b": t_ctrl2,
    }

    # Exp 4: Controlled thinking=false vs thinking=true on a subtle Python bug
    bug_prompt = (
        "Analyze this Python function. Does it have a verifiable runtime/state bug? Answer JSON {\"has_bug\": bool, \"reason\": str}.\n"
        "def append_reading(val: float, buf: list[float] = []) -> list[float]:\n"
        "    buf.append(val)\n"
        "    return buf\n"
    )
    th_off = stream_chat_probe(bug_prompt, num_ctx=8192, num_predict=256, think=False, seed=42)
    th_on = stream_chat_probe(bug_prompt, num_ctx=8192, num_predict=512, think=True, seed=42)
    log["experiments"]["exp4_thinking_tradeoff"] = {"think_false": th_off, "think_true": th_on}

    out_path = RESULTS_DIR / "experiments_engine.json"
    out_path.write_text(json.dumps(log, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(log, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

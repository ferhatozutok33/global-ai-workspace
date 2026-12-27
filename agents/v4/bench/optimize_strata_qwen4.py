"""Controlled Strata Qwen4-35B-A3B Compact parameter optimization & median measurement."""
from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

V4_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(V4_ROOT))

from core.resources import get_gpu_status, get_ram_status  # noqa: E402

STRATA_CMD = Path(os.environ["LOCALAPPDATA"]) / "Strata" / "terminal" / "current" / "bin" / "strata.cmd"
ENGINE_LOG = Path(os.environ["LOCALAPPDATA"]) / "Strata" / "launch"
OUT_PATH = V4_ROOT / "bench" / "results" / "v4_6_strata_opt.json"

BENCH_PROMPT = (
    "Explain in 4 concise bullet points how state-feedback pole placement k1 and k2 "
    "are computed for a second-order plant G(s)=1/(s*(s+2)) with desired poles s=-3+/-4j."
)


def _disk_read_bytes() -> int:
    try:
        import psutil  # type: ignore
        io = psutil.disk_io_counters()
        return int(io.read_bytes) if io else 0
    except Exception:
        return 0


def _stop_strata() -> None:
    subprocess.run([str(STRATA_CMD), "launch", "--stop"], capture_output=True, text=True, timeout=30)
    time.sleep(2.0)


def _start_strata_wmi(args: list[str]) -> bool:
    arg_str = " ".join(args)
    ps_cmd = (
        f'$cmd = \'cmd.exe /c ""{STRATA_CMD}" launch {arg_str} --vision off --parallel 1 --ple q4 --tune skip --access local --port 8080 --no-tui --yes"\'; '
        '$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd }; '
        'if ($r.ReturnValue -ne 0) { exit 1 }'
    )
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, text=True, timeout=20)
    if res.returncode != 0:
        return False
    deadline = time.monotonic() + 90.0
    while time.monotonic() < deadline:
        time.sleep(2.0)
        try:
            with urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=2) as resp:
                h = json.loads(resp.read().decode("utf-8"))
                if h.get("loaded"):
                    return True
        except Exception:
            continue
    return False


def _stream_probe(prompt: str, think: bool = False, max_tokens: int = 160) -> dict[str, Any]:
    body = {
        "model": "qwen4-35b-a3b-compact",
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "stream": True,
        "stream_options": {"include_usage": True},
        "chat_template_kwargs": {"enable_thinking": bool(think)},
    }
    req = urllib.request.Request(
        "http://127.0.0.1:8080/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.monotonic()
    ttft: float | None = None
    chunks_text: list[str] = []
    usage: dict[str, Any] = {}
    timings: dict[str, Any] = {}
    finish_reason = None

    with urllib.request.urlopen(req, timeout=180) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="ignore").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            obj = json.loads(payload)
            if obj.get("usage"):
                usage = obj["usage"]
            if obj.get("timings"):
                timings = obj["timings"]
            ch = (obj.get("choices") or [{}])[0]
            if ch.get("finish_reason"):
                finish_reason = ch["finish_reason"]
            delta = ch.get("delta") or {}
            tok_txt = delta.get("content") or delta.get("reasoning_content") or ""
            if tok_txt:
                if ttft is None:
                    ttft = round(time.monotonic() - t0, 3)
                chunks_text.append(tok_txt)

    wall = round(time.monotonic() - t0, 3)
    text = "".join(chunks_text)
    return {
        "latency_sec": wall,
        "ttft_sec": ttft or wall,
        "finish_reason": finish_reason or "stop",
        "prompt_tokens": int(usage.get("prompt_tokens") or timings.get("prompt_n") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or timings.get("predicted_n") or 0),
        "reasoning_tokens": int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0),
        "prefill_tok_s": timings.get("prompt_per_second"),
        "decode_tok_s": timings.get("predicted_per_second"),
        "draft_n": timings.get("draft_n", 0),
        "draft_accepted": timings.get("draft_n_accepted", 0),
        "has_k1_25": bool(re.search(r"\b25\b", text)),
        "has_k2_4": bool(re.search(r"\b4\b", text)),
        "chars": len(text),
    }


def _parse_engine_placement(ctx_label: str) -> dict[str, Any]:
    log_path = ENGINE_LOG / f"compact-{ctx_label}.engine.log"
    if not log_path.exists():
        return {}
    txt = log_path.read_text(encoding="utf-8", errors="ignore")
    out: dict[str, Any] = {}
    for line in txt.splitlines():
        if "experts:" in line and "VRAM" in line:
            out["placement"] = line.strip()
        if "SSD tier:" in line:
            out["ssd_tier_last"] = line.strip()
        if "MTP:" in line:
            out["mtp_mem"] = line.strip()
    return out


def main() -> int:
    configs = [
        {"name": "A_baseline_4k_mtp_on", "ctx": "4k", "args": ["--family", "qwen4-35b-a3b", "--model", "compact", "--context", "4k", "--mtp", "on", "--kv", "int8", "--set", "ram-reserve-mib=12000"]},
        {"name": "B_4k_mtp_off", "ctx": "4k", "args": ["--family", "qwen4-35b-a3b", "--model", "compact", "--context", "4k", "--mtp", "off", "--kv", "int8", "--set", "ram-reserve-mib=12000"]},
        {"name": "C_4k_mtp_off_vram896", "ctx": "4k", "args": ["--family", "qwen4-35b-a3b", "--model", "compact", "--context", "4k", "--mtp", "off", "--kv", "int8", "--set", "vram-reserve-mib=896", "--set", "ram-reserve-mib=12000"]},
        {"name": "D_4k_mtp_off_vram896_ram10500", "ctx": "4k", "args": ["--family", "qwen4-35b-a3b", "--model", "compact", "--context", "4k", "--mtp", "off", "--kv", "int8", "--set", "vram-reserve-mib=896", "--set", "ram-reserve-mib=10500"]},
        {"name": "E_2k_q4kv_mtp_off_vram896_ram10500", "ctx": "2k", "args": ["--family", "qwen4-35b-a3b", "--model", "compact", "--context", "2k", "--mtp", "off", "--kv", "q4_0", "--set", "vram-reserve-mib=896", "--set", "ram-reserve-mib=10500"]},
        {"name": "F_4k_mtp_on_vram896_ram10500", "ctx": "4k", "args": ["--family", "qwen4-35b-a3b", "--model", "compact", "--context", "4k", "--mtp", "on", "--kv", "int8", "--set", "vram-reserve-mib=896", "--set", "ram-reserve-mib=10500"]},
    ]

    all_results: list[dict[str, Any]] = []
    for cfg in configs:
        _stop_strata()
        gpu_pre = get_gpu_status()
        ram_pre = get_ram_status()
        if gpu_pre.get("available") and int(gpu_pre.get("temp_c", 0)) >= 78:
            print(f"STOPPING: GPU temp {gpu_pre.get('temp_c')}C too high")
            break
        if int(ram_pre.get("avail_mb", 0)) < 2500:
            print(f"SKIPPING {cfg['name']}: free RAM {ram_pre.get('avail_mb')} MB < 2500 MB")
            all_results.append({"name": cfg["name"], "status": "SKIPPED_LOW_RAM", "ram_pre": ram_pre})
            continue

        started = _start_strata_wmi(cfg["args"])
        if not started:
            print(f"FAILED TO START {cfg['name']}")
            all_results.append({"name": cfg["name"], "status": "START_FAILED", "engine": _parse_engine_placement(cfg["ctx"])})
            continue

        # 1 warmup + 3 measured runs
        runs: list[dict[str, Any]] = []
        vram_peaks: list[int] = []
        ram_mins: list[int] = []
        temps: list[int] = []
        disk0 = _disk_read_bytes()
        try:
            _stream_probe("Say OK.", think=False, max_tokens=16)  # warmup
            for _i in range(3):
                r = _stream_probe(BENCH_PROMPT, think=False, max_tokens=160)
                g = get_gpu_status()
                rm = get_ram_status()
                vram_used = (g.get("total_vram_mb", 0) - g.get("free_vram_mb", 0)) if g.get("available") else 0
                vram_peaks.append(vram_used)
                ram_mins.append(int(rm.get("avail_mb", 0)))
                temps.append(int(g.get("temp_c", 0)))
                runs.append(r)
                if int(rm.get("avail_mb", 0)) < 1200 or int(g.get("temp_c", 0)) >= 80:
                    break
        except Exception as exc:
            all_results.append({"name": cfg["name"], "status": f"ERROR:{exc}"})
            _stop_strata()
            continue

        ssd_mb = round(max(0, _disk_read_bytes() - disk0) / (1024 * 1024), 2)
        eng = _parse_engine_placement(cfg["ctx"])
        decs = [x["decode_tok_s"] for x in runs if isinstance(x.get("decode_tok_s"), (int, float))]
        prefs = [x["prefill_tok_s"] for x in runs if isinstance(x.get("prefill_tok_s"), (int, float))]
        ttfts = [x["ttft_sec"] for x in runs]
        lats = [x["latency_sec"] for x in runs]
        draft_tot = sum(int(x.get("draft_n") or 0) for x in runs)
        draft_acc = sum(int(x.get("draft_accepted") or 0) for x in runs)
        rec = {
            "name": cfg["name"],
            "status": "OK",
            "median_decode_tok_s": round(statistics.median(decs), 2) if decs else None,
            "median_prefill_tok_s": round(statistics.median(prefs), 2) if prefs else None,
            "median_ttft_sec": round(statistics.median(ttfts), 3) if ttfts else None,
            "median_latency_sec": round(statistics.median(lats), 3) if lats else None,
            "accuracy_hits": sum(1 for x in runs if x["has_k1_25"] and x["has_k2_4"]),
            "runs_count": len(runs),
            "peak_vram_mb": max(vram_peaks) if vram_peaks else None,
            "min_ram_avail_mb": min(ram_mins) if ram_mins else None,
            "max_gpu_temp_c": max(temps) if temps else None,
            "ssd_read_mb": ssd_mb,
            "mtp_accept_rate": round(draft_acc / draft_tot, 3) if draft_tot > 0 else None,
            "engine": eng,
            "runs": runs,
        }
        all_results.append(rec)
        print(
            f"{cfg['name']:36s} | dec_med={rec['median_decode_tok_s']} tok/s | "
            f"pref_med={rec['median_prefill_tok_s']} | ttft={rec['median_ttft_sec']}s | "
            f"lat={rec['median_latency_sec']}s | vram={rec['peak_vram_mb']}MB | "
            f"ram_min={rec['min_ram_avail_mb']}MB | temp={rec['max_gpu_temp_c']}C | "
            f"mtp_acc={rec['mtp_accept_rate']}",
            flush=True,
        )

    _stop_strata()
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps({"results": all_results}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("SAVED:", OUT_PATH)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

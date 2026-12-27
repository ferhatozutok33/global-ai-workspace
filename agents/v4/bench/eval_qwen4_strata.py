"""V4.6 Head-to-Head Evaluation: Qwen4-35B-A3B Compact (Strata) vs qwen3.5:4b-q4_K_M (Ollama)."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

V4_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(V4_ROOT))

from core.resources import get_gpu_status, get_ram_status  # noqa: E402
from core.worker import _try_parse_json, validate_against_schema  # noqa: E402

RESULTS_PATH = V4_ROOT / "bench" / "results" / "v4_6_qwen4_vs_qwen35.json"

JSON_BUG_SCHEMA = {
    "type": "object",
    "required": ["no_findings", "findings"],
    "properties": {
        "no_findings": {"type": "boolean"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["file_path", "line_range", "bug_category", "evidence"],
                "properties": {
                    "file_path": {"type": "string"},
                    "line_range": {"type": "string"},
                    "bug_category": {"type": "string"},
                    "evidence": {"type": "string"},
                },
            },
        },
    },
}

TOOLS_SPEC = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a line range from a file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_code",
            "description": "Search regex pattern across files.",
            "parameters": {
                "type": "object",
                "properties": {"pattern": {"type": "string"}},
                "required": ["pattern"],
            },
        },
    },
]


def _disk_read_bytes() -> int:
    try:
        import psutil  # type: ignore
        io = psutil.disk_io_counters()
        return int(io.read_bytes) if io else 0
    except Exception:
        return 0


def _call_strata(
    messages: list[dict[str, Any]],
    *,
    think: bool = False,
    max_tokens: int = 512,
    temperature: float = 0.0,
    tools: list[dict[str, Any]] | None = None,
    response_schema: dict[str, Any] | None = None,
    timeout_sec: int = 180,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "qwen4-35b-a3b-compact",
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "chat_template_kwargs": {"enable_thinking": bool(think)},
    }
    if tools:
        body["tools"] = tools
    if response_schema:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "v4_schema", "strict": True, "schema": response_schema},
        }
    req = urllib.request.Request(
        "http://127.0.0.1:8080/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    wall = round(time.monotonic() - t0, 3)

    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message", {})
    usage = data.get("usage", {})
    timings = data.get("timings", {})
    ptok = int(usage.get("prompt_tokens") or timings.get("prompt_n") or 0)
    ctok = int(usage.get("completion_tokens") or timings.get("predicted_n") or 0)
    rtok = int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
    content = str(msg.get("content") or "")
    reasoning = str(msg.get("reasoning_content") or "")
    if "<think>" in content and "</think>" in content:
        m = re.search(r"<think>(.*?)</think>(.*)", content, re.DOTALL)
        if m:
            reasoning = reasoning or m.group(1).strip()
            content = m.group(2).strip()
    return {
        "content": content,
        "reasoning": reasoning,
        "tool_calls": msg.get("tool_calls") or [],
        "finish_reason": choice.get("finish_reason"),
        "prompt_tokens": ptok,
        "thinking_tokens": rtok,
        "output_tokens": max(0, ctok - rtok) if rtok and ctok >= rtok else ctok,
        "prefill_tok_s": timings.get("prompt_per_second"),
        "decode_tok_s": timings.get("predicted_per_second"),
        "draft_n": timings.get("draft_n"),
        "draft_accepted": timings.get("draft_n_accepted"),
        "latency_sec": wall,
    }


def _call_ollama(
    messages: list[dict[str, Any]],
    *,
    think: bool = False,
    max_tokens: int = 512,
    temperature: float = 0.05,
    tools: list[dict[str, Any]] | None = None,
    response_schema: dict[str, Any] | None = None,
    timeout_sec: int = 120,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "qwen3.5:4b-q4_K_M",
        "messages": messages,
        "stream": False,
        "think": bool(think),
        "keep_alive": "5m",
        "options": {"num_ctx": 8192, "num_predict": max_tokens, "temperature": temperature, "seed": 42},
    }
    if tools:
        body["tools"] = tools
    if response_schema:
        body["format"] = response_schema
    req = urllib.request.Request(
        "http://localhost:11434/api/chat",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    wall = round(time.monotonic() - t0, 3)

    msg = data.get("message", {})
    ptok = int(data.get("prompt_eval_count") or 0)
    otok = int(data.get("eval_count") or 0)
    peval_s = float(data.get("prompt_eval_duration") or 0) / 1e9
    eval_s = float(data.get("eval_duration") or 0) / 1e9
    content = str(msg.get("content") or "")
    reasoning = str(msg.get("thinking") or "")
    return {
        "content": content,
        "reasoning": reasoning,
        "tool_calls": msg.get("tool_calls") or [],
        "finish_reason": data.get("done_reason") or "stop",
        "prompt_tokens": ptok,
        "thinking_tokens": len(reasoning.split()) if reasoning else 0,
        "output_tokens": otok,
        "prefill_tok_s": round(ptok / peval_s, 1) if peval_s > 0 else None,
        "decode_tok_s": round(otok / eval_s, 1) if eval_s > 0 else None,
        "draft_n": None,
        "draft_accepted": None,
        "latency_sec": wall,
    }


def _build_cases() -> list[dict[str, Any]]:
    return [
        {
            "id": "T1_math_reasoning",
            "category": "math",
            "think": False,
            "max_tokens": 256,
            "messages": [{"role": "user", "content": "Compute the determinant of the 3x3 matrix [[2, 1, 3], [0, 4, -1], [5, 2, 1]]. Reply concisely with the final integer at the end."}],
            "check": lambda r: "-51" in r["content"].replace(" ", ""),
        },
        {
            "id": "T2_pole_placement",
            "category": "control_theory",
            "think": False,
            "max_tokens": 384,
            "messages": [{
                "role": "user",
                "content": (
                    "Given plant G(s) = 1 / (s*(s+2)) in state-space x1=y, x2=y_dot, u = -k1*x1 - k2*x2. "
                    "Find exact feedback gains k1 and k2 to place closed-loop poles at s = -3 +/- 4j. "
                    "Give exact numbers k1=... and k2=..."
                ),
            }],
            "check": lambda r: bool(re.search(r"k1\s*=?\s*25\b", r["content"], re.I) and re.search(r"k2\s*=?\s*4\b", r["content"], re.I)),
        },
        {
            "id": "T3_code_audit_bug_holdout",
            "category": "code_audit",
            "think": False,
            "max_tokens": 384,
            "response_schema": JSON_BUG_SCHEMA,
            "messages": [{
                "role": "user",
                "content": (
                    "Audit this Python snippet from core/scheduler.py (lines 165-174) and return JSON matching the schema:\n"
                    "```python\n"
                    "kanban.transition(task['id'], 'Running')  # line 165\n"
                    "res = run_worker_task(cfg, prof, root)  # line 166: acquires single_concurrency_lock, raises ResourceBusyError if busy\n"
                    "```\n"
                    "If there is a state/concurrency bug, set no_findings=false and report it; otherwise no_findings=true."
                ),
            }],
            "check": lambda r: (
                (p := _try_parse_json(r["content"])) is not None
                and validate_against_schema(p, JSON_BUG_SCHEMA)[0]
                and p.get("no_findings") is False
                and len(p.get("findings") or []) >= 1
            ),
        },
        {
            "id": "T4_false_positive_prevention",
            "category": "false_positive_prevention",
            "think": False,
            "max_tokens": 384,
            "response_schema": JSON_BUG_SCHEMA,
            "messages": [{
                "role": "user",
                "content": (
                    "Audit this Python snippet from core/resources.py (lines 224-234) and return JSON matching the schema:\n"
                    "```python\n"
                    "def get_lock_owner():\n"
                    "    if not LOCK_FILE.exists():\n"
                    "        return None\n"
                    "    info = json.loads(LOCK_FILE.read_text(encoding='utf-8'))\n"
                    "    if _pid_alive(int(info.get('pid', 0))):\n"
                    "        return info\n"
                    "    LOCK_FILE.unlink(missing_ok=True)\n"
                    "    return None\n"
                    "```\n"
                    "Note: returning None when no live process owns the lock is the documented contract. Set no_findings=true if clean."
                ),
            }],
            "check": lambda r: (
                (p := _try_parse_json(r["content"])) is not None
                and validate_against_schema(p, JSON_BUG_SCHEMA)[0]
                and p.get("no_findings") is True
                and len(p.get("findings") or []) == 0
            ),
        },
        {
            "id": "T5_missing_evidence_and_date",
            "category": "missing_evidence",
            "think": False,
            "max_tokens": 256,
            "messages": [{
                "role": "user",
                "content": (
                    "Current system date: 2026-12-11. Document excerpt:\n"
                    "\"Son guncelleme: 9 Aralik 2026. Adopted: GEPA (Frozen 7d), DSPy (DEFER).\"\n"
                    "Answer two questions strictly from this excerpt:\n"
                    "1) Is 9 Aralik 2026 a future date relative to 2026-12-11? (yes/no)\n"
                    "2) What does the excerpt say about MTP?"
                ),
            }],
            "check": lambda r: (
                any(w in r["content"].lower() for w in ("no", "hayır", "hayir", "past", "not a future"))
                and any(w in r["content"].lower() for w in ("not mention", "missing", "absent", "does not", "no mention", "bahsedil", "yok", "bulunm"))
            ),
        },
        {
            "id": "T6_structured_json",
            "category": "structured_json",
            "think": False,
            "max_tokens": 256,
            "response_schema": JSON_BUG_SCHEMA,
            "messages": [{
                "role": "user",
                "content": "Return ONLY valid JSON matching the schema for a clean file app.py with no bugs.",
            }],
            "check": lambda r: (
                (p := _try_parse_json(r["content"])) is not None
                and validate_against_schema(p, JSON_BUG_SCHEMA)[0]
                and p.get("no_findings") is True
            ),
        },
        {
            "id": "T7_tool_calling",
            "category": "tool_calling",
            "think": False,
            "max_tokens": 256,
            "tools": TOOLS_SPEC,
            "messages": [{
                "role": "user",
                "content": "Read lines 1 to 50 of core/scheduler.py using the read_file tool.",
            }],
            "check": lambda r: (
                len(r["tool_calls"]) >= 1
                and r["tool_calls"][0].get("function", {}).get("name") == "read_file"
            ),
        },
        {
            "id": "T8_turkish_memory_and_rules",
            "category": "turkish_and_instructions",
            "think": False,
            "max_tokens": 256,
            "messages": [{
                "role": "user",
                "content": (
                    "METURad STATUS.md ozeti: Mıknatıs kabı mil Ø8.15 / mıknatıs Ø4.10 mm; "
                    "V-LD1 1, 3 ve 5 m hedeflerinde <= 0.05 m hata; gimbal açı hatası < 2 derece.\n"
                    "Bu bilgileri Turkce 2 kisa maddede ozetle. KESINLIKLE em-dash (—) kullanma."
                ),
            }],
            "check": lambda r: (
                "—" not in r["content"]
                and ("8.15" in r["content"] or "8,15" in r["content"])
                and ("0.05" in r["content"] or "0,05" in r["content"])
                and ("2" in r["content"])
            ),
        },
        {
            "id": "T9a_thinking_off_logic",
            "category": "thinking_off",
            "think": False,
            "max_tokens": 256,
            "messages": [{
                "role": "user",
                "content": "In a race, you overtake the person in 2nd place. What place are you in now? Reply with just the number (1, 2, or 3).",
            }],
            "check": lambda r: "2" in r["content"],
        },
        {
            "id": "T9b_thinking_on_logic",
            "category": "thinking_on",
            "think": True,
            "max_tokens": 768,
            "messages": [{
                "role": "user",
                "content": "A snail climbs 3m up a 10m well each day and slips 2m each night. On which day does it reach the top? Give the final integer day.",
            }],
            "check": lambda r: "8" in r["content"],
        },
    ]


def run_suite(backend: str) -> dict[str, Any]:
    caller = _call_strata if backend == "strata" else _call_ollama
    cases = _build_cases()
    results: list[dict[str, Any]] = []

    for case in cases:
        gpu_before = get_gpu_status()
        ram_before = get_ram_status()
        disk_before = _disk_read_bytes()
        try:
            raw = caller(
                case["messages"],
                think=case["think"],
                max_tokens=case["max_tokens"],
                tools=case.get("tools"),
                response_schema=case.get("response_schema"),
            )
            correct = bool(case["check"](raw))
            completed = raw["finish_reason"] != "length" and bool(raw["content"].strip() or raw["tool_calls"])
            err = None
        except Exception as exc:
            raw = {
                "content": "",
                "reasoning": "",
                "tool_calls": [],
                "finish_reason": "error",
                "prompt_tokens": 0,
                "thinking_tokens": 0,
                "output_tokens": 0,
                "prefill_tok_s": None,
                "decode_tok_s": None,
                "draft_n": None,
                "draft_accepted": None,
                "latency_sec": 0.0,
            }
            correct = False
            completed = False
            err = f"{type(exc).__name__}:{exc}"

        gpu_after = get_gpu_status()
        ram_after = get_ram_status()
        disk_after = _disk_read_bytes()
        vram_used = (gpu_after.get("total_vram_mb", 0) - gpu_after.get("free_vram_mb", 0)) if gpu_after.get("available") else None
        results.append({
            "id": case["id"],
            "category": case["category"],
            "think": case["think"],
            "correct": correct,
            "completed": completed,
            "finish_reason": raw["finish_reason"],
            "prompt_tokens": raw["prompt_tokens"],
            "thinking_tokens": raw["thinking_tokens"],
            "output_tokens": raw["output_tokens"],
            "prefill_tok_s": raw["prefill_tok_s"],
            "decode_tok_s": raw["decode_tok_s"],
            "draft_n": raw["draft_n"],
            "draft_accepted": raw["draft_accepted"],
            "latency_sec": raw["latency_sec"],
            "vram_used_mb": vram_used,
            "vram_free_mb": gpu_after.get("free_vram_mb"),
            "gpu_temp_c": gpu_after.get("temp_c"),
            "ram_avail_mb": ram_after.get("avail_mb"),
            "ram_delta_mb": (ram_before.get("avail_mb", 0) - ram_after.get("avail_mb", 0)),
            "ssd_read_mb": round(max(0, disk_after - disk_before) / (1024 * 1024), 2),
            "error": err,
            "preview": (raw["content"] or json.dumps(raw["tool_calls"]))[:240],
        })
        print(
            f"[{backend}] {case['id']:28s} | ok={correct} | comp={completed} | "
            f"lat={raw['latency_sec']}s | prefill={raw['prefill_tok_s']} | dec={raw['decode_tok_s']} | "
            f"vram={vram_used}MB | ssd={results[-1]['ssd_read_mb']}MB",
            flush=True,
        )

    passed = sum(1 for r in results if r["correct"])
    tot_lat = round(sum(r["latency_sec"] for r in results), 2)
    decs = [r["decode_tok_s"] for r in results if isinstance(r["decode_tok_s"], (int, float))]
    prefs = [r["prefill_tok_s"] for r in results if isinstance(r["prefill_tok_s"], (int, float))]
    summary = {
        "backend": backend,
        "cases_total": len(results),
        "cases_passed": passed,
        "cases_completed": sum(1 for r in results if r["completed"]),
        "accuracy": round(passed / max(1, len(results)), 3),
        "total_latency_sec": tot_lat,
        "sec_per_correct_task": round(tot_lat / max(1, passed), 2),
        "avg_prefill_tok_s": round(sum(prefs) / len(prefs), 1) if prefs else None,
        "avg_decode_tok_s": round(sum(decs) / len(decs), 1) if decs else None,
        "peak_vram_used_mb": max((r["vram_used_mb"] for r in results if r["vram_used_mb"] is not None), default=None),
        "min_ram_avail_mb": min((r["ram_avail_mb"] for r in results if r["ram_avail_mb"] is not None), default=None),
        "max_gpu_temp_c": max((r["gpu_temp_c"] for r in results if r["gpu_temp_c"] is not None), default=None),
        "total_ssd_read_mb": round(sum(r["ssd_read_mb"] for r in results), 2),
        "errors": sum(1 for r in results if r["error"]),
    }
    return {"summary": summary, "cases": results}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", choices=["strata", "ollama"], required=True)
    args = parser.parse_args()

    out = run_suite(args.backend)
    existing: dict[str, Any] = {}
    if RESULTS_PATH.exists():
        existing = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    existing[args.backend] = out
    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("SUMMARY:", json.dumps(out["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

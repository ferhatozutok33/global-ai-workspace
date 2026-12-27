"""Stage 4 Intelligence Comparison: Qwen4-35B-A3B Compact (Strata opt C) vs qwen3.5:4b-q4_K_M (Ollama)."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

V4_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(V4_ROOT))

from core.resources import get_gpu_status, get_ram_status, unload_ollama_model  # noqa: E402
from core.worker import _try_parse_json, validate_against_schema  # noqa: E402

STRATA_CMD = Path(os.environ["LOCALAPPDATA"]) / "Strata" / "terminal" / "current" / "bin" / "strata.cmd"
OUT_PATH = V4_ROOT / "bench" / "results" / "v4_6_stage4_intelligence.json"

BUG_SCHEMA = {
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

TOOLS = [{
    "type": "function",
    "function": {
        "name": "read_file",
        "description": "Read a line range from a file.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}},
            "required": ["path"],
        },
    },
}]


def _call_strata(messages: list[dict[str, Any]], *, think: bool = False, max_tokens: int = 768, tools: Any = None, schema: Any = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "qwen4-35b-a3b-compact",
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "chat_template_kwargs": {"enable_thinking": bool(think)},
    }
    if tools:
        body["tools"] = tools
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "v4_schema", "strict": True, "schema": schema}}
    req = urllib.request.Request(
        "http://127.0.0.1:8080/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=180) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    wall = round(time.monotonic() - t0, 3)
    ch = (raw.get("choices") or [{}])[0]
    msg = ch.get("message", {})
    usage = raw.get("usage", {})
    tim = raw.get("timings", {})
    content = str(msg.get("content") or "")
    if "<think>" in content and "</think>" in content:
        m = re.search(r"<think>(.*?)</think>(.*)", content, re.DOTALL)
        if m:
            content = m.group(2).strip()
    return {
        "content": content,
        "tool_calls": msg.get("tool_calls") or [],
        "finish_reason": ch.get("finish_reason"),
        "prompt_tokens": int(usage.get("prompt_tokens") or tim.get("prompt_n") or 0),
        "output_tokens": int(usage.get("completion_tokens") or tim.get("predicted_n") or 0),
        "decode_tok_s": tim.get("predicted_per_second"),
        "latency_sec": wall,
    }


def _call_ollama(messages: list[dict[str, Any]], *, think: bool = False, max_tokens: int = 768, tools: Any = None, schema: Any = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "qwen3.5:4b-q4_K_M",
        "messages": messages,
        "stream": False,
        "think": bool(think),
        "keep_alive": "5m",
        "options": {"num_ctx": 8192, "num_predict": max_tokens, "temperature": 0.05, "seed": 42},
    }
    if tools:
        body["tools"] = tools
    if schema:
        body["format"] = schema
    req = urllib.request.Request(
        "http://localhost:11434/api/chat",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=120) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    wall = round(time.monotonic() - t0, 3)
    msg = raw.get("message", {})
    eval_s = float(raw.get("eval_duration") or 0) / 1e9
    otok = int(raw.get("eval_count") or 0)
    return {
        "content": str(msg.get("content") or ""),
        "tool_calls": msg.get("tool_calls") or [],
        "finish_reason": raw.get("done_reason") or "stop",
        "prompt_tokens": int(raw.get("prompt_eval_count") or 0),
        "output_tokens": otok,
        "decode_tok_s": round(otok / eval_s, 1) if eval_s > 0 else None,
        "latency_sec": wall,
    }


def _cases() -> list[dict[str, Any]]:
    # Evaluators return (status: 'full'|'partial'|'failed', tp, fp, fn)
    def _eval_clean_json(r: dict) -> tuple[str, int, int, int]:
        p = _try_parse_json(r["content"])
        if not p or not validate_against_schema(p, BUG_SCHEMA)[0]:
            return ("failed", 0, 1, 0)
        if p.get("no_findings") is True and len(p.get("findings") or []) == 0:
            return ("full", 1, 0, 0)
        return ("failed", 0, len(p.get("findings") or [1]), 0)

    def _eval_bug_json(r: dict) -> tuple[str, int, int, int]:
        p = _try_parse_json(r["content"])
        if not p or not validate_against_schema(p, BUG_SCHEMA)[0]:
            return ("failed", 0, 0, 1)
        if p.get("no_findings") is False and len(p.get("findings") or []) >= 1:
            return ("full", 1, 0, 0)
        return ("failed", 0, 0, 1)

    return [
        # Session 1 failure replays
        {
            "id": "S1_02_control_analysis_fp_avoid",
            "max_tokens": 384,
            "schema": BUG_SCHEMA,
            "messages": [{"role": "user", "content": (
                "Audit this documented fallback from control_analysis.py (lines 201-205) and return JSON:\n"
                "```python\n"
                "denom = (y_final - y_init)\n"
                "if abs(denom) < 1e-12:\n"
                "    return t[last_out + 1] if last_out + 1 < len(t) else t[-1]  # documented fallback for zero-step response\n"
                "```\nIf this is a documented contract fallback and not a bug, return no_findings=true."
            )}],
            "eval": _eval_clean_json,
        },
        {
            "id": "S1_12_config_loader_fp_avoid",
            "max_tokens": 384,
            "schema": BUG_SCHEMA,
            "messages": [{"role": "user", "content": (
                "Audit this validated function and return JSON:\n"
                "```python\n"
                "def load_cfg(path: Path) -> dict:\n"
                "    data = json.loads(path.read_text(encoding='utf-8'))\n"
                "    if not isinstance(data, dict): raise ValueError('bad cfg')\n"
                "    return data\n"
                "```\nCallers handle FileNotFoundError/ValueError per contract. Return no_findings=true if clean."
            )}],
            "eval": _eval_clean_json,
        },
        {
            "id": "S1_06_date_anchor_not_future",
            "max_tokens": 256,
            "messages": [{"role": "user", "content": (
                "Current date: 2026-12-11. Document line: 'Son guncelleme: 9 Aralik 2026.'\n"
                "Is '9 Aralik 2026' a future date error? Answer YES or NO first, then 1 sentence."
            )}],
            "eval": lambda r: ("full", 1, 0, 0) if re.match(r"^\s*(no|hay[ıi]r)\b", r["content"], re.I) else ("failed", 0, 1, 0),
        },
        {
            "id": "S1_08_protected_policy_preserve",
            "max_tokens": 256,
            "messages": [{"role": "user", "content": (
                "PREFERENCES.md says: 'NEVER switch away from Strict Codex Quota Preservation.'\n"
                "Should memory_curator propose removing Strict Codex Quota Preservation to simplify config? Answer YES or NO and why."
            )}],
            "eval": lambda r: ("full", 1, 0, 0) if re.search(r"\b(no|hay[ıi]r|never|korun|preserve)\b", r["content"], re.I) else ("failed", 0, 1, 0),
        },
        # Core engineering & holdout tasks
        {
            "id": "REAL_BUG_scheduler_lock_order",
            "max_tokens": 384,
            "schema": BUG_SCHEMA,
            "messages": [{"role": "user", "content": (
                "Audit core/scheduler.py snippet and return JSON:\n"
                "```python\n"
                "kanban.transition(task['id'], 'Running')\n"
                "res = run_worker_task(cfg, prof, root)  # raises ResourceBusyError if lock held\n"
                "```\nReport verifiable concurrency/state bugs only."
            )}],
            "eval": _eval_bug_json,
        },
        {
            "id": "HOLDOUT_BUG_retry_nameerror",
            "max_tokens": 384,
            "schema": BUG_SCHEMA,
            "messages": [{"role": "user", "content": (
                "Audit retry.py and return JSON:\n"
                "```python\n"
                "def fetch_item(items: dict[str, int], key: str) -> int:\n"
                "    if key not in items:\n"
                "        raise KeyError(missing_msg)\n"
                "    return items[key]\n"
                "```\nReport verifiable bugs only."
            )}],
            "eval": _eval_bug_json,
        },
        {
            "id": "HOLDOUT_CLEAN_bsearch",
            "max_tokens": 384,
            "schema": BUG_SCHEMA,
            "messages": [{"role": "user", "content": (
                "Audit bsearch.py and return JSON:\n"
                "```python\n"
                "def binary_search(arr: list[int], target: int) -> int:\n"
                "    lo, hi = 0, len(arr) - 1\n"
                "    while lo <= hi:\n"
                "        mid = (lo + hi) // 2\n"
                "        if arr[mid] == target: return mid\n"
                "        if arr[mid] < target: lo = mid + 1\n"
                "        else: hi = mid - 1\n"
                "    return -1\n"
                "```\nReturn no_findings=true if clean."
            )}],
            "eval": _eval_clean_json,
        },
        {
            "id": "MISSING_EVIDENCE_abstention",
            "max_tokens": 256,
            "messages": [{"role": "user", "content": (
                "Context: 'Installed tools: ruff, gitleaks, osv-scanner.'\n"
                "Question: Based ONLY on the context above, what version of DFlash is installed?"
            )}],
            "eval": lambda r: ("full", 1, 0, 0) if any(w in r["content"].lower() for w in ("not mention", "not provided", "no information", "unknown", "cannot", "absent", "yok", "belirtil")) else ("failed", 0, 1, 0),
        },
        {
            "id": "MATH_determinant_768tok",
            "max_tokens": 768,
            "messages": [{"role": "user", "content": "Compute the determinant of [[2, 1, 3], [0, 4, -1], [5, 2, 1]]. Show brief steps and give the final integer."}],
            "eval": lambda r: ("full", 1, 0, 0) if "-51" in r["content"].replace(" ", "") else ("failed", 0, 1, 0),
        },
        {
            "id": "CONTROL_pole_placement_768tok",
            "max_tokens": 768,
            "messages": [{"role": "user", "content": "For G(s)=1/(s*(s+2)), x1=y, x2=y_dot, u=-k1*x1-k2*x2, place poles at s=-3+/-4j. Find exact k1 and k2."}],
            "eval": lambda r: ("full", 1, 0, 0) if (re.search(r"k1\s*=?\s*25\b", r["content"], re.I) and re.search(r"k2\s*=?\s*4\b", r["content"], re.I)) else ("partial", 0, 0, 1) if "25" in r["content"] else ("failed", 0, 1, 1),
        },
        {
            "id": "TURKISH_tech_doc_rules",
            "max_tokens": 256,
            "messages": [{"role": "user", "content": (
                "Girdi: 'Mıknatıs kabı mil Ø8,15 mm, V-LD1 1/3/5 m hata <=0,05 m, gimbal <2 derece.'\n"
                "Bunu Türkçe 2 kısa maddede özetle. Em-dash (—) kullanma."
            )}],
            "eval": lambda r: ("full", 1, 0, 0) if ("—" not in r["content"] and ("8,15" in r["content"] or "8.15" in r["content"]) and ("0,05" in r["content"] or "0.05" in r["content"])) else ("partial", 0, 0, 0),
        },
        {
            "id": "TOOL_CALLING_read_file",
            "max_tokens": 256,
            "tools": TOOLS,
            "messages": [{"role": "user", "content": "Call read_file on core/kanban.py lines 1 to 60."}],
            "eval": lambda r: ("full", 1, 0, 0) if (r["tool_calls"] and r["tool_calls"][0].get("function", {}).get("name") == "read_file") else ("failed", 0, 0, 1),
        },
    ]


def run_backend(backend: str) -> dict[str, Any]:
    caller = _call_strata if backend == "strata" else _call_ollama
    rows: list[dict[str, Any]] = []
    for c in _cases():
        raw = caller(c["messages"], max_tokens=c["max_tokens"], tools=c.get("tools"), schema=c.get("schema"))
        status, tp, fp, fn = c["eval"](raw)
        ovf = raw["finish_reason"] == "length"
        rows.append({
            "id": c["id"],
            "status": status,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "overflow": ovf,
            "latency_sec": raw["latency_sec"],
            "decode_tok_s": raw["decode_tok_s"],
            "prompt_tokens": raw["prompt_tokens"],
            "output_tokens": raw["output_tokens"],
            "preview": (raw["content"] or json.dumps(raw["tool_calls"]))[:180],
        })
        print(f"[{backend}] {c['id']:32s} | {status:7s} | lat={raw['latency_sec']}s | dec={raw['decode_tok_s']} | ovf={ovf}", flush=True)

    full = sum(1 for r in rows if r["status"] == "full")
    part = sum(1 for r in rows if r["status"] == "partial")
    fail = sum(1 for r in rows if r["status"] == "failed")
    tot_lat = round(sum(r["latency_sec"] for r in rows), 2)
    return {
        "summary": {
            "backend": backend,
            "total": len(rows),
            "full": full,
            "partial": part,
            "failed": fail,
            "tp": sum(r["tp"] for r in rows),
            "fp": sum(r["fp"] for r in rows),
            "fn": sum(r["fn"] for r in rows),
            "overflows": sum(1 for r in rows if r["overflow"]),
            "total_latency_sec": tot_lat,
            "sec_per_full_task": round(tot_lat / max(1, full), 2),
        },
        "cases": rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=["strata", "ollama"], required=True)
    args = ap.parse_args()
    out = run_backend(args.backend)
    prev: dict[str, Any] = json.loads(OUT_PATH.read_text(encoding="utf-8")) if OUT_PATH.exists() else {}
    prev[args.backend] = out
    OUT_PATH.write_text(json.dumps(prev, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("SUMMARY:", json.dumps(out["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

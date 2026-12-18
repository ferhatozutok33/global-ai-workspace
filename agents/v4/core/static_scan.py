"""Incremental, hash-cached deterministic bug candidate scanner (Ruff) with zero auto-fix."""
from __future__ import annotations

import functools
import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from .sandbox import SKIP_DIRS, is_secret_path

RUFF_EXE = Path.home() / ".agents" / "bin" / "ruff.exe"
# Focus on bug/logic/security-relevant rules (no stylistic formatting noise)
DEFAULT_RULES = "F,E7,E9,B,S"


@functools.lru_cache(maxsize=4)
def _cached_ruff_version(exe_str: str, mtime_ns: int) -> str:
    try:
        res = subprocess.run([exe_str, "--version"], capture_output=True, text=True, timeout=5)
        return (res.stdout or "").strip() or "unknown"
    except Exception:
        return "unknown"


def _get_ruff_version() -> str:
    try:
        return _cached_ruff_version(str(RUFF_EXE), RUFF_EXE.stat().st_mtime_ns)
    except Exception:
        return "unknown"


def scan_python_candidates(
    project_root: Path,
    cache_path: Path,
    rules: str = DEFAULT_RULES,
    max_candidates: int = 20,
) -> dict[str, Any]:
    """Scan changed/unscanned non-secret Python files with Ruff (read-only, --no-fix).

    Explicitly separates:
      - status='no_python_files' (nothing scanned)
      - status='cache_hit' (all .py files matched sha + rules + ruff_version; returns cached candidates)
      - status='scanned' (freshly scanned changed/new .py files)
    Note: clean Ruff output never proves absence of algorithmic or logic bugs.
    """
    if not RUFF_EXE.exists():
        return {"ok": False, "status": "tool_missing", "error": "ruff.exe not found", "candidates": [], "scanned_files": 0}

    root_real = Path(os.path.realpath(project_root))
    ruff_ver = _get_ruff_version()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    raw_cache: dict[str, Any] = {}
    if cache_path.exists():
        try:
            raw_cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            raw_cache = {}
    # Support both flat legacy dict and versioned {"files": ...}
    file_cache: dict[str, Any] = raw_cache.get("files", raw_cache) if isinstance(raw_cache, dict) else {}

    changed_files: list[str] = []
    current_hashes: dict[str, str] = {}
    for r, dirs, files in os.walk(root_real, followlinks=False):
        dirs[:] = [d for d in sorted(dirs) if d not in SKIP_DIRS]
        for fname in sorted(files):
            if not fname.endswith(".py"):
                continue
            p = Path(r) / fname
            rel = p.relative_to(root_real).as_posix()
            if is_secret_path(rel):
                continue
            sha = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
            current_hashes[rel] = sha
            entry = file_cache.get(rel, {})
            if (
                not isinstance(entry, dict)
                or entry.get("sha") != sha
                or entry.get("rules") != rules
                or entry.get("ruff_version") != ruff_ver
            ):
                changed_files.append(rel)

    if not current_hashes:
        return {
            "ok": True,
            "status": "no_python_files",
            "skipped_cached": False,
            "scanned_files": 0,
            "total_python_files": 0,
            "total_raw": 0,
            "candidates": [],
            "static_clean_proves_logic_clean": False,
        }

    # Prune deleted files from cache
    pruned = {rel: file_cache[rel] for rel in current_hashes if rel in file_cache}

    if not changed_files:
        cached_cands: list[dict[str, Any]] = []
        for rel in sorted(current_hashes):
            cached_cands.extend(pruned.get(rel, {}).get("candidates", []))
        if len(pruned) != len(file_cache):
            cache_path.write_text(json.dumps({"ruff_version": ruff_ver, "files": pruned}, indent=2), encoding="utf-8")
        return {
            "ok": True,
            "status": "cache_hit",
            "skipped_cached": True,
            "scanned_files": 0,
            "total_python_files": len(current_hashes),
            "total_raw": len(cached_cands),
            "candidates": cached_cands[:max_candidates],
            "static_clean_proves_logic_clean": False,
        }

    cmd = [
        str(RUFF_EXE),
        "check",
        "--select",
        rules,
        "--no-fix",
        "--output-format",
        "json",
        *changed_files,
    ]
    res = subprocess.run(cmd, cwd=str(root_real), capture_output=True, text=True, timeout=20)
    raw = (res.stdout or "").strip()
    items = json.loads(raw) if raw.startswith("[") else []

    by_file: dict[str, list[dict[str, Any]]] = {f: [] for f in changed_files}
    seen_fp: set[str] = set()
    for it in items:
        fpath = Path(it.get("filename", "")).resolve()
        try:
            rel = fpath.relative_to(root_real).as_posix()
        except ValueError:
            continue
        if is_secret_path(rel):
            continue
        loc = it.get("location", {})
        code = it.get("code", "")
        line = int(loc.get("row", 0))
        fp = f"{rel}:{line}:{code}"
        if fp in seen_fp:
            continue
        seen_fp.add(fp)
        by_file.setdefault(rel, []).append({
            "file": rel,
            "line": line,
            "code": code,
            "message": it.get("message", ""),
            "fingerprint": fp,
        })

    for f in changed_files:
        pruned[f] = {
            "sha": current_hashes[f],
            "rules": rules,
            "ruff_version": ruff_ver,
            "count": len(by_file.get(f, [])),
            "candidates": by_file.get(f, []),
        }
    cache_path.write_text(json.dumps({"ruff_version": ruff_ver, "files": pruned}, indent=2), encoding="utf-8")

    all_cands: list[dict[str, Any]] = []
    for rel in sorted(current_hashes):
        all_cands.extend(pruned.get(rel, {}).get("candidates", []))

    return {
        "ok": True,
        "status": "scanned",
        "skipped_cached": False,
        "scanned_files": len(changed_files),
        "total_python_files": len(current_hashes),
        "total_raw": len(all_cands),
        "candidates": all_cands[:max_candidates],
        "static_clean_proves_logic_clean": False,
    }

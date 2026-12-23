"""Read-only, sandboxed, hash-cached structural & symbol code intelligence (ast-grep + Python AST + budgeted repo map)."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from .sandbox import SKIP_DIRS, is_secret_path, resolve_safe_read_path

AST_GREP_EXE = Path.home() / ".agents" / "bin" / "ast-grep.exe"
INDEX_VERSION = 1


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def structural_search(project_root: Path, pattern: str, lang: str | None = None, max_hits: int = 25) -> list[dict[str, Any]]:
    """Run read-only ast-grep structural search inside project_root, filtering out secret paths."""
    if not AST_GREP_EXE.exists():
        return []
    cmd = [str(AST_GREP_EXE), "run", "--pattern", pattern, "--json=compact"]
    if lang:
        cmd.extend(["--lang", lang])
    cmd.append(".")
    res = subprocess.run(cmd, cwd=str(project_root), capture_output=True, text=True, timeout=15)
    raw = (res.stdout or "").strip()
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        return []
    out: list[dict[str, Any]] = []
    for it in items:
        rel = Path(it.get("file", "")).as_posix()
        while rel.startswith("./"):
            rel = rel[2:]
        if not rel or is_secret_path(rel):
            continue
        try:
            resolve_safe_read_path(project_root, rel)
        except Exception:
            continue
        rng = it.get("range", {}).get("start", {})
        out.append({
            "file": rel,
            "line": int(rng.get("line", 0)) + 1,
            "text": str(it.get("text", ""))[:200],
        })
        if len(out) >= max_hits:
            break
    return out


def build_or_update_python_index(project_root: Path, cache_file: Path) -> dict[str, Any]:
    """Incremental file-hash-cached Python symbol/import index (0 idle daemon, writes only on change)."""
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    prev_files: dict[str, Any] = {}
    prev_ver = 0
    if cache_file.exists():
        try:
            loaded = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and "files" in loaded:
                prev_ver = int(loaded.get("index_version", 0))
                prev_files = loaded.get("files", {})
            elif isinstance(loaded, dict):
                prev_files = loaded
        except Exception:
            prev_files = {}

    files_index: dict[str, Any] = {}
    root_real = Path(os.path.realpath(project_root))
    dirty = prev_ver != INDEX_VERSION

    for r, dirs, files in os.walk(root_real, followlinks=False):
        dirs[:] = [d for d in sorted(dirs) if d not in SKIP_DIRS]
        for fname in sorted(files):
            if not fname.endswith(".py"):
                continue
            p = Path(r) / fname
            rel = p.relative_to(root_real).as_posix()
            if is_secret_path(rel):
                continue
            sha = _file_sha(p)
            old_entry = prev_files.get(rel) if prev_ver == INDEX_VERSION else None
            if old_entry and old_entry.get("sha") == sha:
                files_index[rel] = old_entry
                continue
            dirty = True
            defs: list[dict[str, Any]] = []
            imports: list[str] = []
            calls: list[str] = []
            try:
                tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"), filename=rel)
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        defs.append({"name": node.name, "kind": type(node).__name__, "line": node.lineno})
                    elif isinstance(node, ast.Import):
                        imports.extend(alias.name for alias in node.names)
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        imports.append(node.module)
                    elif isinstance(node, ast.Call):
                        if isinstance(node.func, ast.Name):
                            calls.append(node.func.id)
                        elif isinstance(node.func, ast.Attribute):
                            calls.append(node.func.attr)
            except SyntaxError:
                pass
            files_index[rel] = {"sha": sha, "defs": defs, "imports": sorted(set(imports)), "calls": sorted(set(calls))}

    if dirty or set(files_index.keys()) != set(prev_files.keys()):
        cache_file.write_text(
            json.dumps({"index_version": INDEX_VERSION, "files": files_index}, indent=2),
            encoding="utf-8",
        )
    return files_index


def lookup_symbol(project_root: Path, cache_file: Path, symbol: str, _idx: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return definitions, call sites, and reverse-import impact for symbol."""
    idx = _idx if _idx is not None else build_or_update_python_index(project_root, cache_file)
    defs: list[dict[str, Any]] = []
    callers: list[str] = []
    for rel, info in idx.items():
        for d in info.get("defs", []):
            if symbol in d["name"]:
                defs.append({"file": rel, **d})
        if symbol in info.get("calls", []) or any(symbol in imp for imp in info.get("imports", [])):
            callers.append(rel)
    return {"symbol": symbol, "definitions": defs[:20], "referencing_files": callers[:30]}


def build_repo_map(
    project_root: Path,
    cache_file: Path,
    max_chars: int = 2400,
    focus_files: list[str] | None = None,
    _idx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a token/char-budgeted structural repo map ranked by symbol reference centrality (Aider RepoMap pattern)."""
    idx = _idx if _idx is not None else build_or_update_python_index(project_root, cache_file)
    focus = {Path(f).as_posix() for f in (focus_files or [])}
    all_calls: dict[str, int] = {}
    for info in idx.values():
        for c in info.get("calls", []):
            all_calls[c] = all_calls.get(c, 0) + 1

    scored: list[tuple[float, str, list[dict[str, Any]]]] = []
    for rel, info in idx.items():
        defs = info.get("defs", [])
        ref_score = sum(all_calls.get(d["name"], 0) for d in defs)
        focus_bonus = 100.0 if rel in focus else 0.0
        scored.append((focus_bonus + ref_score + 0.1 * len(defs), rel, defs))
    scored.sort(key=lambda x: (-x[0], x[1]))

    lines: list[str] = []
    used = 0
    included_files: list[str] = []
    for score, rel, defs in scored:
        sig_items = [f"{d['name']}@{d['line']}" for d in defs[:12]]
        entry = f"{rel} (rank={round(score, 1)}): " + (", ".join(sig_items) if sig_items else "(module)")
        if used + len(entry) + 1 > max_chars:
            break
        lines.append(entry)
        used += len(entry) + 1
        included_files.append(rel)

    return {
        "total_python_files": len(idx),
        "included_files": len(included_files),
        "total_chars": used,
        "max_chars": max_chars,
        "map_text": "\n".join(lines),
    }

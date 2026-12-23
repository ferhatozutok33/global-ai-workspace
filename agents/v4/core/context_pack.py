"""Targeted, secret-safe, deduplicated context packer (adopting Repomix methodology without full-repo bloat)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .code_intel import build_or_update_python_index, build_repo_map, lookup_symbol
from .memory_index import is_private_markdown, search_lessons, search_memory_passages
from .sandbox import project_cache_key, resolve_safe_read_path, sha256_short

BINARY_EXTS = {".exe", ".dll", ".pyd", ".so", ".slx", ".mdl", ".step", ".stp", ".stl", ".png", ".jpg", ".jpeg", ".pdf", ".zip", ".gguf", ".bin"}


def pack_targeted_context(
    project_root: Path,
    files: list[str],
    symbols: list[str] | None = None,
    cache_dir: Path | None = None,
    max_chars_per_file: int = 4000,
    max_total_chars: int = 16000,
    include_repo_map: bool = False,
    memory_query: str | None = None,
    lesson_query: str | None = None,
    lesson_memory_root: Path | None = None,
    lesson_project: str | None = None,
    lesson_type: str | None = None,
    lesson_category: str | None = None,
    max_lesson_chars: int = 2200,
) -> dict[str, Any]:
    """Build a minimal targeted context packet excluding secrets, binaries, build artifacts, and duplicates."""
    seen_hashes: set[str] = set()
    sections: list[dict[str, Any]] = []
    skipped: list[str] = []
    total_chars = 0

    for rel in files:
        if Path(rel).suffix.lower() in BINARY_EXTS:
            skipped.append(f"{rel}:binary")
            continue
        try:
            target = resolve_safe_read_path(project_root, rel)
        except Exception as exc:
            skipped.append(f"{rel}:blocked({exc})")
            continue
        if not target.is_file():
            continue
        raw_bytes = target.read_bytes()
        sha = sha256_short(raw_bytes, 16)
        if sha in seen_hashes:
            skipped.append(f"{rel}:duplicate_hash")
            continue
        seen_hashes.add(sha)
        text = raw_bytes.decode("utf-8", errors="replace")[:max_chars_per_file]
        if target.suffix.lower() == ".md" and is_private_markdown(text, rel):
            skipped.append(f"{rel}:private")
            continue
        if total_chars + len(text) > max_total_chars:
            text = text[: max(0, max_total_chars - total_chars)]
        sections.append({"file": rel, "sha": sha, "content": text})
        total_chars += len(text)
        if total_chars >= max_total_chars:
            break

    sym_info: list[dict[str, Any]] = []
    repo_map: dict[str, Any] | None = None
    if cache_dir is not None and (symbols or include_repo_map):
        idx_file = cache_dir / f"sym_{project_cache_key(project_root)}.json"
        ast_idx = build_or_update_python_index(project_root, idx_file)
        if symbols:
            for sym in symbols:
                sym_info.append(lookup_symbol(project_root, idx_file, sym, _idx=ast_idx))
        if include_repo_map:
            repo_map = build_repo_map(project_root, idx_file, max_chars=min(2400, max_total_chars // 4), focus_files=files, _idx=ast_idx)

    out = {
        "files_included": len(sections),
        "total_chars": total_chars,
        "skipped": skipped,
        "sections": sections,
        "symbols": sym_info,
    }
    if repo_map is not None:
        out["repo_map"] = repo_map
    if memory_query and cache_dir is not None:
        out["memory_passages"] = search_memory_passages(project_root, memory_query, cache_dir=cache_dir)
    if lesson_query and cache_dir is not None:
        out["verified_lessons"] = search_lessons(
            lesson_memory_root or project_root,
            lesson_query,
            cache_dir=cache_dir,
            project=lesson_project,
            lesson_type=lesson_type,
            category=lesson_category,
            max_total_chars=max_lesson_chars,
        )
    return out

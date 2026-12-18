"""On-demand, derived SQLite FTS5 Markdown memory index, fail-closed privacy filter, and deterministic link/staleness pre-checker."""
from __future__ import annotations

import contextlib
import re
import sqlite3
import unicodedata
import urllib.parse
from pathlib import Path
from typing import Any

from .sandbox import SKIP_DIRS, project_cache_key, redact_secret_text, resolve_safe_read_path, sha256_short

PRIVACY_FALSY = {"", "false", "no", "n", "off", "0", "hayir", "yok", "yanlis", "yanlış"}
IMMUTABLE_POLICY_MARKERS = (
    "Strict Codex Quota Preservation",
    "Minimum Resource, Minimum Complexity",
)
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)")
HEADER_DATE_RE = re.compile(r"(?:Son güncelleme|updated_at|updated)\s*[:：]?\s*([^\n·|]+)", re.IGNORECASE)
INLINE_PRIVATE_TAG_RE = re.compile(r"(?<!\S)#(?:private|gizli|secret)\b", re.IGNORECASE)
PRIVATE_SEGMENT_RE = re.compile(r"(^|[/_-])(?:private|gizli|secrets?)([/_.-]|$)", re.IGNORECASE)
EXTERNAL_URI_PREFIXES = ("http://", "https://", "mailto:", "file://", "obsidian://", "#")


def _fold_token(val: str) -> str:
    s = unicodedata.normalize("NFC", val.strip()).replace("\u0130", "i").replace("\u0131", "i")
    return unicodedata.normalize("NFC", s.casefold().replace("i\u0307", "i"))


def parse_frontmatter(text: str) -> tuple[dict[str, Any], int]:
    """Extract YAML-style frontmatter (including multiline list tags) and return (meta, body_start_line)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, 0
    meta: dict[str, Any] = {}
    current_list_key: str | None = None
    for idx, line in enumerate(lines[1:], start=1):
        s = line.strip()
        if s == "---":
            return meta, idx + 1
        if not s or s.startswith("#"):
            continue
        if current_list_key and s.startswith("- "):
            item = s[2:].strip().strip("\"'")
            meta[current_list_key] = f"{meta.get(current_list_key, '')} {item}".strip()
            continue
        current_list_key = None
        if ":" not in s:
            continue
        k, v = s.split(":", 1)
        key = k.strip().lower()
        val = v.strip().strip("\"'")
        meta[key] = val
        if not val and key in {"tags", "tag"}:
            current_list_key = key
    return meta, 0


def is_private_markdown(text: str, rel_path: str = "") -> bool:
    """Fail-closed privacy filter for Markdown notes (blocks private/gizli/secret markers)."""
    norm_rel = rel_path.lower().replace("\\", "/")
    if norm_rel and PRIVATE_SEGMENT_RE.search(norm_rel):
        return True
    meta, body_start = parse_frontmatter(text)
    vis = _fold_token(str(meta.get("visibility", "")))
    if vis and vis not in {"public"}:
        return True
    for key in ("private", "gizli"):
        if key in meta and _fold_token(str(meta[key])) not in PRIVACY_FALSY:
            return True
    tags = _fold_token(str(meta.get("tags", "")) + " " + str(meta.get("tag", "")))
    if any(t in tags for t in ("private", "gizli", "secret")):
        return True
    body = "\n".join(text.splitlines()[body_start:])
    if INLINE_PRIVATE_TAG_RE.search(body):
        return True
    return False


def _chunk_markdown_passages(text: str, max_chars: int = 1200) -> list[tuple[str, int, int, str]]:
    """Split Markdown into heading-aware passages while respecting fenced code blocks and stripping frontmatter."""
    lines = text.splitlines()
    if not lines:
        return []
    _, body_start = parse_frontmatter(text)
    passages: list[tuple[str, int, int, str]] = []
    cur_heading = "(root)"
    buf: list[str] = []
    start_line = body_start + 1
    in_fence = False

    def _flush(end_line: int) -> None:
        nonlocal buf
        joined = "\n".join(buf).strip()
        if joined:
            passages.append((cur_heading, start_line, end_line, redact_secret_text(joined, max_chars)))
        buf = []

    for idx in range(body_start + 1, len(lines) + 1):
        line = lines[idx - 1]
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
        if not in_fence and stripped.startswith("#"):
            _flush(idx - 1)
            cur_heading = stripped.lstrip("#").strip()[:120] or "(heading)"
            start_line = idx
            buf = [line]
        elif sum(len(x) + 1 for x in buf) + len(line) > max_chars and buf:
            _flush(idx - 1)
            start_line = idx
            buf = [line]
        else:
            if not buf:
                start_line = idx
            buf.append(line)
    _flush(len(lines))
    return passages


def _iter_markdown_files(project_root: Path) -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    for p in sorted(project_root.rglob("*.md")):
        rel_parts = p.relative_to(project_root).parts
        if any(part in SKIP_DIRS or part.startswith(".") for part in rel_parts):
            continue
        rel = p.relative_to(project_root).as_posix()
        try:
            safe_p = resolve_safe_read_path(project_root, rel)
        except Exception:
            continue
        if safe_p.is_file():
            out.append((rel, safe_p))
    return out


def _open_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS doc_meta (rel_path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, is_private INTEGER NOT NULL, mtime_ns INTEGER NOT NULL)"
    )
    conn.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts USING fts5(rel_path, heading, start_line UNINDEXED, end_line UNINDEXED, content)"
    )
    return conn


def sync_memory_index(project_root: Path, db_path: Path) -> dict[str, Any]:
    """Incrementally sync derived SQLite FTS5 index for Markdown files under project_root."""
    project_root = Path(project_root).resolve()
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    md_files = _iter_markdown_files(project_root)

    with contextlib.closing(_open_db(db_path)) as conn:
        existing = {row[0]: (row[1], row[2], row[3]) for row in conn.execute("SELECT rel_path, sha256, is_private, mtime_ns FROM doc_meta")}
        current_rels: set[str] = set()
        indexed = 0
        skipped_private = 0
        unchanged = 0

        for rel, safe_p in md_files:
            current_rels.add(rel)
            mtime_ns = safe_p.stat().st_mtime_ns
            prev = existing.get(rel)
            if prev and prev[2] == mtime_ns:
                unchanged += 1
                if prev[1] == 1:
                    skipped_private += 1
                continue
            raw = safe_p.read_bytes()
            sha = sha256_short(raw, 16)
            if prev and prev[0] == sha:
                conn.execute("UPDATE doc_meta SET mtime_ns = ? WHERE rel_path = ?", (mtime_ns, rel))
                unchanged += 1
                if prev[1] == 1:
                    skipped_private += 1
                continue
            text = raw.decode("utf-8", errors="replace")
            priv = is_private_markdown(text, rel)
            conn.execute("DELETE FROM passages_fts WHERE rel_path = ?", (rel,))
            if priv:
                skipped_private += 1
            else:
                for heading, sline, eline, body in _chunk_markdown_passages(text):
                    conn.execute(
                        "INSERT INTO passages_fts(rel_path, heading, start_line, end_line, content) VALUES (?, ?, ?, ?, ?)",
                        (rel, heading, sline, eline, body),
                    )
                indexed += 1
            conn.execute(
                "INSERT OR REPLACE INTO doc_meta(rel_path, sha256, is_private, mtime_ns) VALUES (?, ?, ?, ?)",
                (rel, sha, 1 if priv else 0, mtime_ns),
            )

        removed = 0
        for stale_rel in set(existing) - current_rels:
            conn.execute("DELETE FROM passages_fts WHERE rel_path = ?", (stale_rel,))
            conn.execute("DELETE FROM doc_meta WHERE rel_path = ?", (stale_rel,))
            removed += 1
        conn.commit()

    return {
        "db_path": str(db_path),
        "project_root": str(project_root),
        "total_markdown": len(md_files),
        "indexed": indexed,
        "unchanged": unchanged,
        "skipped_private": skipped_private,
        "removed": removed,
    }


def _fts_query_expr(query: str) -> str:
    tokens = [re.sub(r'["\'\*:]', "", t) for t in re.findall(r"[\w\-çğıöşüÇĞİÖŞÜ]+", query)]
    tokens = [t for t in tokens if len(t) >= 2]
    if not tokens:
        return ""
    return " OR ".join(f'"{t}"' for t in tokens[:12])


def search_memory_passages(
    project_root: Path,
    query: str,
    cache_dir: Path,
    limit: int = 5,
) -> dict[str, Any]:
    """Sync derived SQLite FTS5 index if needed and return ranked, citation-backed passages."""
    project_root = Path(project_root).resolve()
    db_path = Path(cache_dir) / f"memory_fts_{project_cache_key(project_root)}.sqlite"
    sync_info = sync_memory_index(project_root, db_path)
    expr = _fts_query_expr(query)
    if not expr:
        return {"sync": sync_info, "query": query, "hits": [], "fallback_recommended": True}

    hits: list[dict[str, Any]] = []
    with contextlib.closing(_open_db(db_path)) as conn:
        rows = conn.execute(
            "SELECT p.rel_path, p.heading, p.start_line, p.end_line, p.content, d.sha256, bm25(passages_fts, 0.2, 0.8, 1.0) AS rank "
            "FROM passages_fts p JOIN doc_meta d ON p.rel_path = d.rel_path "
            "WHERE d.is_private = 0 AND passages_fts MATCH ? ORDER BY rank LIMIT ?",
            (expr, max(1, int(limit))),
        ).fetchall()
        for rel_path, heading, sline, eline, content, sha, rank in rows:
            hits.append({
                "file": rel_path,
                "heading": heading,
                "start_line": int(sline),
                "end_line": int(eline),
                "sha256": sha,
                "score": round(float(rank), 4),
                "snippet": content,
            })

    return {
        "sync": sync_info,
        "query": query,
        "hits": hits,
        "fallback_recommended": len(hits) == 0,
    }


def audit_memory_consistency(project_root: Path) -> dict[str, Any]:
    """Deterministic pre-check for broken local links, wikilinks, update dates, and immutable policy markers."""
    project_root = Path(project_root).resolve()
    md_files = _iter_markdown_files(project_root)
    rel_stems = {Path(rel).with_suffix("").as_posix().lower() for rel, _ in md_files}
    rel_names = {Path(rel).stem.lower() for rel, _ in md_files}
    all_rels = {rel.lower() for rel, _ in md_files}

    broken_links: list[dict[str, Any]] = []
    external_links: list[dict[str, Any]] = []
    dates_found: list[dict[str, str]] = []
    immutable_policies: list[dict[str, str]] = []

    for rel, safe_p in md_files:
        text = safe_p.read_text(encoding="utf-8", errors="replace")
        if is_private_markdown(text, rel):
            continue
        lines = text.splitlines()
        in_fence = False
        for ln_no, line in enumerate(lines, start=1):
            if line.lstrip().startswith(("```", "~~~")):
                in_fence = not in_fence
            if in_fence:
                continue
            m_date = HEADER_DATE_RE.search(line)
            if m_date and ln_no <= 15:
                dates_found.append({"file": rel, "line": str(ln_no), "date_note": m_date.group(1).strip()})
            for marker in IMMUTABLE_POLICY_MARKERS:
                if marker in line:
                    immutable_policies.append({"file": rel, "line": str(ln_no), "policy": marker})
            for raw_target in MD_LINK_RE.findall(line):
                target = raw_target.strip().strip("<>").split("#", 1)[0].strip()
                if not target or target.lower().startswith(EXTERNAL_URI_PREFIXES):
                    if target.lower().startswith("file:///"):
                        local_p = Path(urllib.parse.unquote(target[8:]))
                        external_links.append({"file": rel, "line": ln_no, "target": target, "exists": local_p.exists()})
                    continue
                target_dec = urllib.parse.unquote(target)
                cand = Path(target_dec) if Path(target_dec).is_absolute() else (safe_p.parent / target_dec).resolve()
                try:
                    cand.relative_to(project_root)
                    inside = True
                except ValueError:
                    inside = False
                if not inside:
                    external_links.append({"file": rel, "line": ln_no, "target": target, "exists": cand.exists()})
                elif not cand.exists():
                    broken_links.append({"file": rel, "line": ln_no, "target": target})
            for raw_wiki in WIKILINK_RE.findall(line):
                w_raw = raw_wiki.strip().replace("\\", "/")
                w = w_raw.lower()
                if not w or w.startswith("http"):
                    continue
                rel_wiki = (safe_p.parent / w_raw).resolve()
                rel_wiki_md = (safe_p.parent / f"{w_raw}.md").resolve()
                if (
                    w not in rel_stems
                    and w not in rel_names
                    and w not in all_rels
                    and not (project_root / w_raw).exists()
                    and not (project_root / f"{w_raw}.md").exists()
                    and not rel_wiki.exists()
                    and not rel_wiki_md.exists()
                ):
                    broken_links.append({"file": rel, "line": ln_no, "target": f"[[{raw_wiki.strip()}]]"})

    return {
        "project_root": str(project_root),
        "markdown_files_checked": len(md_files),
        "broken_local_links": broken_links,
        "external_links_count": len(external_links),
        "header_dates": dates_found,
        "immutable_policies": immutable_policies,
    }

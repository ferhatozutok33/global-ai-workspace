"""On-demand, derived SQLite FTS5 Markdown memory index, fail-closed privacy filter, and deterministic link/staleness pre-checker."""
from __future__ import annotations

import hashlib
import re
import sqlite3
import unicodedata
import urllib.parse
from pathlib import Path
from typing import Any

from .sandbox import SKIP_DIRS, project_cache_key

PRIVACY_FALSY = {"", "false", "no", "n", "off", "0", "hayir", "yok", "yanlis", "yanlış"}
IMMUTABLE_POLICY_MARKERS = (
    "Strict Codex Quota Preservation",
    "Minimum Resource, Minimum Complexity",
)
SECRET_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{16,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{12,}"),
)
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
HEADER_DATE_RE = re.compile(r"(?:Son güncelleme|updated_at|updated)\s*[:：]?\s*([^\n·|]+)", re.IGNORECASE)


def _fold_token(val: str) -> str:
    s = unicodedata.normalize("NFC", val.strip()).replace("\u0130", "i").replace("\u0131", "i")
    return unicodedata.normalize("NFC", s.casefold().replace("i\u0307", "i"))


def _redact_secrets(text: str) -> str:
    out = text
    for pat in SECRET_PATTERNS:
        out = pat.sub("[REDACTED_SECRET]", out)
    return out


def parse_frontmatter(text: str) -> dict[str, Any]:
    """Extract simple YAML-style frontmatter key/value pairs without external YAML deps."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    meta: dict[str, Any] = {}
    for line in lines[1:60]:
        s = line.strip()
        if s == "---":
            break
        if ":" not in s or s.startswith("#"):
            continue
        k, v = s.split(":", 1)
        meta[k.strip().lower()] = v.strip().strip("\"'")
    return meta


def is_private_markdown(text: str, rel_path: str = "") -> bool:
    """Fail-closed privacy filter for Markdown notes (blocks private/gizli/secret markers)."""
    low_rel = rel_path.lower().replace("\\", "/")
    if any(part in {"private", "gizli", "secrets", ".env"} for part in low_rel.split("/")):
        return True
    meta = parse_frontmatter(text)
    vis = _fold_token(str(meta.get("visibility", "")))
    if vis and vis not in {"public"}:
        return True
    for key in ("private", "gizli"):
        if key in meta and _fold_token(str(meta[key])) not in PRIVACY_FALSY:
            return True
    tags = _fold_token(str(meta.get("tags", "")) + " " + str(meta.get("tag", "")))
    if any(t in tags for t in ("private", "gizli", "secret")):
        return True
    return False


def _chunk_markdown_passages(text: str, max_chars: int = 1200) -> list[tuple[str, int, int, str]]:
    """Split Markdown into heading-aware passages with exact 1-based start/end line numbers."""
    lines = text.splitlines()
    if not lines:
        return []
    passages: list[tuple[str, int, int, str]] = []
    cur_heading = "(root)"
    buf: list[str] = []
    start_line = 1

    def _flush(end_line: int) -> None:
        nonlocal buf
        joined = "\n".join(buf).strip()
        if joined:
            passages.append((cur_heading, start_line, end_line, _redact_secrets(joined[:max_chars])))
        buf = []

    for idx, line in enumerate(lines, start=1):
        if line.lstrip().startswith("#"):
            _flush(idx - 1)
            cur_heading = line.lstrip("#").strip()[:120] or "(heading)"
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


def _iter_markdown_files(project_root: Path) -> list[Path]:
    out: list[Path] = []
    for p in sorted(project_root.rglob("*.md")):
        rel_parts = p.relative_to(project_root).parts
        if any(part in SKIP_DIRS or part.startswith(".") for part in rel_parts):
            continue
        if p.is_file():
            out.append(p)
    return out


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS doc_meta (rel_path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, is_private INTEGER NOT NULL, mtime_ns INTEGER NOT NULL)"
    )
    conn.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts USING fts5(rel_path, heading, start_line UNINDEXED, end_line UNINDEXED, content)"
    )


def sync_memory_index(project_root: Path, db_path: Path) -> dict[str, Any]:
    """Incrementally sync derived SQLite FTS5 index for Markdown files under project_root."""
    project_root = Path(project_root).resolve()
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    md_files = _iter_markdown_files(project_root)

    with sqlite3.connect(str(db_path)) as conn:
        _ensure_schema(conn)
        existing = {row[0]: row[1] for row in conn.execute("SELECT rel_path, sha256 FROM doc_meta")}
        current_rels: set[str] = set()
        indexed = 0
        skipped_private = 0
        unchanged = 0

        for p in md_files:
            rel = p.relative_to(project_root).as_posix()
            current_rels.add(rel)
            raw = p.read_bytes()
            sha = hashlib.sha256(raw).hexdigest()[:16]
            if existing.get(rel) == sha:
                unchanged += 1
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
                (rel, sha, 1 if priv else 0, p.stat().st_mtime_ns),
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
    with sqlite3.connect(str(db_path)) as conn:
        rows = conn.execute(
            "SELECT p.rel_path, p.heading, p.start_line, p.end_line, p.content, d.sha256, bm25(passages_fts) AS rank "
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
    """Deterministic pre-check for broken local links, update dates, and immutable policy markers."""
    project_root = Path(project_root).resolve()
    md_files = _iter_markdown_files(project_root)
    broken_links: list[dict[str, Any]] = []
    external_links: list[dict[str, Any]] = []
    dates_found: list[dict[str, str]] = []
    immutable_policies: list[dict[str, str]] = []

    for p in md_files:
        rel = p.relative_to(project_root).as_posix()
        text = p.read_text(encoding="utf-8", errors="replace")
        if is_private_markdown(text, rel):
            continue
        lines = text.splitlines()
        for ln_no, line in enumerate(lines, start=1):
            m_date = HEADER_DATE_RE.search(line)
            if m_date and ln_no <= 15:
                dates_found.append({"file": rel, "line": str(ln_no), "date_note": m_date.group(1).strip()})
            for marker in IMMUTABLE_POLICY_MARKERS:
                if marker in line:
                    immutable_policies.append({"file": rel, "line": str(ln_no), "policy": marker})
            for raw_target in MD_LINK_RE.findall(line):
                target = raw_target.strip().strip("<>").split("#", 1)[0].strip()
                if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                target_dec = urllib.parse.unquote(target)
                cand = Path(target_dec) if Path(target_dec).is_absolute() else (p.parent / target_dec).resolve()
                try:
                    cand.relative_to(project_root)
                    inside = True
                except ValueError:
                    inside = False
                if not inside:
                    external_links.append({"file": rel, "line": ln_no, "target": target, "exists": cand.exists()})
                elif not cand.exists():
                    broken_links.append({"file": rel, "line": ln_no, "target": target})

    return {
        "project_root": str(project_root),
        "markdown_files_checked": len(md_files),
        "broken_local_links": broken_links,
        "external_links_count": len(external_links),
        "header_dates": dates_found,
        "immutable_policies": immutable_policies,
    }

"""On-demand, derived SQLite FTS5 Markdown memory index, fail-closed privacy filter, and deterministic link/staleness pre-checker."""
from __future__ import annotations

import contextlib
from datetime import datetime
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
HEADER_PRIVACY_LINE_RE = re.compile(r"^\s*(private|gizli|visibility)\s*[:：]\s*(.+?)\s*$", re.IGNORECASE)
SECRET_BODY_RE = re.compile(
    r"(?:api[_-]?key|access[_-]?token|secret[_-]?key|password|bearer\s+[A-Za-z0-9._-]{12,}|sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,})\s*[:=]\s*['\"]?[A-Za-z0-9._/+=-]{8,}",
    re.IGNORECASE,
)
VALID_LESSON_STATUSES = {"active", "superseded", "contradicted", "deprecated", "archived", "unverified"}
INACTIVE_LESSON_STATUSES = {"superseded", "contradicted", "deprecated", "archived", "unverified"}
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
        raw_v = v.strip()
        if raw_v and raw_v[0] in ('"', "'") and raw_v.endswith(raw_v[0]) and len(raw_v) >= 2:
            inner = raw_v[1:-1]
            val = inner.replace("\\\\", "\\").replace('\\"', '"') if raw_v[0] == '"' else inner
        else:
            val = raw_v.split(" #", 1)[0].strip().strip("\"'") if " #" in raw_v else raw_v.strip("\"'")
        meta[key] = val
        if not val and key in {"tags", "tag", "applicability"}:
            current_list_key = key
    return meta, 0


def is_private_markdown(text: str, rel_path: str = "") -> bool:
    """Fail-closed privacy filter for Markdown notes (blocks private/gizli/secret markers, including unfenced header lines)."""
    norm_rel = rel_path.lower().replace("\\", "/")
    if norm_rel and PRIVATE_SEGMENT_RE.search(norm_rel):
        return True
    meta, body_start = parse_frontmatter(text)
    if "visibility" in meta:
        vis = _fold_token(str(meta.get("visibility", "")))
        if vis != "public":
            return True
    for key in ("private", "gizli"):
        if key in meta and _fold_token(str(meta[key])) not in PRIVACY_FALSY:
            return True
    tags = _fold_token(str(meta.get("tags", "")) + " " + str(meta.get("tag", "")))
    if any(t in tags for t in ("private", "gizli", "secret")):
        return True
    lines = text.splitlines()
    # Fail-closed check for unfenced header lines like "private: true" at top of file
    for hdr_line in lines[:10]:
        mh = HEADER_PRIVACY_LINE_RE.match(hdr_line)
        if not mh:
            continue
        hk = _fold_token(mh.group(1))
        hv = _fold_token(mh.group(2).split("#", 1)[0].strip().strip("\"'"))
        if hk == "visibility" and hv != "public":
            return True
        if hk in {"private", "gizli"} and hv not in PRIVACY_FALSY:
            return True
    body = "\n".join(lines[body_start:])
    if INLINE_PRIVATE_TAG_RE.search(body):
        return True
    return False


def _canonical_fingerprint(text: str) -> str:
    """Deterministic fingerprint for duplicate lesson detection ignoring whitespace/case/frontmatter/evidence block."""
    meta, body_start = parse_frontmatter(text)
    body_lines: list[str] = []
    in_evidence = False
    for ln in text.splitlines()[body_start:]:
        stripped = ln.lstrip()
        if stripped.startswith("- **Doğrulama Kanıtı:**"):
            in_evidence = True
            continue
        if in_evidence:
            if stripped.startswith(("- ", "#")):
                in_evidence = False
            else:
                continue
        body_lines.append(ln)
    body = "\n".join(body_lines)
    title = str(meta.get("title") or "")
    norm = re.sub(r"\s+", " ", f"{title}\n{body}").strip().lower()
    return sha256_short(norm.encode("utf-8"), 16)


def _yaml_escape(val: str) -> str:
    return re.sub(r"[\r\n]+", " ", str(val or "")).replace("\\", "\\\\").replace('"', "'").strip()


def extract_lesson_meta(text: str, rel_path: str = "") -> dict[str, Any]:
    """Extract normalized, model-agnostic metadata for technical and visual lesson notes."""
    meta, _ = parse_frontmatter(text)
    doc_type = _fold_token(str(meta.get("type", "note")))
    is_lesson = doc_type in {"lesson", "visual_lesson"}
    raw_ver = meta.get("verified")
    if raw_ver is None:
        verified = False if is_lesson else True
    else:
        verified = _fold_token(str(raw_ver)) in {"true", "yes", "1", "evet", "verified"}
    raw_status = _fold_token(str(meta.get("status", "")))
    if meta.get("superseded_by") and raw_status in {"", "active"}:
        status = "superseded"
    elif raw_status in VALID_LESSON_STATUSES:
        status = raw_status
    elif is_lesson and not verified:
        status = "unverified"
    else:
        status = "active"
    if not verified and status == "active":
        status = "unverified"
    scope = _fold_token(str(meta.get("scope", "project_only" if doc_type == "visual_lesson" else "global")))
    if scope not in {"global", "project_only", "candidate_global"}:
        scope = "project_only"
    source_project = str(meta.get("source_project") or meta.get("project") or "").strip()
    return {
        "doc_type": doc_type or "note",
        "verified": verified,
        "status": status,
        "scope": scope,
        "source_project": source_project,
        "source_agent": str(meta.get("source_agent") or "").strip(),
        "category": _fold_token(str(meta.get("category") or "")),
        "revision": str(meta.get("revision") or meta.get("version") or "").strip(),
        "superseded_by": str(meta.get("superseded_by") or "").strip(),
        "applicability": str(meta.get("applicability") or "").strip(),
        "content_fp": _canonical_fingerprint(text),
    }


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
        "CREATE TABLE IF NOT EXISTS doc_meta ("
        "rel_path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, is_private INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, "
        "doc_type TEXT NOT NULL DEFAULT 'note', verified INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'active', "
        "scope TEXT NOT NULL DEFAULT 'global', source_project TEXT NOT NULL DEFAULT '', source_project_norm TEXT NOT NULL DEFAULT '', "
        "category TEXT NOT NULL DEFAULT '', content_fp TEXT NOT NULL DEFAULT '')"
    )
    # Upgrade older derived SQLite cache tables cleanly if missing Phase 2A columns
    cols = {row[1] for row in conn.execute("PRAGMA table_info(doc_meta)").fetchall()}
    migrations = [
        ("doc_type", "TEXT NOT NULL DEFAULT 'note'"),
        ("verified", "INTEGER NOT NULL DEFAULT 1"),
        ("status", "TEXT NOT NULL DEFAULT 'active'"),
        ("scope", "TEXT NOT NULL DEFAULT 'global'"),
        ("source_project", "TEXT NOT NULL DEFAULT ''"),
        ("source_project_norm", "TEXT NOT NULL DEFAULT ''"),
        ("category", "TEXT NOT NULL DEFAULT ''"),
        ("content_fp", "TEXT NOT NULL DEFAULT ''"),
    ]
    migrated = False
    for cname, cdef in migrations:
        if cname not in cols:
            conn.execute(f"ALTER TABLE doc_meta ADD COLUMN {cname} {cdef}")
            migrated = True
    if migrated:
        conn.execute("UPDATE doc_meta SET mtime_ns = -1")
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
            if prev and prev[0] == sha and prev[2] != -1:
                conn.execute("UPDATE doc_meta SET mtime_ns = ? WHERE rel_path = ?", (mtime_ns, rel))
                unchanged += 1
                if prev[1] == 1:
                    skipped_private += 1
                continue
            text = raw.decode("utf-8", errors="replace")
            priv = is_private_markdown(text, rel)
            lmeta = extract_lesson_meta(text, rel) if not priv else {
                "doc_type": "private",
                "verified": False,
                "status": "unverified",
                "scope": "project_only",
                "source_project": "",
                "category": "",
                "content_fp": "",
            }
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
                "INSERT OR REPLACE INTO doc_meta("
                "rel_path, sha256, is_private, mtime_ns, doc_type, verified, status, scope, source_project, source_project_norm, category, content_fp"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rel,
                    sha,
                    1 if priv else 0,
                    mtime_ns,
                    lmeta["doc_type"],
                    1 if lmeta["verified"] else 0,
                    lmeta["status"],
                    lmeta["scope"],
                    lmeta["source_project"],
                    _fold_token(lmeta["source_project"]),
                    lmeta["category"],
                    lmeta["content_fp"],
                ),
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


def search_lessons(
    memory_root: Path,
    query: str,
    cache_dir: Path,
    *,
    project: str | None = None,
    lesson_type: str | None = None,
    category: str | None = None,
    limit: int = 3,
    max_total_chars: int = 2200,
) -> dict[str, Any]:
    """Bounded, fail-closed canonical lesson retrieval across agents (excludes private, unverified, inactive, and other-project-only notes)."""
    memory_root = Path(memory_root).resolve()
    db_path = Path(cache_dir) / f"memory_fts_{project_cache_key(memory_root)}.sqlite"
    sync_info = sync_memory_index(memory_root, db_path)
    expr = _fts_query_expr(query)
    if not expr:
        return {"sync": sync_info, "query": query, "hits": [], "total_chars": 0, "fallback_recommended": True}

    allowed_types = sorted({lesson_type.strip().lower()} if lesson_type else {"lesson", "visual_lesson"})
    req_proj = _fold_token(project) if project else ""
    req_cat = _fold_token(category) if category else ""
    hits: list[dict[str, Any]] = []
    seen_fp: set[str] = set()
    total_chars = 0

    type_placeholders = ",".join("?" for _ in allowed_types)
    where_parts = [
        "d.is_private = 0",
        "d.verified = 1",
        "d.status = 'active'",
        f"d.doc_type IN ({type_placeholders})",
        "passages_fts MATCH ?",
    ]
    sql_params: list[Any] = [*allowed_types, expr]
    if req_cat:
        where_parts.append("d.category = ?")
        sql_params.append(req_cat)
    if req_proj:
        where_parts.append("(d.scope = 'global' OR d.source_project_norm = ?)")
        sql_params.append(req_proj)
    else:
        where_parts.append("d.scope = 'global'")
    sql_params.append(max(10, int(limit) * 5))

    with contextlib.closing(_open_db(db_path)) as conn:
        rows = conn.execute(
            "SELECT p.rel_path, p.heading, p.start_line, p.end_line, p.content, d.sha256, "
            "d.doc_type, d.status, d.scope, d.source_project, d.category, d.content_fp, "
            "bm25(passages_fts, 0.2, 0.8, 1.0) AS rank "
            "FROM passages_fts p JOIN doc_meta d ON p.rel_path = d.rel_path "
            f"WHERE {' AND '.join(where_parts)} "
            "ORDER BY rank LIMIT ?",
            tuple(sql_params),
        ).fetchall()
        for rel_path, heading, sline, eline, content, sha, dtype, status, scope, sproj, cat, cfp, rank in rows:
            if cfp and cfp in seen_fp:
                continue
            snippet = str(content)
            remaining = max_total_chars - total_chars
            if remaining <= 0:
                break
            if len(snippet) > remaining:
                snippet = snippet[:remaining]
            if cfp:
                seen_fp.add(cfp)
            hits.append({
                "file": rel_path,
                "heading": heading,
                "start_line": int(sline),
                "end_line": int(eline),
                "sha256": sha,
                "doc_type": dtype,
                "status": status,
                "scope": scope,
                "source_project": sproj,
                "category": cat,
                "score": round(float(rank), 4),
                "snippet": snippet,
            })
            total_chars += len(snippet)
            if len(hits) >= max(1, int(limit)):
                break

    return {
        "sync": sync_info,
        "query": query,
        "hits": hits,
        "total_chars": total_chars,
        "max_total_chars": max_total_chars,
        "fallback_recommended": len(hits) == 0,
    }


def register_canonical_lesson(
    lessons_dir: Path,
    *,
    title: str,
    body_markdown: str,
    source_project: str,
    source_agent: str,
    evidence: str,
    revision: str = "",
    date_str: str = "",
    lesson_type: str = "lesson",
    scope: str = "project_only",
    category: str = "",
    applicability: str = "",
    verified: bool = False,
    visibility: str = "public",
    status: str = "active",
) -> dict[str, Any]:
    """Deterministically register a single canonical lesson Markdown file with fail-closed validation and deduplication."""
    if lesson_type not in {"lesson", "visual_lesson"}:
        raise ValueError(f"Unsupported lesson_type: {lesson_type}")
    if not verified:
        raise ValueError("Unverified agent claims cannot be promoted to canonical persistent lessons")
    if not str(evidence or "").strip():
        raise ValueError("Canonical lesson requires deterministic verification evidence")
    if _fold_token(visibility) != "public":
        raise ValueError("Private/non-public content cannot be registered into shared canonical lessons")
    if status not in VALID_LESSON_STATUSES:
        raise ValueError(f"Invalid lesson status: {status}")
    if scope not in {"global", "project_only", "candidate_global"}:
        raise ValueError(f"Invalid lesson scope: {scope}")
    if SECRET_BODY_RE.search(f"{title}\n{body_markdown}\n{evidence}"):
        raise ValueError("Potential secret detected; refusing to persist to canonical lessons")
    if INLINE_PRIVATE_TAG_RE.search(f"{title}\n{body_markdown}") or is_private_markdown(f"{body_markdown}"):
        raise ValueError("Private/non-public content detected; refusing to persist to shared canonical lessons")

    safe_date = (date_str or datetime.now().strftime("%Y-%m-%d")).strip()
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", safe_date):
        raise ValueError(f"Invalid date_str (expected YYYY-MM-DD): {date_str}")
    datetime.strptime(safe_date, "%Y-%m-%d")

    lessons_dir = Path(lessons_dir).resolve()
    lessons_dir.mkdir(parents=True, exist_ok=True)
    safe_title = _yaml_escape(title)
    slug = re.sub(r"[^a-z0-9]+", "_", _fold_token(safe_title)).strip("_")[:64] or "lesson"
    fm_lines = [
        "---",
        f"type: {lesson_type}",
        f'title: "{safe_title}"',
        f'source_project: "{_yaml_escape(source_project)}"',
        f'source_agent: "{_yaml_escape(source_agent)}"',
        f'revision: "{_yaml_escape(revision)}"',
        f'date: "{safe_date}"',
        f"verified: {'true' if verified else 'false'}",
        f"status: {status}",
        f"scope: {scope}",
        "visibility: public",
    ]
    if category:
        fm_lines.append(f'category: "{_yaml_escape(category)}"')
    if applicability:
        fm_lines.append(f'applicability: "{_yaml_escape(applicability)}"')
    fm_lines.append("---")
    full_text = "\n".join(fm_lines) + f"\n# {safe_title}\n\n{body_markdown.strip()}\n\n- **Doğrulama Kanıtı:** {evidence.strip()}\n"
    if is_private_markdown(full_text):
        raise ValueError("Private/non-public content detected in composed lesson; refusing to persist")
    new_fp = _canonical_fingerprint(full_text)

    # Deterministic duplicate check against existing canonical Markdown notes
    for existing in sorted(lessons_dir.glob("*.md")):
        if existing.name.startswith("_"):
            continue
        ex_text = existing.read_text(encoding="utf-8", errors="replace")
        if _canonical_fingerprint(ex_text) == new_fp:
            return {"status": "duplicate", "duplicate_of": str(existing), "content_fp": new_fp}

    out_path = lessons_dir / f"{safe_date}_{slug}.md"
    counter = 2
    while out_path.exists():
        out_path = lessons_dir / f"{safe_date}_{slug}_{counter}.md"
        counter += 1
    out_path.write_text(full_text, encoding="utf-8")
    return {"status": "created", "path": str(out_path), "content_fp": new_fp}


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
    fp_seen: dict[str, str] = {}
    duplicate_lessons: list[dict[str, str]] = []
    inactive_lessons: list[dict[str, str]] = []

    for rel, safe_p in md_files:
        text = safe_p.read_text(encoding="utf-8", errors="replace")
        if is_private_markdown(text, rel):
            continue
        lmeta = extract_lesson_meta(text, rel)
        if lmeta["doc_type"] in {"lesson", "visual_lesson"}:
            if lmeta["status"] in INACTIVE_LESSON_STATUSES:
                inactive_lessons.append({"file": rel, "status": lmeta["status"], "superseded_by": lmeta["superseded_by"]})
            cfp = lmeta["content_fp"]
            if cfp in fp_seen:
                duplicate_lessons.append({"file": rel, "duplicate_of": fp_seen[cfp], "content_fp": cfp})
            else:
                fp_seen[cfp] = rel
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
        "duplicate_lessons": duplicate_lessons,
        "inactive_lessons": inactive_lessons,
    }

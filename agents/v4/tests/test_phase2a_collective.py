"""End-to-end tests for Phase 2A Collective AI Intelligence (canonical lessons, FTS5 lifecycle/privacy, visual lessons, Hermes bounded recall)."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.context_pack import pack_targeted_context
from core.memory_index import (
    audit_memory_consistency,
    is_private_markdown,
    register_canonical_lesson,
    search_lessons,
    search_memory_passages,
)


def test_unfenced_private_header_fails_closed(tmp_path: Path):
    mem = tmp_path / "mem"
    mem.mkdir()
    cache = tmp_path / "cache"
    # Filename does NOT contain secret/private/gizli; no YAML --- fences
    unfenced = "private: true\nTOKEN=LEAK_ME_NOW\nFTS5 note\n"
    assert is_private_markdown(unfenced, "notes.md") is True
    (mem / "notes.md").write_text(unfenced, encoding="utf-8")
    (mem / "pub.md").write_text("# Public\nFTS5 works cleanly.\n", encoding="utf-8")

    res = search_memory_passages(mem, "FTS5", cache_dir=cache)
    files = [h["file"] for h in res["hits"]]
    assert "pub.md" in files
    assert "notes.md" not in files
    assert "LEAK_ME_NOW" not in str(res["hits"])


def test_e2e_technical_lesson_lifecycle_dedup_and_context_pack(tmp_path: Path):
    mem = tmp_path / "mem"
    lessons = mem / "06_Lessons"
    cache = tmp_path / "cache"

    # Register verified technical lesson (modeled after real 2026-12-17 TOCTOU/ADS finding)
    created = register_canonical_lesson(
        lessons,
        title="Verify open fd inode to eliminate path TOCTOU",
        body_markdown="- **Gözlenen Olay / Hata:** Path validation and file open raced.\n- **Doğru Davranış:** Check fstat (st_dev, st_ino) on open fd.",
        source_project="AI_Workspace_V4",
        source_agent="deepseek",
        evidence="pytest tests/test_regression_deepseek.py -> 11 passed (rev f9307a7)",
        revision="f9307a7",
        date_str="2026-12-18",
        lesson_type="lesson",
        scope="global",
        applicability="python file validation",
        verified=True,
    )
    assert created["status"] == "created"

    # Duplicate content must NOT create a second canonical file
    dup = register_canonical_lesson(
        lessons,
        title="Verify open fd inode to eliminate path TOCTOU",
        body_markdown="- **Gözlenen Olay / Hata:** Path validation and file open raced.\n- **Doğru Davranış:** Check fstat (st_dev, st_ino) on open fd.",
        source_project="AI_Workspace_V4",
        source_agent="neon",
        evidence="independent Neon check -> PASS (different evidence string)",
        revision="f9307a8",
        date_str="2026-12-19",
        lesson_type="lesson",
        scope="global",
        verified=True,
    )
    assert dup["status"] == "duplicate"
    assert dup["duplicate_of"] == created["path"]

    # Retrieve via context_pack (bounded <=2200 chars)
    packed = pack_targeted_context(
        mem,
        files=[],
        cache_dir=cache,
        lesson_query="TOCTOU fstat",
        lesson_project="new_project",
        lesson_type="lesson",
        max_lesson_chars=2200,
    )
    vl = packed["verified_lessons"]
    assert len(vl["hits"]) == 1
    assert vl["hits"][0]["scope"] == "global"
    assert vl["total_chars"] <= 2200
    assert "fstat" in vl["hits"][0]["snippet"]


def test_e2e_visual_lesson_isolation_and_separation(tmp_path: Path):
    mem = tmp_path / "mem"
    lessons = mem / "06_Lessons"
    cache = tmp_path / "cache"

    body = (
        "## 2. Kullanıcı Seçimi (User Preference)\n- **Karar:** selected\n\n"
        "## 3. Teknik Kalite (Agent Critique)\n- **Kontrast:** WCAG AA >= 4.5:1 verified on mobile viewport.\n\n"
        "## 4. Gerçek Performans (Measured Performance)\n- **Ölçülen:** ölçülmedi"
    )
    created = register_canonical_lesson(
        lessons,
        title="Mobile card contrast hierarchy",
        body_markdown=body,
        source_project="proj_alpha",
        source_agent="neon",
        evidence="mobile screenshot 390x844 contrast check PASS (v2)",
        revision="v2",
        lesson_type="visual_lesson",
        scope="project_only",
        category="ui-ux",
        verified=True,
    )
    assert created["status"] == "created"

    # Same project & matching category retrieves the lesson
    hit_same = search_lessons(mem, "contrast mobile", cache, project="proj_alpha", lesson_type="visual_lesson", category="ui-ux")
    assert len(hit_same["hits"]) == 1
    assert "User Preference" in hit_same["hits"][0]["snippet"] or "contrast" in hit_same["hits"][0]["snippet"].lower()

    # Different project MUST NOT retrieve project_only visual lesson
    hit_other = search_lessons(mem, "contrast mobile", cache, project="proj_beta", lesson_type="visual_lesson", category="ui-ux")
    assert hit_other["hits"] == []

    # Different category MUST NOT retrieve it
    hit_cat = search_lessons(mem, "contrast mobile", cache, project="proj_alpha", lesson_type="visual_lesson", category="blender-3d")
    assert hit_cat["hits"] == []


def test_rejects_unverified_missing_evidence_secret_and_excludes_inactive(tmp_path: Path):
    mem = tmp_path / "mem"
    lessons = mem / "06_Lessons"
    lessons.mkdir(parents=True)
    cache = tmp_path / "cache"

    with pytest.raises(ValueError, match="Unverified"):
        register_canonical_lesson(lessons, title="Guess", body_markdown="Maybe a bug", source_project="p", source_agent="qwen", evidence="none", verified=False)

    with pytest.raises(ValueError, match="evidence"):
        register_canonical_lesson(lessons, title="NoEv", body_markdown="Bug", source_project="p", source_agent="qwen", evidence="   ", verified=True)

    with pytest.raises(ValueError, match="secret"):
        fake_key = "API_" + "KEY=" + "sk-" + ("1234567890" + "abcdef123456")
        register_canonical_lesson(lessons, title="Bad", body_markdown=fake_key, source_project="p", source_agent="neon", evidence="test", verified=True)

    with pytest.raises(ValueError, match="Private"):
        register_canonical_lesson(lessons, title="Priv", body_markdown="secret #private note", source_project="p", source_agent="neon", evidence="test", verified=True)

    # Write inactive (superseded / contradicted / unverified) lessons manually and ensure FTS5 excludes them
    (lessons / "old.md").write_text(
        "---\ntype: lesson\nverified: true\nstatus: superseded\nsuperseded_by: new.md\nscope: global\nvisibility: public\n---\n# Old\nUniqueTokenZeta deprecated guidance.\n",
        encoding="utf-8",
    )
    (lessons / "conflict.md").write_text(
        "---\ntype: lesson\nverified: true\nstatus: contradicted\nscope: global\nvisibility: public\n---\n# Conflict\nUniqueTokenZeta conflicting claim.\n",
        encoding="utf-8",
    )
    (lessons / "unver.md").write_text(
        "---\ntype: lesson\nverified: false\nstatus: active\nscope: global\nvisibility: public\n---\n# Unver\nUniqueTokenZeta unverified claim.\n",
        encoding="utf-8",
    )
    (lessons / "good.md").write_text(
        "---\ntype: lesson\nverified: true\nstatus: active\nscope: global\nvisibility: public\n---\n# Good\nUniqueTokenZeta verified active rule.\n",
        encoding="utf-8",
    )
    # Duplicate body of good.md
    (lessons / "good_copy.md").write_text(
        "---\ntype: lesson\nverified: true\nstatus: active\nscope: global\nvisibility: public\n---\n# Good\nUniqueTokenZeta verified active rule.\n",
        encoding="utf-8",
    )

    res = search_lessons(mem, "UniqueTokenZeta", cache)
    assert len(res["hits"]) == 1
    assert res["hits"][0]["file"].endswith("good.md")

    audit = audit_memory_consistency(mem)
    assert len(audit["inactive_lessons"]) == 3
    assert len(audit["duplicate_lessons"]) == 1


def test_old_sqlite_schema_migrates_cleanly(tmp_path: Path):
    mem = tmp_path / "mem"
    lessons = mem / "06_Lessons"
    lessons.mkdir(parents=True)
    (lessons / "l1.md").write_text(
        "---\ntype: lesson\nverified: true\nstatus: active\nscope: global\nvisibility: public\n---\n# L1\nMigrationTokenAlpha rule.\n",
        encoding="utf-8",
    )
    cache = tmp_path / "cache"
    cache.mkdir()
    from core.sandbox import project_cache_key

    db_path = cache / f"memory_fts_{project_cache_key(mem.resolve())}.sqlite"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE doc_meta (rel_path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, is_private INTEGER NOT NULL, mtime_ns INTEGER NOT NULL)")
    con.execute("INSERT INTO doc_meta VALUES ('06_Lessons/l1.md', 'oldsha', 0, 999999999)")
    con.commit()
    con.close()

    res = search_lessons(mem, "MigrationTokenAlpha", cache)
    assert len(res["hits"]) == 1


def test_real_obsidian_canonical_lesson_retrieval_read_only(tmp_path: Path):
    real_mem = Path.home() / ".agents" / "memory"
    if not (real_mem / "06_Lessons" / "2026-12-17_Final_System_Integration_Test_Findings.md").exists():
        pytest.skip("Real Obsidian lesson not present")
    res = search_lessons(real_mem, "TOCTOU reasoning", tmp_path, project="AI_Workspace_V4", limit=3, max_total_chars=2200)
    assert len(res["hits"]) >= 1
    assert any("2026-12-17_Final_System_Integration_Test_Findings.md" in h["file"] for h in res["hits"])
    assert res["total_chars"] <= 2200


def test_b1_b2_b3_and_hardening_regressions(tmp_path: Path):
    mem = tmp_path / "mem"
    lessons = mem / "06_Lessons"
    cache = tmp_path / "cache"

    # B1: unfenced privacy header inside lesson body must be rejected
    with pytest.raises(ValueError, match="Private"):
        register_canonical_lesson(
            lessons,
            title="Sneaky private body",
            body_markdown="private: true\nSuperSecretFactXYZ 123",
            source_project="p1",
            source_agent="neon",
            evidence="unit test",
            verified=True,
        )

    # B3: path traversal via date_str must be rejected
    with pytest.raises(ValueError, match="date_str"):
        register_canonical_lesson(
            lessons,
            title="Traversal",
            body_markdown="Normal body",
            source_project="p1",
            source_agent="neon",
            evidence="unit test",
            date_str="../../escaped",
            verified=True,
        )

    # B2: 20 matching non-lesson notes must NOT starve a matching lesson out of SQL LIMIT
    mem.mkdir(parents=True, exist_ok=True)
    for i in range(20):
        (mem / f"note_{i}.md").write_text(f"# Note {i}\nStarvationTokenBeta detail {i}\n", encoding="utf-8")
    register_canonical_lesson(
        lessons,
        title="Fix #123 crash",
        body_markdown="StarvationTokenBeta canonical fix rule.",
        source_project="proj_a",
        source_agent="deepseek",
        evidence="pytest pass",
        scope="global",
        verified=True,
    )
    res_b2 = search_lessons(mem, "StarvationTokenBeta", cache, project="proj_b", limit=3)
    assert len(res_b2["hits"]) == 1

    # candidate_global must NOT leak to other projects until promoted to global
    register_canonical_lesson(
        lessons,
        title="Unpromoted candidate",
        body_markdown="CandidateTokenGamma local observation.",
        source_project="proj_a",
        source_agent="neon",
        evidence="verified locally",
        scope="candidate_global",
        verified=True,
    )
    assert search_lessons(mem, "CandidateTokenGamma", cache, project="proj_b")["hits"] == []
    assert len(search_lessons(mem, "CandidateTokenGamma", cache, project="proj_a")["hits"]) == 1

    # Frontmatter injection newline neutralized & quoted # preserved
    from core.memory_index import extract_lesson_meta, parse_frontmatter
    inj = register_canonical_lesson(
        lessons,
        title="Safe #42\ntype: note",
        body_markdown="No injection allowed.",
        source_project="proj_a",
        source_agent="neon",
        evidence="unit check",
        scope="global",
        verified=True,
    )
    txt = Path(inj["path"]).read_text(encoding="utf-8")
    meta, _ = parse_frontmatter(txt)
    assert meta["title"] == "Safe #42 type: note"
    assert extract_lesson_meta(txt)["doc_type"] == "lesson"

    # superseded_by with status: active must still be treated as superseded
    assert extract_lesson_meta("---\ntype: lesson\nverified: true\nstatus: active\nsuperseded_by: x.md\n---\n# Old")["status"] == "superseded"

    # Turkish/Unicode project name folding must match identically via source_project_norm
    register_canonical_lesson(
        lessons,
        title="Turkish project lesson",
        body_markdown="TurkishFoldTokenDelta rule.",
        source_project="İSTANBUL_GÖRSEL",
        source_agent="neon",
        evidence="lineA\nlineB",
        scope="project_only",
        verified=True,
    )
    assert len(search_lessons(mem, "TurkishFoldTokenDelta", cache, project="İSTANBUL_GÖRSEL")["hits"]) == 1
    assert search_lessons(mem, "TurkishFoldTokenDelta", cache, project="baska_proje")["hits"] == []

    # Multi-line evidence must still deduplicate
    dup_ml = register_canonical_lesson(
        lessons,
        title="Turkish project lesson",
        body_markdown="TurkishFoldTokenDelta rule.",
        source_project="İSTANBUL_GÖRSEL",
        source_agent="deepseek",
        evidence="other1\nother2",
        scope="project_only",
        verified=True,
    )
    assert dup_ml["status"] == "duplicate"

    # Upgrade migration backfill: old ec36060 DB lacking source_project_norm must backfill norm on sync
    mig_cache = tmp_path / "mig_cache"
    mig_cache.mkdir()
    from core.sandbox import project_cache_key, sha256_short
    turk_file = next(lessons.glob("*turkish_project_lesson*.md"))
    turk_sha = sha256_short(turk_file.read_bytes(), 16)
    turk_rel = turk_file.relative_to(mem).as_posix()
    mig_db = mig_cache / f"memory_fts_{project_cache_key(mem.resolve())}.sqlite"
    con = sqlite3.connect(mig_db)
    con.execute(
        "CREATE TABLE doc_meta (rel_path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, is_private INTEGER NOT NULL, "
        "mtime_ns INTEGER NOT NULL, doc_type TEXT NOT NULL DEFAULT 'note', verified INTEGER NOT NULL DEFAULT 1, "
        "status TEXT NOT NULL DEFAULT 'active', scope TEXT NOT NULL DEFAULT 'global', source_project TEXT NOT NULL DEFAULT '', "
        "category TEXT NOT NULL DEFAULT '', content_fp TEXT NOT NULL DEFAULT '')"
    )
    con.execute(
        "INSERT INTO doc_meta VALUES (?, ?, 0, 999, 'lesson', 1, 'active', 'project_only', 'İSTANBUL_GÖRSEL', '', 'oldfp')",
        (turk_rel, turk_sha),
    )
    con.commit()
    con.close()
    assert len(search_lessons(mem, "TurkishFoldTokenDelta", mig_cache, project="İSTANBUL_GÖRSEL")["hits"]) == 1

    # Backslash round-trip in YAML double-quoted frontmatter
    win_proj = r"C:\proj\alpha"
    register_canonical_lesson(
        lessons,
        title=r"Path C:\tools\check",
        body_markdown="BackslashRoundtripToken rule.",
        source_project=win_proj,
        source_agent="neon",
        evidence="unit check",
        scope="project_only",
        verified=True,
    )
    assert len(search_lessons(mem, "BackslashRoundtripToken", cache, project=win_proj)["hits"]) == 1

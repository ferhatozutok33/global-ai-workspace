import hashlib
import os
from pathlib import Path

from core.scheduler import SKIP_DIRS, _project_tree_digest


def test_prune_before_descent_and_preserve_digest(tmp_path, monkeypatch):
    for rel in ["b.py", "A/z.py", "A/a.py", "C/a.txt", "A/dist/tmp", ".git/objects/ignored"]:
        path = tmp_path / rel
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(rel, encoding="utf-8")
    expected = hashlib.sha256()
    for path in sorted(tmp_path.rglob("*")):
        rel = path.relative_to(tmp_path)
        if path.is_file() and not SKIP_DIRS.intersection(rel.parts):
            st = path.stat()
            expected.update(f"{rel.as_posix()}:{st.st_mtime_ns}:{st.st_size}".encode())

    scan = os.scandir

    def checked(folder):
        assert Path(folder).name not in SKIP_DIRS
        return scan(folder)

    monkeypatch.setattr(os, "scandir", checked)
    before = _project_tree_digest(tmp_path)
    assert before == expected.hexdigest()[:16]
    (tmp_path / "A/dist/tmp").write_text("changed")
    assert _project_tree_digest(tmp_path) == before
    (tmp_path / "b.py").write_text("changed")
    assert _project_tree_digest(tmp_path) != before


def test_unreadable_subtree_does_not_drop_siblings(tmp_path, monkeypatch):
    (tmp_path / "ok").touch()
    expected = _project_tree_digest(tmp_path)
    (tmp_path / "blocked").mkdir()
    scan = os.scandir

    def deny(folder):
        if Path(folder).name == "blocked":
            raise PermissionError
        return scan(folder)

    monkeypatch.setattr(os, "scandir", deny)
    assert _project_tree_digest(tmp_path) == expected

import os
import subprocess

import pytest

from core import coordination, ripwire_cache


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "lib.py").write_text("def alpha(): pass\n")
    (root / "tests/test_a.py").write_text("alpha()")
    (root / "tests/test_b.py").write_text("pass")
    binary = tmp_path / "rw.exe"
    binary.write_bytes(b"tool")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("V4_NO_RIPWIRE_CACHE", raising=False)
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "tests/test_a.py:1-2 caller\n")

    monkeypatch.setattr(coordination.subprocess, "run", run)

    def select(**kwargs):
        result = coordination.select_diff_scoped_tests(
            root, changed_files=["lib.py"], ripwire_bin=binary, **kwargs
        )
        result.pop("elapsed_ms")
        return result

    return root, binary, calls, select


def test_reuse_invalidate_and_bypass(scenario, monkeypatch):
    root, binary, calls, select = scenario
    expected = select(use_cache=False)
    assert expected["reasons"] == {"tests/test_a.py": ["ripwire_caller:alpha"]}
    assert select() == select() == expected
    assert len(calls) == 2
    target = root / "tests/test_a.py"
    before = target.stat()
    target.write_text("delta()")
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    select()
    binary.write_bytes(b"next")
    select()
    (root / "new.py").touch()
    select()
    (root / "new.py").unlink()
    select()
    assert len(calls) == 6
    monkeypatch.setenv("V4_NO_RIPWIRE_CACHE", "1")
    select()
    assert len(calls) == 7


def test_corruption_and_write_failure(scenario, monkeypatch):
    root, _, calls, select = scenario
    expected = select()
    path = next((root.parent / "v4-ripwire-v1").glob("*.json"))
    path.write_bytes(b"garbage")
    def deny(*args):
        raise PermissionError
    monkeypatch.setattr(os, "replace", deny)
    assert select() == select() == expected
    assert len(calls) == 3
    assert list(path.parent.iterdir()) == [path]


def test_mutation_during_hit_retries_without_cache(scenario, monkeypatch):
    root, _, calls, select = scenario
    select()
    snapshot = ripwire_cache._snapshot
    reads = []

    def mutate(*args):
        reads.append(True)
        if len(reads) == 2:
            (root / "tests/test_b.py").write_text("import lib")
        return snapshot(*args)

    monkeypatch.setattr(ripwire_cache, "_snapshot", mutate)
    assert "tests/test_b.py" in select()["selected_tests"]
    assert len(calls) == 2


def test_failed_query_is_retried(scenario, monkeypatch):
    _, _, calls, select = scenario
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 1))
    assert select()["fallback_full_suite"]
    monkeypatch.setattr(subprocess, "run", real)
    assert select()["method"] == "ripwire+static"
    assert len(calls) == 1


def test_linked_worktree_bypasses_cache(scenario):
    root, _, calls, select = scenario
    (root / ".git").write_text("gitdir: ../elsewhere")
    assert select() == select()
    assert len(calls) == 2


def test_large_binary_rewrite_with_restored_time(scenario):
    _, binary, calls, select = scenario
    binary.write_bytes(b"a" * 1048576)
    before = binary.stat()
    assert select() == select()
    assert len(calls) == 1
    binary.write_bytes(b"b" * 1048576)
    os.utime(binary, ns=(before.st_atime_ns, before.st_mtime_ns))
    select()
    assert len(calls) == 2


def test_incremental_symbol_reuse(scenario):
    root, binary, calls, select = scenario
    (root / "extra.py").write_text("def beta(): pass\n")
    select()
    coordination.select_diff_scoped_tests(
        root, changed_files=["lib.py", "extra.py"], ripwire_bin=binary
    )
    assert [cmd[2] for cmd in calls] == ["--callers=alpha", "--callers=beta"]

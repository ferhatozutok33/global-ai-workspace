from pathlib import Path

from core.coordination import select_diff_scoped_tests


def test_single_read_and_fresh_selection(tmp_path, monkeypatch):
    tests = tmp_path / "tests"
    tests.mkdir()
    target = tests / "test_api.py"
    target.write_text("xfoo foo_bar üfoo foo a+b café", encoding="utf-8")
    reads = []
    read = Path.read_text

    def counted(path, *args, **kwargs):
        reads.append(path)
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted)
    changes = ["foo.py", "a+b.py", "café.py", "bar.py", "foo.py"]

    def select():
        return select_diff_scoped_tests(
            tmp_path, changed_files=changes, ripwire_bin=tmp_path / "absent"
        )

    assert select()["reasons"] == {
        "tests/test_api.py": ["static_ref:foo", "static_ref:a+b", "static_ref:café"]
    }
    assert reads == [target]
    target.write_text("xfoo foo_bar üfoo", encoding="utf-8")
    assert select()["fallback_full_suite"] is True
    assert reads == [target, target]


def test_read_error_retries_next_stem(tmp_path, monkeypatch):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_retry.py").touch()
    calls = iter([None, "second"])

    def flaky(*args, **kwargs):
        text = next(calls)
        if text is None:
            raise OSError
        return text

    monkeypatch.setattr(Path, "read_text", flaky)
    result = select_diff_scoped_tests(
        tmp_path, changed_files=["first.py", "second.py"], ripwire_bin=tmp_path / "absent"
    )
    assert result["selected_tests"] == ["tests/test_retry.py"]

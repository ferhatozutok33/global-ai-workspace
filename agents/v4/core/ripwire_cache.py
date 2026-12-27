"""Per-user cache for successful Ripwire caller lookups, scoped to one tree."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path


def _digest(path: Path) -> bytes:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def _tool_identity(binary: Path) -> bytes:
    # On Windows st_ctime records creation, not the last metadata change.
    # Include NTFS ChangeTime so restoring mtime cannot hide a replacement.
    if os.name != "nt" or binary.stat().st_size < 1024 * 1024:
        return _digest(binary)
    import ctypes
    import msvcrt

    with binary.open("rb") as stream:
        st = os.fstat(stream.fileno())
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
        info = (ctypes.c_int64 * 5)()  # FILE_BASIC_INFO, fourth field is ChangeTime
        if not ctypes.windll.kernel32.GetFileInformationByHandleEx(
            handle, 0, ctypes.byref(info), ctypes.sizeof(info)
        ) or not info[3] or not st.st_ino:
            return _digest(binary)
        return repr((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, info[3])).encode()


def _snapshot(root: Path, binary: Path) -> str:
    digest = hashlib.sha256()
    budget = 64 * 1024 * 1024
    remaining = 5000
    pending = [root]
    while pending:
        folder = pending.pop()
        with os.scandir(folder) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                remaining -= 1
                if remaining < 0 or entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction()):
                    raise OSError("Unsupported tree")
                path = folder / entry.name
                if entry.is_dir(follow_symlinks=False):
                    if entry.name != ".git":
                        pending.append(path)
                    elif folder == root:
                        for name in ("config", "index", "info/exclude", "HEAD"):
                            meta = path / name
                            if meta.is_file():
                                digest.update(name.encode() + _digest(meta))
                    continue
                if not entry.is_file(follow_symlinks=False) or entry.name == ".git":
                    raise OSError("Unsupported file or linked worktree")
                budget -= entry.stat().st_size
                if budget < 0:
                    raise OSError("Tree too large")
                digest.update(os.fsencode(path) + b"\0" + _digest(path))
    digest.update(os.fsencode(binary.resolve()) + b"\0" + _tool_identity(binary))
    return digest.hexdigest()


class CallerCache:
    def __init__(self, root: Path, binary: Path):
        self.root = root
        self.binary = binary
        self.rows: dict[str, list[str]] = {}
        self.hits = 0
        self.dirty = False
        self.key = None
        if os.getenv("V4_NO_RIPWIRE_CACHE") or any(k.startswith("RIPWIRE_") for k in os.environ):
            return
        try:
            base = Path(os.getenv("LOCALAPPDATA") or Path.home() / ".cache")
            folder = (base / "v4-ripwire-v1").resolve()
            if folder.is_relative_to(root):
                return
            self.path = folder / (hashlib.sha256(os.fsencode(root)).hexdigest() + ".json")
            self.key = _snapshot(root, binary)
            if self.path.stat().st_size > 2_000_000:
                return
            checksum, data = self.path.read_bytes().split(b"\n", 1)
            if checksum != hashlib.sha256(data).hexdigest().encode():
                return
            record = json.loads(data)
            if not isinstance(record, dict) or record.get("key") != self.key:
                return
            rows = record.get("rows")
            if isinstance(rows, dict) and all(
                isinstance(paths, list) and all(isinstance(p, str) for p in paths)
                for paths in rows.values()
            ):
                self.rows = rows
        except (OSError, ValueError, RecursionError):
            return

    def finish(self) -> bool:
        """False means cached results could be stale and must be retried."""
        if self.key is None or not (self.hits or self.dirty):
            return True
        try:
            if _snapshot(self.root, self.binary) != self.key:
                return not self.hits
        except (OSError, ValueError):
            return not self.hits
        if self.dirty:
            try:
                data = json.dumps({"key": self.key, "rows": self.rows}).encode()
                if len(data) < 1_999_900:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    with tempfile.TemporaryDirectory(dir=self.path.parent) as temp:
                        tmp = Path(temp) / "rows"
                        tmp.write_bytes(hashlib.sha256(data).hexdigest().encode() + b"\n" + data)
                        os.replace(tmp, self.path)
            except OSError:
                pass
        return True

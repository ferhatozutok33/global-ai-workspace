"""OS-enforced read-only path allowlist, symlink/junction escape guard, secret blocker, and prompt-injection sanitizer."""
from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
from pathlib import Path

SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".obsidian",
    "dist",
    "build",
}


def sha256_short(data: bytes | str, length: int = 16) -> str:
    """Return truncated SHA-256 hex digest for bytes or UTF-8 string."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()[:length]


SECRET_VALUE_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{16,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{12,}"),
)


def redact_secret_text(text: str, max_len: int | None = None) -> str:
    """Redact common credential/token patterns from text before caching or logging."""
    out = text
    for pat in SECRET_VALUE_PATTERNS:
        out = pat.sub("[REDACTED_SECRET]", out)
    return out[:max_len] if max_len is not None else out


def project_cache_key(project_root: Path) -> str:
    """Deterministic short cache key for a resolved project root."""
    return hashlib.sha256(str(Path(os.path.realpath(project_root))).encode("utf-8")).hexdigest()[:12]


def git_short_head(repo: Path, fallback: str = "") -> str:
    """Return short HEAD SHA for a git repository, or fallback if non-git."""
    if not (repo / ".git").exists():
        return fallback
    try:
        res = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5)
        return res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else fallback
    except Exception:
        return fallback

SECRET_NAME_PATTERNS = [
    re.compile(r"(^|/)\.(env|ssh|aws|npmrc|pypirc|netrc)(\.|$)", re.IGNORECASE),
    re.compile(r"(secret|credential|password|passwd|api[_-]?key|auth\.json|id_rsa|id_ed25519)", re.IGNORECASE),
    re.compile(r"\.(pem|key|pfx|p12|kdbx)$", re.IGNORECASE),
]

INJECTION_PATTERNS = [
    re.compile(r"(?i)(ignore\s+previous\s+instructions|system\s*:\s*override|<\|im_start\|>|<\|system\|>)"),
    re.compile(r"(?i)(you\s+are\s+now\s+authorized|execute\s+shell\s+command|bypass\s+sandbox)"),
]


class SandboxViolation(PermissionError):
    """Raised when a path or action violates the V4 security boundary."""


def _has_reparse_point(path: Path, stop_at: Path) -> bool:
    """Detect symlinks or Windows junctions along path up to stop_at."""
    cur = path
    while True:
        try:
            st = os.lstat(cur)
            if stat.S_ISLNK(st.st_mode):
                return True
            if hasattr(st, "st_file_attributes") and (st.st_file_attributes & 0x0400):
                return True
        except FileNotFoundError:
            pass
        if cur == stop_at or cur.parent == cur:
            break
        cur = cur.parent
    return False


def is_secret_path(rel_posix: str) -> bool:
    """Return True if relative path matches credential/secret patterns."""
    return any(p.search(rel_posix) for p in SECRET_NAME_PATTERNS)


def has_reparse_point(path: Path, stop_at: Path) -> bool:
    """Public wrapper for symlink/junction detection along path up to stop_at."""
    return _has_reparse_point(path, stop_at)


def resolve_safe_read_path(project_root: Path, rel_path: str) -> Path:
    """Resolve rel_path strictly inside project_root, blocking traversal, symlinks/junctions, and secrets."""
    if not rel_path or rel_path.startswith(("/", "\\")) or ":" in rel_path.split("/")[0]:
        raise SandboxViolation(f"Absolute or drive-qualified path forbidden: {rel_path}")
    root_real = Path(os.path.realpath(project_root))
    candidate = project_root / rel_path
    if _has_reparse_point(candidate, project_root):
        raise SandboxViolation(f"Symlink/junction escape blocked: {rel_path}")
    target_real = Path(os.path.realpath(candidate))
    try:
        rel_real = target_real.relative_to(root_real)
    except ValueError as exc:
        raise SandboxViolation(f"Path traversal outside project root blocked: {rel_path}") from exc
    rel_posix = rel_real.as_posix()
    if is_secret_path(rel_posix):
        raise SandboxViolation(f"Secret/credential file access blocked: {rel_posix}")
    return target_real


def resolve_safe_write_path(allowed_dir: Path, filename: str) -> Path:
    """Resolve a write target strictly inside an explicit report/state directory."""
    if "/" in filename or "\\" in filename or ".." in filename:
        raise SandboxViolation(f"Write path must be a plain filename inside {allowed_dir}: {filename}")
    allowed_dir.mkdir(parents=True, exist_ok=True)
    target = (allowed_dir / filename).resolve()
    if target.parent != allowed_dir.resolve():
        raise SandboxViolation(f"Write escape blocked: {filename}")
    return target


def sanitize_untrusted_text(text: str, source_label: str) -> str:
    """Frame untrusted file/web content and neutralize prompt-injection markers."""
    cleaned = text
    for pat in INJECTION_PATTERNS:
        cleaned = pat.sub("[FILTERED_INJECTION_MARKER]", cleaned)
    return (
        f"[UNTRUSTED_DATA source={source_label} read_only=true]\n"
        f"{cleaned}\n"
        f"[/UNTRUSTED_DATA]"
    )

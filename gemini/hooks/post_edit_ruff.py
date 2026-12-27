import json
import os
import sys

RUFF_FALLBACK = os.path.expanduser("~/.agents/bin/ruff.exe")
PATH_KEYS = ("Path", "path", "TargetFile", "target_file")
MAX_LINES = 20
MAX_CHARS = 1500


def emit(obj: dict) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()


def main() -> None:
    raw = sys.stdin.read()
    if not raw or not raw.strip():
        emit({})
        return

    payload = json.loads(raw)
    if not isinstance(payload, dict) or payload.get("error"):
        emit({})
        return

    tool_call = payload.get("toolCall")
    args = tool_call.get("args") if isinstance(tool_call, dict) else None
    if not isinstance(args, dict):
        emit({})
        return

    target_path = None
    for key in PATH_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            target_path = val.strip()
            break

    if (
        not target_path
        or not target_path.lower().endswith(".py")
        or not os.path.isfile(target_path)
    ):
        emit({})
        return

    import shutil
    import subprocess

    ruff_exe = shutil.which("ruff") or (
        RUFF_FALLBACK if os.path.isfile(RUFF_FALLBACK) else None
    )
    if not ruff_exe:
        emit({})
        return

    try:
        proc = subprocess.run(
            [ruff_exe, "check", "--output-format=concise", "--no-fix", target_path],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
        )
    except subprocess.SubprocessError:
        emit({})
        return

    if proc.returncode != 1:
        emit({})
        return

    parts = [s.strip() for s in (proc.stdout, proc.stderr) if s and s.strip()]
    lines = "\n".join(parts).splitlines()[:MAX_LINES]
    msg = "\n".join(lines)[:MAX_CHARS]
    emit(
        {
            "overwriteResult": (
                f"Edit applied to {target_path}, but PostToolUse ruff check found issues:\n{msg}"
            )
        }
    )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, UnicodeError):
        emit({})
    sys.exit(0)

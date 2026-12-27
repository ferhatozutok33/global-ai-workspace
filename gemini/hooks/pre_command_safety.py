import json
import os
import re
import sys

RTK_EXE = os.path.expanduser("~/.agents/bin/rtk.exe")

RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("git_push", re.compile(r"\bgit\b[^\r\n;&|]*\bpush\b", re.IGNORECASE)),
    ("git_reset_hard", re.compile(r"\bgit\b[^\r\n;&|]*\breset\s+--hard\b", re.IGNORECASE)),
    ("git_clean_force", re.compile(r"\bgit\b[^\r\n;&|]*\bclean\s+-[a-z]*f", re.IGNORECASE)),
    (
        "recursive_delete",
        re.compile(
            r"\b(?:rm\s+-[a-z]*r[a-z]*f|rm\s+-[a-z]*f[a-z]*r|rmdir\s+/s)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "ps_recursive_force_delete",
        re.compile(
            r"\bremove-item\b[^\r\n;&|]*(?:-(?:recurse|r)\b[^\r\n;&|]*-(?:force|f)\b|-(?:force|f)\b[^\r\n;&|]*-(?:recurse|r)\b)",
            re.IGNORECASE,
        ),
    ),
    ("windows_service_mutation", re.compile(r"\bsc(?:\.exe)?\s+(?:create|delete|config)\b", re.IGNORECASE)),
)

# Match complete interactive commands only. Preserve machine formats, scripts and mutations.
RTK_SAFE_RE = re.compile(
    r"(?:git +(?:status(?: +-(?:s|b|sb|bs))?|branch(?: +(?:--list|-a|-r))?"
    r"|log(?: +-n +[0-9]+)?(?: +--oneline)?"
    r"|(?:diff|show)(?: +(?:HEAD(?:~[0-9]+)?|[0-9a-f]{7,40})(?:\.{2,3}(?:HEAD|[0-9a-f]{7,40}))?)?)"
    r"|pytest(?: +(?:-q|[\w./:-]+\.py))*|vitest +run|tsc +--noEmit"
    r"|gh +(?:pr|issue|run) +(?:list|view|status|checks)(?: +[0-9]+)?)",
    re.IGNORECASE,
)


def emit(obj: dict) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()


def _maybe_rtk_rewrite(cmd: str) -> str | None:
    stripped = cmd.strip()
    if "\n" in cmd or "\r" in cmd:
        return None
    if not RTK_SAFE_RE.fullmatch(stripped):
        return None
    if not re.fullmatch(r"[A-Za-z]:[A-Za-z0-9_./\\-]+", RTK_EXE) or not os.path.isfile(RTK_EXE):
        return None
    return f"{RTK_EXE} {stripped}"


def main() -> None:
    raw = sys.stdin.read()
    if not raw or not raw.strip():
        emit({"decision": "allow"})
        return

    payload = json.loads(raw)
    if not isinstance(payload, dict):
        emit({"decision": "allow"})
        return

    tool_call = payload.get("toolCall")
    args = tool_call.get("args") if isinstance(tool_call, dict) else None
    cmd = args.get("CommandLine") if isinstance(args, dict) else None
    if not isinstance(cmd, str) or not cmd.strip():
        emit({"decision": "allow"})
        return

    for rule_name, pattern in RULES:
        if pattern.search(cmd):
            emit(
                {
                    "decision": "force_ask",
                    "reason": (
                        f"PreToolUse safety gate ({rule_name}): "
                        "high-risk command requires explicit user confirmation."
                    ),
                }
            )
            return

    rewritten = _maybe_rtk_rewrite(cmd)
    if rewritten:
        emit({"decision": "allow", "overwrite": {"CommandLine": rewritten}})
        return

    emit({"decision": "allow"})


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, UnicodeError):
        emit({"decision": "allow"})
    sys.exit(0)

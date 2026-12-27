import json
import re
import sys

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


def emit(obj: dict[str, str]) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()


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

    emit({"decision": "allow"})


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, UnicodeError):
        emit({"decision": "allow"})
    sys.exit(0)

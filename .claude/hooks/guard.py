"""PreToolUse hook: block .env reads and non-conventional commits, ask before pushes and GitHub writes."""

import json
import re
import sys

# `.env` as a file name, but not `.env.example` or `.envrc`.
ENV_FILE = re.compile(r"""(^|[\\/\s"'=:(])\.env(?![\w.-])""")
ENV_ALLOWED = re.compile(r"""--env-file[= ]+["']?\.env\b|(test -[ef]|\[ -[ef]|Test-Path)\s+["']?\.env\b""")

# Only where a command starts, so commit messages mentioning them don't count.
CMD_START = r"(?:^|[;&|(\n])\s*"
NEEDS_APPROVAL = [
    re.compile(CMD_START + r"git\s+push\b"),
    re.compile(CMD_START + r"gh\s+pr\s+(create|edit|close|reopen|merge|comment|review)\b"),
    re.compile(CMD_START + r"gh\s+issue\s+(create|edit|close|reopen|delete|comment|transfer)\b"),
    re.compile(CMD_START + r"gh\s+label\s+(create|edit|delete)\b"),
]

COMMIT_HEADER = re.compile(r"\b(feat|fix|chore|docs|refactor|test|ci|build|perf|style|revert)\([\w./-]+\)!?: \S")

ENV_REASON = ".env must not be read. Use `uv run --env-file .env ...`, or `test -f .env` to check presence."


def check(tool: str, args: dict) -> tuple[str, str] | None:
    if tool not in ("Bash", "PowerShell"):
        target = f"{args.get('path') or ''} {args.get('glob') or ''}" if tool == "Grep" else args.get("file_path") or ""
        return ("deny", ENV_REASON) if ENV_FILE.search(target) else None

    cmd = args.get("command") or ""
    # git/gh commands often mention .env in messages; they don't read it.
    if not re.match(r"\s*(git|gh)\s", cmd) and ENV_FILE.search(ENV_ALLOWED.sub("", cmd)):
        return "deny", ENV_REASON

    if (
        re.search(r"\bgit\s+commit\b", cmd)
        and not re.search(r"--no-edit|--fixup|--squash", cmd)
        and not COMMIT_HEADER.search(cmd)
    ):
        return "deny", "Use a conventional commit with scope: `type(scope): summary`."

    if any(p.search(cmd) for p in NEEDS_APPROVAL):
        return "ask", "Pushes and GitHub issue/PR/label changes need explicit approval."
    return None


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    result = check(data.get("tool_name", ""), data.get("tool_input") or {})
    if result:
        decision, reason = result
        output = {"hookEventName": "PreToolUse", "permissionDecision": decision, "permissionDecisionReason": reason}
        print(json.dumps({"hookSpecificOutput": output}))


if __name__ == "__main__":
    main()

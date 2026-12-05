"""PreToolUse hook: block .env reads, non-conventional commits and PR titles, ask before deleting git and gh things."""

import json
import re
import sys

# `.env` as a file name, but not `.env.example` or `.envrc`.
ENV_FILE = re.compile(r"""(^|[\\/\s"'=:(])\.env(?![\w.-])""")
ENV_ALLOWED = re.compile(r"""--env-file[= ]+["']?\.env\b|(test -[ef]|\[ -[ef]|Test-Path)\s+["']?\.env\b""")

# Only where a command starts, so commit messages mentioning them don't count. ARGS stays within one command.
CMD_START = r"(?:^|[;&|(\n])\s*"
ARGS = r"[^;&|\n]*"
NEEDS_APPROVAL = [
    # Deleted or overwritten remote refs: --delete, :ref, force pushes.
    re.compile(CMD_START + r"git\s+push\b" + ARGS + r"(\s(--delete|-d|--force\S*|-f|--mirror|--prune)\b|\s[:+]\S)"),
    re.compile(CMD_START + r"git\s+(branch|tag)\b" + ARGS + r"\s(-d|-D|--delete)\b"),
    re.compile(CMD_START + r"git\s+reset\b" + ARGS + r"\s--hard\b"),
    re.compile(CMD_START + r"git\s+(clean|rm|restore)\b"),
    re.compile(CMD_START + r"git\s+checkout\b" + ARGS + r"\s(--|\.)(\s|$)"),
    re.compile(CMD_START + r"git\s+stash\s+(drop|clear)\b"),
    re.compile(CMD_START + r"git\s+worktree\s+(remove|prune)\b"),
    re.compile(CMD_START + r"gh\s+[\w-]+\s+delete\b"),
]

COMMIT_HEADER = re.compile(r"\b(feat|fix|chore|docs|refactor|test|ci|build|perf|style|revert)\([\w./-]+\)!?: \S")
PR_COMMAND = re.compile(CMD_START + r"gh\s+pr\s+(create|edit)\b")
PR_TITLE = re.compile(r"""\s(?:--title|-t)(?:=|\s+)(?:"([^"]*)"|'([^']*)'|(\S+))""")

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
        re.search(CMD_START + r"git\s+commit\b", cmd)
        and not re.search(r"--no-edit|--fixup|--squash", cmd)
        and not COMMIT_HEADER.search(cmd)
    ):
        return "deny", "Use a conventional commit with scope: `type(scope): summary`."

    # Squash merges make the PR title the commit on main.
    if pr := PR_COMMAND.search(cmd):
        title = PR_TITLE.search(cmd, pr.end())
        if title is None and pr.group(1) == "create":
            return "deny", "Give the PR a title with --title."
        if title and not COMMIT_HEADER.match("".join(t for t in title.groups() if t)):
            return "deny", "Use a conventional PR title with scope: `type(scope): summary`."

    if any(p.search(cmd) for p in NEEDS_APPROVAL):
        return "ask", "Git and gh commands that delete or discard things need explicit approval."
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

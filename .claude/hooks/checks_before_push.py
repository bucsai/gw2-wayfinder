"""PreToolUse hook: before `git push`, run the same checks as CI. Exit 2 blocks the push and shows the output."""

import json
import os
import re
import subprocess
import sys

CHECKS = ["ruff check", "ruff format --check", "pyright", "pytest -q"]


def main() -> None:
    try:
        command = (json.load(sys.stdin).get("tool_input") or {}).get("command") or ""
    except ValueError:
        return
    # Only where a command starts, so commit messages mentioning it don't count.
    if not re.search(r"(?:^|[;&|(\n])\s*git\s+push\b", command):
        return

    cwd = os.environ.get("CLAUDE_PROJECT_DIR", ".")
    for check in CHECKS:
        result = subprocess.run(["uv", "run", *check.split()], cwd=cwd, capture_output=True, text=True)
        if result.returncode:
            output = (result.stdout + result.stderr).splitlines()[-40:]
            print(f"Push blocked: 'uv run {check}' failed.", *output, sep="\n", file=sys.stderr)
            sys.exit(2)


if __name__ == "__main__":
    main()

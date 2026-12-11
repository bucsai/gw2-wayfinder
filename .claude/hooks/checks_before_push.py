"""PreToolUse hook: before `git push`, run the same checks as CI. Exit 2 blocks the push and shows the output.

The live tests also run when the pushed commits change files they depend on, with the key from .env.
"""

import json
import os
import re
import subprocess
import sys

CHECKS = ["ruff check", "ruff format --check", "pyright", "pytest -q"]
LIVE = "--env-file .env pytest -q --tb=line tests/test_live.py"
LIVE_FILES = re.compile(r"^(app/.*\.py|tests/test_live\.py|pyproject\.toml|uv\.lock)$")


def main() -> None:
    try:
        command = (json.load(sys.stdin).get("tool_input") or {}).get("command") or ""
    except ValueError:
        return
    # Only where a command starts, so commit messages mentioning it don't count.
    if not re.search(r"(?:^|[;&|(\n])\s*git\s+push\b", command):
        return

    cwd = os.environ.get("CLAUDE_PROJECT_DIR", ".")
    checks = CHECKS + [LIVE] if os.path.exists(os.path.join(cwd, ".env")) and live_files_changed(cwd) else CHECKS
    for check in checks:
        result = subprocess.run(["uv", "run", *check.split()], cwd=cwd, capture_output=True, text=True)
        if result.returncode:
            output = (result.stdout + result.stderr).splitlines()[-40:]
            print(f"Push blocked: 'uv run {check}' failed.", *output, sep="\n", file=sys.stderr)
            sys.exit(2)


def live_files_changed(cwd: str) -> bool:
    """Whether the commits to push change files the live tests depend on. Without an upstream, compares with main."""
    upstream = subprocess.run(["git", "rev-parse", "--verify", "-q", "@{u}"], cwd=cwd, capture_output=True)
    base = "@{u}" if upstream.returncode == 0 else "origin/main"
    diff = subprocess.run(["git", "diff", "--name-only", f"{base}...HEAD"], cwd=cwd, capture_output=True, text=True)
    return any(LIVE_FILES.match(f) for f in diff.stdout.splitlines())


if __name__ == "__main__":
    main()

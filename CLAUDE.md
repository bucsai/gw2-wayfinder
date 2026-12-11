# GW2 Wayfinder

Guild Wars 2 chat assistant: Pydantic AI agent on claude-haiku-5-5 with GW2 API and GW2 Wiki tools. FastAPI backend, plain HTML/JS frontend, SQLite cache, one Docker image on an OCI arm64 VM behind a Cloudflare Tunnel. Live at gw2wayfinder.com, deployed from main by Actions.

> [!NOTE]
> Hooks in [.claude/settings.json](.claude/settings.json) enforce part of these rules: [guard.py](.claude/hooks/guard.py) blocks `.env` reads and non-conventional commits and asks before git and gh commands that delete or discard things; [checks_before_push.py](.claude/hooks/checks_before_push.py) runs the CI checks before every push, and the live tests when the pushed commits change `app/` code, `tests/test_live.py` or dependencies.

## Hard constraints

- No accounts, no stored PII. Opt-in transcripts (`app/transcripts.py`) store only pseudonymized, scrubbed text and are deleted after 30 days.
- Account, character and guild names are pseudonymized before reaching the model and restored for the user.
- The GW2 API key is required and never sent to the model.
- Wiki traffic: cached for a week (including misses), throttled, pauses on any error. Keep it that way.
- No third-party fonts, CDNs or hosted services; the privacy notice promises this.
- KISS everywhere.

## Secrets and privacy

- Never read or print `.env`. Use keys through `uv run --env-file .env ...`. Check presence with booleans, never values.
- With real account data, print shapes or aliases only, never real account or character names.
- Keep the maintainer's name off the site and docs. LICENSE is the only exception.

## Writing

- Keep all text plain and concise: code, comments, docs, commit messages, replies. No punchy statements or clever comma-chained phrasing.
- Comment only non-obvious things, briefly. Avoid verbosity in code too.
- The README documents the project for its users. No dev notes or plans.
- Diagrams use mermaid. Notes and warnings in markdown use GitHub callouts (`> [!NOTE]`, `> [!WARNING]`, `> [!IMPORTANT]`).
- Answer confirmation questions ("is X done?") with yes/no plus where. No background unless asked.

## Git and GitHub

- Repo: bucsai/gw2-wayfinder. Agreed goals, plans and the backlog live in issues (`gh issue list`).
- Conventional commits with a scope: `type(scope): summary`. One logical change per commit. Commit freely.
- Ask before git and gh commands that delete or discard things, such as force pushes, deleting branches or `git reset --hard`. One approval covers one action. Pushes and issue and PR changes need no approval.
- One issue = one PR. Branch with `gh issue develop N --base main --checkout`; commits reference the issue with `Refs #N`, the PR with `Closes #N`. The maintainer merges.
- Open PRs without auto-merge and keep pushing to them while iterating. When the maintainer says a PR is done and should auto merge, first end the PR body with a `Co-Authored-By: Claude <model> <noreply@anthropic.com>` trailer for the model in use, then run `gh pr merge N --auto --squash` on that existing PR. GitHub then merges it once its checks pass.
- Squash commits take the PR title and body, so the body should describe the whole change. Commits and PR bodies carry no other attribution.
- If an issue needs several PRs, split it into sub-issues, one PR each. `gh issue develop` links the branch, and merging a linked branch's PR closes the issue regardless of `Refs`.
- Tiny chores (typo, docs tweak) need no issue but still go through a PR.
- Labels: only existing ones (default GitHub set plus `low priority`), usually one type label plus `low priority` when it applies. Label PRs like their issue. Ask before creating a label.
- After a push, don't watch or poll CI. The maintainer reports failures.
- Main ruleset: changes only through PRs with the `lint-and-test` job passing, squash merges only, no force pushes or deletion. Head branches are auto-deleted on merge, so afterwards run `git switch main && git pull --prune`. Local branches stay. The pipeline (`pipeline.yml`) runs on pushes to main and on PRs.

## Running and checks

- Local run is Docker only: `docker compose up --build --watch` (rebuilds on code changes).
- uv is for checks and tests only: `uv run ruff check`, `uv run ruff format --check`, `uv run pyright`, `uv run pytest -q`.
- Live test with a real key: `uv run --env-file .env pytest -s --tb=line tests/test_live.py`. It prints result shapes only. The test key has no Revenant or Ranger. The pipeline runs it in the `live-tests` job with the `GW2_TEST_API_KEY` repo secret, on main pushes only, to limit GW2 API calls. A failure stops the deploy. The push hook runs it locally when relevant files change.
- `.env` holds secrets only (`ANTHROPIC_API_KEY`, `USER_ID_SECRET`, `GW2_TEST_API_KEY`). Defaults live in `app/config.py`; the README table lists every option.
- Limits in `app/sessions.py` and `app/tools/__init__.py` are at their targets. Revisit only based on real use.

## Deployment

- Prod is the OCI VM (`ssh cloudlab`), app in `~/apps/wayfinder` from [deploy/](deploy). On main pushes that change the app, `pipeline.yml` builds the image after `lint-and-test` and `live-tests` pass, then calls `deploy.yml`, which runs `deploy.sh` over SSH. Roll back by running `deploy.yml` with an older `sha-` tag. When a push skipped the build, such as a tests-only fix after failed live tests, run `pipeline.yml` by hand on main: it runs every job and deploys. Copy `deploy/` changes to the VM by hand.
- Datasette over prod transcripts: `docker compose --profile debug up -d datasette` on the VM, only while reviewing, then stop it.
- Cloudflare (dashboard managed): the VM's host cloudflared runs the tunnel. It routes apex and www to `localhost:8000` and `ssh.<domain>` to SSH behind Access. www redirects to apex, rate limit of 10 req/10 s per IP on `/api/`. Browser Cache TTL is "Respect Existing Headers", so the app's `no-cache` on scripts and styles reaches browsers. The default of 4 hours keeps old scripts after a deploy.
- ArenaNet notice lives in the site footer and the README Legal section. No "unofficial fansite" in title or h1.
- Privacy contact is GitHub issues.

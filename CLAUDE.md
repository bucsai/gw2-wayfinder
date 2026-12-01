# GW2 Wayfinder

Guild Wars 2 chat assistant: Pydantic AI agent on claude-haiku-5-5 with GW2 API and GW2 Wiki tools. FastAPI backend, plain HTML/JS frontend, SQLite cache, one Docker image behind a Cloudflare Tunnel. Live at gw2wayfinder.com, deployed from main.

## Hard constraints

- No accounts, no stored PII.
- Account, character and guild names are pseudonymized before reaching the model and restored for the user.
- The GW2 API key is required and never sent to the model.
- Wiki traffic: cached forever (including misses), throttled, pauses on any error. Keep it that way.
- No third-party fonts, CDNs or hosted services; the privacy notice promises this. No Logfire or other hosted trace viewers.
- KISS everywhere.

## Running and checks

- Local run is Docker only, via compose profiles. Both share the cache volume and never run at the same time. `down` needs the profile too.
  - dev: `docker compose --profile dev up --build --watch` (tracing on, Jaeger UI at 127.0.0.1:16686)
  - prod: `docker compose --profile prod up -d --build` (tunnel, no tracing)
- uv is for checks and tests only: `uv run ruff check`, `uv run ruff format --check`, `uv run pyright`, `uv run pytest -q`. A hook runs these before every push.
- Live test with a real key: `uv run --env-file .env pytest -s --tb=line tests/test_live.py`. It prints result shapes only. The test key has no Revenant or Ranger.
- `.env` holds secrets only (`ANTHROPIC_API_KEY`, `GW2_TEST_API_KEY`). Defaults live in `app/config.py`; the README table lists every option.
- Limits in `app/sessions.py` and `app/tools/public.py` are at their targets. Revisit only based on real use.

## Repo

- GitHub: bucsai/gw2-wayfinder. The backlog lives in issues (`gh issue list`).
- Labels: the default GitHub set plus `low priority`.
- Main ruleset blocks force pushes and deletion only. Head branches are auto-deleted on merge. CI runs on pushes to main and on PRs.
- Cloudflare (dashboard managed): tunnel routes apex and www to `app:8000`, www redirects to apex, rate limit of 10 req/10 s per IP on `/api/`.
- ArenaNet notice lives in the site footer and the README Legal section. No "unofficial fansite" in title or h1.
- Privacy contact is GitHub issues.

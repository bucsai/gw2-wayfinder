<p align="center"><img src="static/logo.svg" alt="" width="96"></p>

<h1 align="center">GW2 Wayfinder</h1>

<p align="center"><a href="https://github.com/bucsai/gw2-wayfinder/actions/workflows/pipeline.yml"><img src="https://github.com/bucsai/gw2-wayfinder/actions/workflows/pipeline.yml/badge.svg" alt="Pipeline"></a></p>

A web-based Guild Wars 2 assistant at [gw2wayfinder.com](https://gw2wayfinder.com). It answers questions about the game and about your account, using the official GW2 API and the official GW2 Wiki.

> [!NOTE]
> GW2 Wayfinder is an unofficial fan project. It is not affiliated with or endorsed by ArenaNet or NCSOFT. See [Legal](#legal).

## Privacy

- You need a read-only GW2 API key from [account.arena.net/applications](https://account.arena.net/applications). It stays in your browser, for the session or on your device if you choose "Remember my key", and is never sent to the AI model.
- Account, character and guild names are replaced with aliases (such as `Character_A`) before anything reaches the model, and put back in the answer you see.
- Chats stay in server memory for up to one hour. If you opt in, they are kept for 30 days with names replaced and emails and keys removed, so you can reopen them and to improve the answers.
- Messages, with names replaced, are processed by Anthropic. The site is served through Cloudflare.

The full privacy notice is at [gw2wayfinder.com/privacy.html](https://gw2wayfinder.com/privacy.html) ([source](static/privacy.html)).

## How it works

```mermaid
flowchart LR
    Browser <-- "key + message<br>answer with real names" --> Tunnel[cloudflared]
    Tunnel <-- HTTP --> App
    subgraph Docker
        App --- Cache[(SQLite cache<br>public data only)]
        App --- Transcripts[(SQLite transcripts<br>opt-in, 30 days)]
    end
    subgraph External services
        Model([Claude Haiku])
        GW2([GW2 API])
        Wiki([GW2 Wiki])
    end
    App <-- "aliases only<br>tool calls" --> Model
    App -- key --> GW2
    App --> Wiki
```

The agent is built with [Pydantic AI](https://ai.pydantic.dev). It has tools for:

- Account: overview, characters, gear and builds, wallet, item search across storage, Trading Post orders, achievements, Wizard's Vault, weekly clears
- Game data: items, Trading Post prices, recipes, achievements, specializations and traits, skills, where to get an item
- Wiki: search and page reading
- Legendary planner, loaded only when needed: what is still missing for a legendary and what it costs, as a tree with totals, progress and an Ask button per step

Details:

- Tools that need a permission the key lacks are hidden from the agent.
- Wiki results are cached without expiry. Wiki requests run one at a time, at most one per second, and pause when the wiki is busy. A chat makes at most 50 of them.
- Icons are fetched once from render.guildwars2.com or the wiki, cached and served from `/icons/{kind}/{id}.png`.
- Usage limits per API key, in any 10 minutes: 20 messages and 5 new chats. One answer per key runs at a time, and at most 5 across the server.
- Kept chats store each answer as the model saw it, with its tools, tokens, errors and rating. They are linked to a user ID, an HMAC of the GW2 account ID with `USER_ID_SECRET`, which also keeps aliases stable across chats. An old chat reaches the model only when the user opens it.

## Running it yourself

You need Docker, and [uv](https://docs.astral.sh/uv/) for the checks. Copy `.env.example` to `.env` and fill in the keys. `.env` holds only secrets; the other settings have defaults in [app/config.py](app/config.py).

| Variable | Set in | Description |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | `.env` | Anthropic API key |
| `USER_ID_SECRET` | `.env` | Random secret for user IDs, such as the output of `uv run python -c "import secrets; print(secrets.token_hex(32))"`. Changing it hides existing kept chats from their users. |
| `GW2_TEST_API_KEY` | `.env` | GW2 API key for the live tests |
| `WAYFINDER_MODEL` | default `anthropic:claude-haiku-5-5` | Pydantic AI model name |
| `WAYFINDER_DATA_DIR` | Dockerfile: `/data` | Directory of the SQLite cache and transcripts |

`docker compose up --build --watch` starts the app at http://127.0.0.1:8000 and rebuilds it on code changes. `docker compose down -v` deletes the cache and transcripts.

> [!IMPORTANT]
> Run a single uvicorn worker. Chats and usage limits live in process memory.

The checks run with uv, the same way as in CI:

```sh
uv sync
uv run pytest --cov                          # tests with coverage, fails under 85%
uv run --env-file .env pytest tests/test_live.py  # tools against the real GW2 API, needs GW2_TEST_API_KEY
uv run ruff check && uv run ruff format      # lint and format
uv run pyright                               # type check
```

### Deploying

The site runs on an arm64 VM behind a Cloudflare Tunnel, with no open ports. When the app changes on main and the checks and live tests pass, [pipeline.yml](.github/workflows/pipeline.yml) pushes `ghcr.io/bucsai/gw2-wayfinder` as `sha-<commit>` and `latest`, and [deploy.yml](.github/workflows/deploy.yml) deploys it over SSH through Cloudflare Access. To roll back, run `deploy.yml` with an older tag. Setup and transcript review are in [deploy/README.md](deploy/README.md).

## Legal

GW2 Wayfinder is an unofficial fan project, made under ArenaNet's [Content Use Policy](https://www.arena.net/legal/content-terms-of-use). It is not affiliated with or endorsed by ArenaNet or NCSOFT. Answers are generated by AI and can be wrong.

© ArenaNet LLC. All rights reserved. NCSOFT, ArenaNet, Guild Wars, Guild Wars 2, GW2, Heart of Thorns, Path of Fire, End of Dragons, Secrets of the Obscure, Janthir Wilds, Visions of Eternity, and all associated logos, designs, and composite marks are trademarks or registered trademarks of NCSOFT Corporation. All other trademarks are the property of their respective owners.

Game information comes from the [Guild Wars 2 API](https://wiki.guildwars2.com/wiki/API:Main) and the [Guild Wars 2 Wiki](https://wiki.guildwars2.com). Wiki text is available under the [GNU Free Documentation License 1.3](https://www.gnu.org/licenses/fdl-1.3.html).

The source code is available under the [MIT License](LICENSE). The bundled [Cinzel](https://github.com/NDISCOVER/Cinzel) font is available under the [SIL Open Font License 1.1](static/vendor/fonts/OFL.txt).

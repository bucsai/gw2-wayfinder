<p align="center"><img src="static/logo.svg" alt="" width="96"></p>

<h1 align="center">GW2 Wayfinder</h1>

<p align="center"><a href="https://github.com/bucsai/gw2-wayfinder/actions/workflows/ci.yml"><img src="https://github.com/bucsai/gw2-wayfinder/actions/workflows/ci.yml/badge.svg" alt="CI"></a></p>

A web-based Guild Wars 2 assistant at [gw2wayfinder.com](https://gw2wayfinder.com). It answers questions about the game and about your account, using the official GW2 API and the official GW2 Wiki.

> [!NOTE]
> GW2 Wayfinder is an unofficial fan project. It is not affiliated with or endorsed by ArenaNet or NCSOFT. See [Legal](#legal).

## Privacy

- You need a read-only GW2 API key. Create one at [account.arena.net/applications](https://account.arena.net/applications).
- The key stays in your browser. It is kept for the browser session, or on your device if you choose "Remember my key".
- The server keeps chats in memory for up to one hour. Only if you opt in, it keeps them for 30 days, so you can open them again and to improve the answers, with names replaced and emails and keys removed.
- Account, character and guild names are replaced with aliases (such as `Character_A`) before anything is sent to the AI model. Real names are put back into the answer you see.
- The API key is never sent to the AI model.
- Messages, with names replaced, are processed by Anthropic. The site is served through Cloudflare.

The full privacy notice is at [gw2wayfinder.com/privacy.html](https://gw2wayfinder.com/privacy.html) ([source](static/privacy.html)).

## How it works

```mermaid
flowchart LR
    Browser <-- "key + message<br>answer with real names" --> Tunnel
    subgraph Docker
        Tunnel[cloudflared] <-- HTTP --> App
        App --- Cache[(SQLite cache<br>public data only)]
        App --- Transcripts[(SQLite transcripts<br>opt-in, 30 days)]
        Transcripts -. reads .- Review[Datasette]:::optional
    end
    subgraph External services
        Model([Claude Haiku])
        GW2([GW2 API])
        Wiki([GW2 Wiki])
    end
    App <-- "aliases only<br>tool calls" --> Model
    App -- key --> GW2
    App --> Wiki
    classDef optional stroke-dasharray: 5 4
```

The agent is built with [Pydantic AI](https://ai.pydantic.dev). It has tools for:

- Account: overview, characters, character gear and build, wallet, item search across storage, Trading Post orders, achievements, Wizard's Vault, weekly clears
- Game data: items, Trading Post prices, recipes, achievements, specializations with their traits, skills, where to get an item (vendors, achievements, wiki hints)
- Wiki: search and page reading
- Legendary planner: loaded only when a chat needs it. It works out what is still needed for a legendary, from the recipe tree, Mystic Forge recipes on the wiki and what the account owns, and what it costs on the Trading Post and at vendors. Tradable parts are crafted when their ingredients cost less, at instant-buy or buy-order prices. The plan shows as a tree with totals and progress, and each step has an Ask button. Asking again later shows the progress.

Tools that need a permission the key lacks are hidden from the agent. A few more details:

- The chat id is kept per browser tab, so a reload or a visit to the privacy page restores the chat while the server still has it.
- Answers can show item, currency, skill, trait, specialization, profession, elite specialization, crafting discipline and coin icons. The browser loads them from `/icons/{kind}/{id}.png`. The server looks up the icon URL in the GW2 API, fetches the image from render.guildwars2.com once, keeps it in the cache and serves it with a one-year `Cache-Control`. Unknown ids and failed fetches are retried after a day.
- Profession and elite specialization icons come from the wiki in color, through the wiki client below. Only names the GW2 API knows are looked up. If the wiki has no icon, the single-colored API icon is used.
- Wiki results are cached without expiry. Wiki requests run one at a time, at most one per second, and stop for a while when the wiki is busy.
- Mystic Forge recipes and vendor offers come from the wiki's semantic data, a batch of items per request. The legendary planner and the item sources tool may each make up to 20 wiki requests per call, within a limit of 50 per chat.
- A background job indexes achievements by the items they reward once a day, so collections can be suggested as a source.
- Usage limits per API key, in any 10 minutes: at most 20 messages and 5 new chats. One answer per key runs at a time, and at most 5 across the server.
- Users can opt in to keeping their chat under the message box. Each answer is then stored as the model saw it, with aliases, and with emails and keys removed: message, answer, tools used, tokens, duration, error type and the run's full message history. Rows are deleted after 30 days.
- Kept answers store a user ID: an HMAC of the GW2 account ID with `USER_ID_SECRET`. It is the same for all keys of an account and can't be linked to the account without the secret.
- Users with kept chats also have their character and guild aliases stored as an HMAC of user ID, kind and name with `USER_ID_SECRET`, plus the alias. New sessions reuse them and give new names the next free alias, so aliases in reopened chats don't shift when characters are deleted. A renamed character gets a new alias. Stored aliases are deleted with the user's kept chats, or once none are left.
- The Chats menu lists the user's kept chats by their first message. Opening one shows it and loads its messages as the model's history, so no old chat reaches the model unless the user opens it. The menu also starts a new chat and deletes all kept chats.
- Kept answers get 👍/👎 buttons. A rating is stored on the answer's row and can only be set from the chat that row belongs to.

## Running it yourself

You need Docker, and [uv](https://docs.astral.sh/uv/) for the checks.

### Setup

Copy `.env.example` to `.env` and fill in the keys. `.env` holds only secrets; the other settings have defaults in [app/config.py](app/config.py).

| Variable | Set in | Description |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | `.env` | Anthropic API key |
| `USER_ID_SECRET` | `.env` | Random secret for user IDs, such as the output of `uv run python -c "import secrets; print(secrets.token_hex(32))"`. Changing it hides existing kept chats from their users. |
| `CLOUDFLARE_TUNNEL_TOKEN` | `.env` | Cloudflare Tunnel token, `public` profile only |
| `GW2_TEST_API_KEY` | `.env` | GW2 API key for the live tests |
| `WAYFINDER_MODEL` | default `anthropic:claude-haiku-5-5` | Pydantic AI model name |
| `WAYFINDER_DATA_DIR` | Dockerfile: `/data` | Directory of the SQLite cache and transcripts |

### Modes

The app always runs. Compose profiles add services to it and can be combined, such as `--profile public --profile debug`. Stop with the same profiles, such as `docker compose --profile public down`; a plain `down` leaves the profile's containers running.

| Profile | Start | What runs | Open |
| --- | --- | --- | --- |
| none | `docker compose up --build --watch` | App. `--watch` rebuilds it on code changes. | http://127.0.0.1:8000 |
| `public` | `docker compose --profile public up -d --build` | Exposes the app through the Cloudflare Tunnel. | https://gw2wayfinder.com |
| `debug` | `docker compose --profile debug up -d --build` | [Datasette](https://datasette.io) over the transcripts. Use it only while reviewing. | http://127.0.0.1:8001 |

- The data volume holds the cache and transcripts. `down -v` deletes it.
- The `public` profile needs a Cloudflare Tunnel: put its token in `.env` and route the public hostname to `http://app:8000`.
- Datasette has facets for rating, error, model and tools, and two saved queries: newest answers (filter by rating or text) and one chat in order. It runs on its own network, out of the tunnel's reach. On a remote host, use `ssh -L 8001:127.0.0.1:8001 <host>`.
- The volume is writable for Datasette only so SQLite can create its WAL index; Datasette reads with read-only connections and has no write plugins.

> [!IMPORTANT]
> Run a single uvicorn worker. Chats and usage limits live in process memory, so extra workers or replicas would each have their own copy: chats would get lost between requests and the limits would multiply.

### Checks

The checks run with uv, the same way as in CI:

```sh
uv sync
uv run pytest --cov                          # tests with coverage, fails under 85%
uv run --env-file .env pytest tests/test_live.py  # tools against the real GW2 API, needs GW2_TEST_API_KEY
uv run ruff check && uv run ruff format      # lint and format
uv run pyright                               # type check
```

## Legal

GW2 Wayfinder is an unofficial fan project, made under ArenaNet's [Content Use Policy](https://www.arena.net/legal/content-terms-of-use). It is not affiliated with or endorsed by ArenaNet or NCSOFT. Answers are generated by AI and can be wrong.

© ArenaNet LLC. All rights reserved. NCSOFT, ArenaNet, Guild Wars, Guild Wars 2, GW2, Heart of Thorns, Path of Fire, End of Dragons, Secrets of the Obscure, Janthir Wilds, Visions of Eternity, and all associated logos, designs, and composite marks are trademarks or registered trademarks of NCSOFT Corporation. All other trademarks are the property of their respective owners.

Game information comes from the [Guild Wars 2 API](https://wiki.guildwars2.com/wiki/API:Main) and the [Guild Wars 2 Wiki](https://wiki.guildwars2.com). Wiki text is available under the [GNU Free Documentation License 1.3](https://www.gnu.org/licenses/fdl-1.3.html).

The source code is available under the [MIT License](LICENSE). The bundled [Cinzel](https://github.com/NDISCOVER/Cinzel) font is available under the [SIL Open Font License 1.1](static/vendor/fonts/OFL.txt).

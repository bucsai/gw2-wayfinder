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
    Browser <-- "key + message<br>answer with real names" --> Tunnel[cloudflared]
    Tunnel <-- HTTP --> App
    subgraph Docker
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
| `GW2_TEST_API_KEY` | `.env` | GW2 API key for the live tests |
| `WAYFINDER_MODEL` | default `anthropic:claude-haiku-5-5` | Pydantic AI model name |
| `WAYFINDER_DATA_DIR` | Dockerfile: `/data` | Directory of the SQLite cache and transcripts |

### Running locally

`docker compose up --build --watch` starts the app at http://127.0.0.1:8000 and rebuilds it on code changes. The data volume holds the cache and transcripts. `docker compose down -v` deletes it.

> [!IMPORTANT]
> Run a single uvicorn worker. Chats and usage limits live in process memory, so extra workers or replicas would each have their own copy: chats would get lost between requests and the limits would multiply.

### Deploying

The site runs on an arm64 VM with Docker, behind a Cloudflare Tunnel run by the host's `cloudflared`. There are no open ports: the tunnel routes the site to `http://localhost:8000` and `ssh.<your-domain>` to `ssh://localhost:22`, protected by Cloudflare Access.

```mermaid
flowchart LR
    Main[Push to main] --> Image[Image workflow<br>build and push to GHCR]
    Image --> Deploy[Deploy workflow]
    Deploy -- "SSH through Cloudflare Access" --> Script[deploy.sh on the VM<br>pull and restart the app]
```

- [image.yml](.github/workflows/image.yml) builds `linux/arm64` when the app changes on main and pushes `ghcr.io/bucsai/gw2-wayfinder` as `sha-<commit>` and `latest`.
- [deploy.yml](.github/workflows/deploy.yml) then deploys that `sha-` tag. To roll back, run it by hand with an older tag.
- [deploy.sh](deploy/deploy.sh) is the only command the deploy key can run. It pulls the tag, restarts the app, waits until it is healthy and removes unused images of the app.

One-time setup:

1. Copy [deploy/](deploy) to the VM, make the script executable and add a `.env` with `ANTHROPIC_API_KEY` and `USER_ID_SECRET`. Copy later changes to these files the same way; deploys only change the image.
   ```sh
   ssh <host> mkdir -p apps/wayfinder
   scp -r deploy/compose.yaml deploy/deploy.sh deploy/review <host>:apps/wayfinder/
   ssh <host> chmod +x apps/wayfinder/deploy.sh
   ```
2. Create an SSH key for deploys and add it to `~/.ssh/authorized_keys` on the VM, limited to the script:
   ```
   command="/home/ubuntu/apps/wayfinder/deploy.sh",restrict ssh-ed25519 AAAA... wayfinder-deploy
   ```
3. In Cloudflare Zero Trust, create a service token and add a Service Auth policy for it to the SSH Access application.
4. In GitHub, create a `production` environment that allows only `main`, with:
   - secrets `DEPLOY_SSH_KEY` (the private key), `CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET`
   - variables `DEPLOY_HOST` (`ssh.<your-domain>`) and `DEPLOY_KNOWN_HOSTS` (the VM's line from `ssh-keygen -F ssh.<your-domain>`)

To review transcripts, start [Datasette](https://datasette.io) on the VM with `docker compose --profile debug up -d datasette` in `~/apps/wayfinder`, open it through `ssh -L 8001:127.0.0.1:8001 <host>` at http://127.0.0.1:8001, and stop it afterwards with `docker compose stop datasette`.

- Datasette has facets for rating, error, model and tools, and two saved queries: newest answers (filter by rating or text) and one chat in order. It listens on 127.0.0.1 only and has no tunnel route.
- The volume is writable for Datasette only so SQLite can create its WAL index; Datasette reads with read-only connections and has no write plugins.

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

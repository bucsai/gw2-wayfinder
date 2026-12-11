"""Agent tools. Every tool result is returned as JSON text that has passed through the pseudonymizer."""

import asyncio
import functools
import json
import logging
import re
from dataclasses import dataclass

from pydantic_ai import RunContext, Tool, ToolReturn

from app.gw2 import GW2Client, GW2Error
from app.sessions import Session
from app.wiki import WikiClient, WikiUnavailable

log = logging.getLogger("wayfinder")
STATIC_TTL = 7 * 24 * 3600
PRICE_TTL = 300
WIKI_FETCHES_PER_RUN = 3
WIKI_FETCHES_PER_SESSION = 100
WIKI_FETCHES_PER_BATCH_CALL = 40  # for tools that look up many items with batched wiki queries
WIKI_PAGE_CHARS = 8000  # page text per wiki_page call
WIKI_FETCHES_PER_FIND = 4  # find_item: legendaries, search, suggested spelling, ids


class WikiLimitReached(Exception):
    pass


@dataclass
class Deps:
    gw2: GW2Client
    wiki: WikiClient
    key: str
    session: Session
    wiki_fetches: int = 0  # in this run


TOOLS: list[Tool[Deps]] = []


def tool(*permissions: str, into: list[Tool[Deps]] = TOOLS):
    """Register a tool in into, the agent's tools by default. It is hidden when the key lacks any of the permissions."""

    def decorator(func):
        @functools.wraps(func)
        async def wrapper(ctx: RunContext[Deps], *args, **kwargs):
            try:
                result = await func(ctx, *args, **kwargs)
            except GW2Error as e:
                result = {"error": str(e)}
            except WikiUnavailable:
                result = {"error": "The wiki is unavailable right now. Do not retry."}
            except WikiLimitReached:
                result = {"error": "Wiki request limit reached. Answer with what you have."}
            except Exception as e:
                # Log the type only. The data can contain player names.
                log.error("Tool %s failed: %s", func.__name__, type(e).__name__)
                result = {"error": "This tool failed unexpectedly."}
            scrub = ctx.deps.session.pseudo.scrub
            if isinstance(result, ToolReturn):
                # metadata is for the page, not the model. It is kept in the history, so it is scrubbed too.
                metadata = json.loads(scrub(json.dumps(result.metadata, ensure_ascii=False)))
                return ToolReturn(scrub(json.dumps(result.return_value, ensure_ascii=False)), metadata=metadata)
            return scrub(json.dumps(result, ensure_ascii=False))

        async def prepare(ctx: RunContext[Deps], tool_def):
            return tool_def if set(permissions) <= ctx.deps.session.permissions else None

        into.append(Tool(wrapper, takes_ctx=True, prepare=prepare))
        return func

    return decorator


def coins(copper: int) -> str:
    gold, rest = divmod(copper, 10000)
    silver, copper = divmod(rest, 100)
    return " ".join(f"{v}{u}" for v, u in ((gold, "g"), (silver, "s"), (copper, "c")) if v) or "0c"


def after_fees(price: int, listed: bool = False) -> int:
    """What the seller receives for one item at price after the Trading Post fees.

    The 5% listing fee is paid when listing, the 10% exchange fee when it sells.
    Each fee is rounded half up and at least 1 copper.
    listed means the listing fee was already paid.
    """
    listing_fee = 0 if listed else max(1, (price * 5 + 50) // 100)
    return max(0, price - listing_fee - max(1, (price * 10 + 50) // 100))


def clean(text: str | None) -> str:
    """Remove GW2 markup such as <c=@flavor>."""
    return re.sub(r"<[^>]+>", "", text or "")


async def item_names(gw2: GW2Client, ids) -> dict[int, str]:
    items = await gw2.get_many("/items", ids, STATIC_TTL)
    return {id_: item["name"] for id_, item in items.items()}


async def account_get(ctx: RunContext[Deps], path: str, params: dict | None = None):
    """GET an endpoint with the player's key. Never cached."""
    return await ctx.deps.gw2.get(path, key=ctx.deps.key, params=params)


async def find_recipes(gw2: GW2Client, ids) -> dict[int, list[dict]]:
    """Crafting recipes from the API by output item id. Mystic Forge recipes are not in the API."""
    ids = list(dict.fromkeys(ids))
    searches = await asyncio.gather(*(gw2.get_cached("/recipes/search", STATIC_TTL, {"output": i}) for i in ids))
    recipes = await gw2.get_many("/recipes", [r for found in searches for r in found], STATIC_TTL)
    return {i: [recipes[r] for r in found if r in recipes] for i, found in zip(ids, searches, strict=True) if found}


def wiki_counter(deps: Deps, per_call: int | None = None):
    """on_fetch callback for the wiki client that enforces the wiki request limits.

    Fetches count against the run's limit, or against per_call for a tool with its own allowance.
    The session limit always applies.
    """
    calls = 0

    def on_fetch():
        nonlocal calls
        used, limit = (calls, per_call) if per_call else (deps.wiki_fetches, WIKI_FETCHES_PER_RUN)
        if used >= limit or deps.session.wiki_fetches >= WIKI_FETCHES_PER_SESSION:
            raise WikiLimitReached()
        calls += 1
        deps.session.wiki_fetches += 1
        if not per_call:
            deps.wiki_fetches += 1

    return on_fetch


# Register tools by importing their modules.
from app.tools import account, public, sources  # noqa: E402, F401

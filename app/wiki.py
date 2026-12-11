"""Client for the official GW2 Wiki (MediaWiki API).

The wiki is a community resource, so traffic is kept to a minimum:
results are cached for a week (including misses), requests run one at a time
with a minimum interval, identical requests in flight are merged, and
throttling responses pause all requests.
"""

import asyncio
import base64
import logging
import re
import time
from collections.abc import Awaitable, Callable
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote

import httpx

from app.cache import MISS, Cache
from app.config import USER_AGENT

log = logging.getLogger("wayfinder")
API_URL = "https://wiki.guildwars2.com/api.php"
PAGE_URL = re.compile(r"(?:https?://)?wiki\.guildwars2\.com/(?:wiki/|index\.php\?title=)([^?&#]*)", re.IGNORECASE)
IMAGES_URL = "https://wiki.guildwars2.com/images/"
IMAGE_TYPES = {"image/png", "image/jpeg"}
MIN_INTERVAL = 1.0
ASK_BATCH = 10  # ids per semantic query; the wiki refuses about 20 or more as too large
ASK_LIMIT = 500  # results per request
MAX_HINT_CHARS = 300
LEGENDARY_KINDS = ("Weapon", "Armor", "Trinket", "Back item")  # wiki equipment supertypes, without relics
HINT_PROPERTIES = ("Has collection hint", "Has game description")
DEFAULT_PAUSE = 60  # seconds, when the wiki gives no Retry-After
CACHE_TTL = 7 * 24 * 3600  # seconds, so wiki edits show up within a week


class WikiUnavailable(Exception):
    pass


class WikiClient:
    def __init__(self, http: httpx.AsyncClient, cache: Cache):
        self.http = http
        self.cache = cache
        self._lock = asyncio.Lock()
        self._last_request = 0.0
        self._paused_until = 0.0
        self._in_flight: dict[str, asyncio.Future] = {}

    async def search(self, query: str, on_fetch: Callable[[], None] | None = None) -> list[dict]:
        """Return the top 5 pages as {title, snippet}.

        A misspelled name, such as Wage of Stars, finds no page of that title. Then the wiki's suggested spelling is
        searched instead, if it has one.
        """

        async def load():
            data = await self._request(_search_params(query))
            results = _parse_search(data)
            suggestion = data.get("query", {}).get("searchinfo", {}).get("suggestion")
            if not suggestion or any(r["title"].lower() == query.strip().lower() for r in results):
                return results
            if on_fetch:
                on_fetch()
            return _parse_search(await self._request(_search_params(suggestion))) or results

        query = _title(query)
        return await self._cached(f"wiki:search:{query.strip().lower()}", load, on_fetch)

    async def page(self, title: str, on_fetch: Callable[[], None] | None = None) -> dict | None:
        """Return {title, ids, text} for a page, or None if it does not exist."""
        title = _title(title).split("#")[0]
        title = title[:1].upper() + title[1:]
        params = {"action": "parse", "page": title, "prop": "text|wikitext", "redirects": "1"}
        return await self._cached(f"wiki:page:{title}", lambda: self._parsed(params, _parse_page), on_fetch)

    async def items(self, ids, on_fetch: Callable[[], None] | None = None) -> dict[int, dict]:
        """Return {id: {title, hint, description}} for items with a wiki page. hint says how to get the item, if the
        wiki has one. description is the in-game text, which sometimes says where the item comes from."""

        async def load(batch):
            results = await self._ask(
                f"[[Has game id::{_any(batch)}]][[Has context::Item]]|?Has game id|?Has collection hint"
                "|?Has game description",
                on_fetch,
            )
            found = {}
            for r in results:
                p = r["printouts"]
                hint, description = (_plain((p[k] or [""])[0])[:MAX_HINT_CHARS] for k in HINT_PROPERTIES)
                for id_ in p["Has game id"]:
                    found[id_] = {"title": r["fulltext"], "hint": hint, "description": description}
            return found

        return await self._per_id("item", ids, load)

    async def item_ids(self, titles, on_fetch: Callable[[], None] | None = None) -> dict[str, int]:
        """Return {title: id} for item pages by title, such as the item names in vendor costs."""

        async def load(batch):
            results = await self._ask(f"[[{_any(batch)}]][[Has context::Item]]|?Has game id", on_fetch)
            return {r["fulltext"]: r["printouts"]["Has game id"][0] for r in results if r["printouts"]["Has game id"]}

        return await self._per_id("item_id", titles, load)

    async def forge_recipes(self, ids, on_fetch: Callable[[], None] | None = None) -> dict[int, list[dict]]:
        """Return {id: [{output, ingredients: [{id, count}]}]} for items made in the Mystic Forge.

        For chance-based recipes output is the average, such as 0.31 for Mystic Clovers. The wiki shows those with a
        fixed output, but flags them as unfit for base ingredient calculations and adds a hidden recipe with the
        average. Flagged recipes are used only when an item has no other. Recipes with an ingredient of unknown id are
        left out.
        """

        async def load(batch):
            results = await self._ask(
                f"[[Has output game id::{_any(batch)}]][[Has recipe source::Mystic forge]]"
                "|?Has output game id|?Has output quantity|?Has ingredient with id"
                "|?Can be queried for base ingredients",
                on_fetch,
            )
            found: dict[int, list] = {}
            flagged: dict[int, list] = {}
            for r in sorted(results, key=lambda r: r["fulltext"]):
                p = r["printouts"]
                output = (p["Has output quantity"] or [1])[0]
                ingredients = [
                    {
                        "id": (i["Has ingredient id"]["item"] or [None])[0],
                        "count": i["Has ingredient quantity"]["item"][0],
                    }
                    for i in p["Has ingredient with id"]
                ]
                if output <= 0 or not ingredients or any(i["id"] is None for i in ingredients):
                    continue
                recipe = {"output": int(output) if output == int(output) else output, "ingredients": ingredients}
                usable = p.get("Can be queried for base ingredients") != ["f"]
                for id_ in p["Has output game id"]:
                    (found if usable else flagged).setdefault(id_, []).append(recipe)
            return flagged | found

        return await self._per_id("forge", ids, load)

    async def recipe_sheets(self, ids, on_fetch: Callable[[], None] | None = None) -> dict[int, int]:
        """Return {recipe id: item id} of the recipe sheets that teach crafting recipes, such as Recipe: Gift of
        Metal."""

        async def load(batch):
            results = await self._ask(
                f"[[Has recipe id::{_any(batch)}]]|?Has recipe id|?Learned from recipe sheet.Has game id", on_fetch
            )
            return {
                p["Has recipe id"][0]: p["Has game id"][0]
                for r in results
                if (p := r["printouts"])["Has recipe id"] and p["Has game id"]
            }

        return await self._per_id("recipe_sheet", ids, load)

    async def vendor_offers(self, ids, on_fetch: Callable[[], None] | None = None) -> dict[int, list[dict]]:
        """Return {id: [{vendors, quantity, cost: [{count, currency}]}]} for items sold by current vendors.

        Offers with the same price are merged. currency is a name, either a wallet currency or an item.
        """
        items = await self.items(ids, on_fetch)

        async def load(batch):
            titles = {items[i]["title"]: i for i in batch if i in items}
            if not titles:
                return {}
            results = await self._ask(
                f"[[Sells item::{_any(titles)}]][[Is historical::f]]|?Sells item|?Has vendor|?Has item quantity"
                "|?Has item cost",
                on_fetch,
            )
            found: dict[int, dict] = {}
            for r in sorted(results, key=lambda r: r["fulltext"]):
                p = r["printouts"]
                id_ = next((titles[s["fulltext"]] for s in p["Sells item"] if s["fulltext"] in titles), None)
                cost = sorted(
                    (
                        {"count": int(value[0].replace(",", "")), "currency": currency[0]}
                        for c in p["Has item cost"]
                        if (value := c["Has item value"]["item"]) and (currency := c["Has item currency"]["item"])
                    ),
                    key=lambda c: c["currency"],
                )
                if id_ is None or not cost:
                    continue
                quantity = (p["Has item quantity"] or [1])[0]
                offer = found.setdefault(id_, {}).setdefault(
                    repr((quantity, cost)), {"vendors": [], "quantity": quantity, "cost": cost}
                )
                vendor = (p["Has vendor"] or [{"fulltext": r["fulltext"].split("#")[0]}])[0]["fulltext"]
                if vendor not in offer["vendors"]:
                    offer["vendors"].append(vendor)
            return {id_: list(offers.values()) for id_, offers in found.items()}

        return await self._per_id("vendor", ids, load)

    async def reward_tracks(self, ids, on_fetch: Callable[[], None] | None = None) -> dict[int, dict[str, list[str]]]:
        """Return {id: {track: [game modes]}} for items from PvP and WvW reward tracks."""
        items = await self.items(ids, on_fetch)

        async def load(batch):
            titles = {items[i]["title"]: i for i in batch if i in items}
            if not titles:
                return {}
            results = await self._ask(
                f"[[Has reward track item::{_any(titles)}]]|?Has reward track item|?Has reward track item game mode",
                on_fetch,
            )
            found: dict[int, dict[str, list[str]]] = {}
            for r in sorted(results, key=lambda r: r["fulltext"]):
                p = r["printouts"]
                for s in p["Has reward track item"]:
                    if s["fulltext"] in titles:
                        modes = found.setdefault(titles[s["fulltext"]], {}).setdefault(r["fulltext"].split("#")[0], [])
                        modes += [m for m in p["Has reward track item game mode"] if m not in modes]
            return found

        return await self._per_id("reward_track", ids, load)

    async def achievements(self, ids, on_fetch: Callable[[], None] | None = None) -> dict[int, dict]:
        """Return {item id: {id, name, requirement, collection}} for current achievements that give the items. Some,
        such as Tenebral Ward Armor Collection, are missing from the API. collection is the page titles of the
        collection's items and skins, such as "Tenebral Ward Medium Helmet (skin)".
        """
        items = await self.items(ids, on_fetch)

        async def load(batch):
            titles = {items[i]["title"]: i for i in batch if i in items}
            if not titles:
                return {}
            results = await self._ask(
                f"[[Has achievement category::+]][[Gives item::{_any(titles)}]][[Is historical::f]]"
                "|?Gives item|?Has game id|?Has canonical name|?Has game description|?Has achievement collection",
                on_fetch,
            )
            found = {}
            for r in sorted(results, key=lambda r: r["fulltext"]):
                p = r["printouts"]
                if not p["Has game id"]:
                    continue
                achievement = {
                    "id": p["Has game id"][0],
                    "name": (p["Has canonical name"] or [r["fulltext"]])[0],
                    "requirement": _plain((p["Has game description"] or [""])[0]),
                    # Titles joined by ~, as the wiki stores them.
                    "collection": [_plain(t) for c in p["Has achievement collection"] for t in c.split("~")],
                }
                for item in p["Gives item"]:
                    if item["fulltext"] in titles:
                        found.setdefault(titles[item["fulltext"]], achievement)
            return found

        return await self._per_id("achievement", ids, load)

    async def legendaries(self, on_fetch: Callable[[], None] | None = None) -> list[dict]:
        """Return [{name, id, kind, type}] for current legendary weapons, armor, trinkets and back items. kind is
        Weapon, Armor, Trinket or Back item, type such as Shield or Helm."""

        async def load():
            results = await self._ask(
                f"[[Has item rarity::Legendary]][[Has equipment supertype::{_any(LEGENDARY_KINDS)}]]"
                "[[Is historical::f]]|?Has game id|?Has equipment supertype|?Has item type",
                on_fetch,
            )
            return [
                {"name": r["fulltext"], "id": p["Has game id"][0]}
                | {"kind": p["Has equipment supertype"][0]["fulltext"], "type": (p["Has item type"] or [""])[0]}
                for r in sorted(results, key=lambda r: r["fulltext"])
                if (p := r["printouts"])["Has game id"] and p["Has equipment supertype"]
            ]

        # _ask counts its own fetches.
        return await self._cached("wiki:legendaries", load, None)

    async def _per_id(self, kind: str, ids, load: Callable[[list], Awaitable[dict]]) -> dict:
        """Cache semantic query results per id, including misses. Returns found ids only."""
        result, missing = {}, []
        for id_ in dict.fromkeys(ids):
            value = self.cache.get(f"wiki:{kind}:{id_}")
            if value is MISS:
                missing.append(id_)
            elif value is not None:
                result[id_] = value
        for i in range(0, len(missing), ASK_BATCH):
            batch = missing[i : i + ASK_BATCH]
            found = await load(batch)
            for id_ in batch:
                self.cache.set(f"wiki:{kind}:{id_}", found.get(id_), CACHE_TTL)
            result.update(found)
        return result

    async def _ask(self, query: str, on_fetch: Callable[[], None] | None) -> list[dict]:
        """Run a Semantic MediaWiki query and return all result pages."""
        results, offset = [], 0
        while True:
            if on_fetch:
                on_fetch()
            data = await self._request({"action": "ask", "query": f"{query}|limit={ASK_LIMIT}|offset={offset}"})
            # A failed query can come back as a normal response with warnings and no results. Don't cache it.
            if "query" not in data or "warnings" in data or data["query"].get("errors"):
                log.warning("Wiki query failed")
                self._paused_until = time.monotonic() + DEFAULT_PAUSE
                raise WikiUnavailable()
            page = data["query"].get("results") or {}
            results += page.values() if isinstance(page, dict) else page
            offset = data.get("query-continue-offset")
            if not offset:
                return results

    async def image(self, file: str) -> dict | None:
        """Return {type, data} with base64 data for a wiki file, or None if it does not exist."""
        return await self._cached(f"wiki:image:{file}", lambda: self._image(file), None)

    async def _parsed(self, params: dict, parse: Callable) -> Any:
        return parse(await self._request(params))

    async def _image(self, file: str) -> dict | None:
        data = await self._request({"action": "query", "titles": f"File:{file}", "prop": "imageinfo", "iiprop": "url"})
        pages = data.get("query", {}).get("pages") or [{}]
        url = (pages[0].get("imageinfo") or [{}])[0].get("url", "")
        if not url.startswith(IMAGES_URL):
            return None
        response = await self._get(url)
        media_type = response.headers.get("content-type", "").split(";")[0].strip()
        if media_type not in IMAGE_TYPES:
            return None
        return {"type": media_type, "data": base64.b64encode(response.content).decode()}

    async def _cached(self, key: str, load: Callable[[], Awaitable[Any]], on_fetch: Callable[[], None] | None) -> Any:
        value = self.cache.get(key)
        if value is not MISS:
            return value
        if key in self._in_flight:
            return await asyncio.shield(self._in_flight[key])
        if on_fetch:
            on_fetch()
        future = asyncio.get_running_loop().create_future()
        self._in_flight[key] = future
        try:
            value = await load()
            self.cache.set(key, value, CACHE_TTL)
            future.set_result(value)
            return value
        except Exception as e:
            future.set_exception(e)
            future.exception()  # mark as retrieved when nobody else is waiting
            raise
        finally:
            del self._in_flight[key]

    async def _request(self, params: dict) -> dict:
        response = await self._get(API_URL, {**params, "format": "json", "formatversion": "2", "maxlag": "5"})
        data = response.json()
        error = data.get("error", {}).get("code")
        if error and error != "missingtitle":
            log.warning("Wiki error %s", error)
            self._pause(response)
            raise WikiUnavailable()
        return data

    async def _get(self, url: str, params: dict | None = None) -> httpx.Response:
        async with self._lock:
            now = time.monotonic()
            if now < self._paused_until:
                raise WikiUnavailable()
            await asyncio.sleep(max(0.0, self._last_request + MIN_INTERVAL - now))
            try:
                response = await self.http.get(url, params=params, headers={"User-Agent": USER_AGENT})
            except httpx.HTTPError as e:
                log.warning("Wiki request failed: %s", type(e).__name__)
                self._pause(None)
                raise WikiUnavailable() from e
            finally:
                self._last_request = time.monotonic()
            if response.status_code != 200:
                log.warning("Wiki status %s", response.status_code)
                self._pause(response)
                raise WikiUnavailable()
            return response

    def _pause(self, response: httpx.Response | None) -> None:
        """Pause on any failure so a struggling wiki gets no further traffic. response is None after a network error."""
        self._paused_until = time.monotonic() + (DEFAULT_PAUSE if response is None else _retry_after(response))


def _retry_after(response: httpx.Response) -> float:
    try:
        return min(max(float(response.headers.get("Retry-After", DEFAULT_PAUSE)), 5), 600)
    except ValueError:
        return DEFAULT_PAUSE


def _title(text: str) -> str:
    """A page title from a title or a wiki link, such as https://wiki.guildwars2.com/wiki/Mystic_Coin#Acquisition. A
    link sent to the wiki as a title is refused with a 403."""
    text = text.strip()
    if match := PAGE_URL.match(text):
        text = unquote(match.group(1))
    return text.replace("_", " ").strip()


def _any(values) -> str:
    """Semantic query value matching any of values."""
    return "||".join(map(str, values))


def _plain(wikitext: str) -> str:
    """Wikitext of a short property value as plain text."""
    text = re.sub(r"<br\s*/?>", " ", wikitext)
    text = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", text)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text)).strip()


def _search_params(query: str) -> dict:
    return {"action": "query", "list": "search", "srsearch": query, "srlimit": "5", "srprop": "snippet",
            "srinfo": "suggestion"}  # fmt: skip


def _parse_search(data: dict) -> list[dict]:
    results = data.get("query", {}).get("search", [])
    return [{"title": r["title"], "snippet": re.sub(r"<[^>]+>", "", r.get("snippet", ""))} for r in results]


def _parse_page(data: dict) -> dict | None:
    if "parse" not in data:
        return None  # missing page
    parse = data["parse"]
    ids = [int(i) for i in re.findall(r"^\|\s*id\s*=\s*(\d+)", parse.get("wikitext", ""), re.MULTILINE)]
    return {"title": parse["title"], "ids": ids, "text": html_to_text(parse.get("text", ""))}


class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "dd", "dt", "table"}
    VOID = {"br", "img", "hr", "input", "meta", "link", "wbr"}
    SKIP_CLASSES = ("navbox", "mw-editsection", "reference", "toc")

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            if tag == "br" and not self.skip_depth:
                self.parts.append("\n")
            return
        classes = dict(attrs).get("class") or ""
        if self.skip_depth or tag in ("script", "style") or any(c in classes for c in self.SKIP_CLASSES):
            self.skip_depth += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" | ")

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        if self.skip_depth:
            self.skip_depth -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip_depth:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(html)
    text = "".join(extractor.parts)
    lines = (re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()

"""Game icons from render.guildwars2.com and the wiki, fetched once and served from the cache."""

import base64
import re

import httpx

from app.cache import MISS
from app.gw2 import GW2Client, GW2Error
from app.tools import STATIC_TTL
from app.wiki import WikiClient, WikiUnavailable

KINDS = {
    "item": "/items",
    "currency": "/currencies",
    "skill": "/skills",
    "trait": "/traits",
    "specialization": "/specializations",
    "profession": "/professions",  # also elite specializations, by name
    "discipline": "/files",  # crafting disciplines, from the map icons of the crafting stations
    "coin": "/files",  # gold, silver and copper
    "map": "/files",  # map markers, such as waypoint
}
RENDER_URL = "https://render.guildwars2.com/file/"
TYPES = {"image/png", "image/jpeg"}
MISS_TTL = 24 * 3600  # unknown ids and failed fetches are retried after a day


def parse_id(kind: str, raw: str) -> int | str | None:
    """The id from the URL, or None if it doesn't fit the kind. Professions and disciplines use names."""
    if kind == "coin":
        return raw if raw in ("gold", "silver", "copper") else None
    if kind == "map":
        return raw if raw == "waypoint" else None
    if kind in ("profession", "discipline"):
        return raw if re.fullmatch(r"[A-Z][a-z]{2,15}", raw) else None
    if kind in KINDS and raw.isascii() and raw.isdigit() and 0 < int(raw) < 2**31:
        return int(raw)
    return None


async def icon(gw2: GW2Client, wiki: WikiClient, kind: str, id_: int | str) -> tuple[bytes, str] | None:
    """Return (image, media type) for a game object's icon, or None."""
    key = f"icon:{kind}/{id_}"
    value = gw2.cache.get(key)
    if value is MISS:
        if kind == "profession":
            value, ttl = await _profession_icon(gw2, wiki, str(id_))
        else:
            value, ttl = await _fetch(gw2, KINDS[kind], _api_id(kind, id_)), None
        gw2.cache.set(key, value, ttl if value else MISS_TTL)
    if not isinstance(value, dict):
        return None
    return base64.b64decode(value["data"]), value["type"]


def _api_id(kind: str, id_: int | str) -> int | str:
    if kind == "discipline":
        return f"map_crafting_{'cook' if id_ == 'Chef' else str(id_).lower()}"
    if kind == "coin":
        return f"ui_coin_{id_}"
    if kind == "map":
        return f"map_{id_}"
    return id_


async def _profession_icon(gw2: GW2Client, wiki: WikiClient, name: str) -> tuple[dict | None, float | None]:
    """The colored wiki icon, or the single-colored API icon if the wiki has none. Returns (icon, cache ttl)."""
    try:
        professions = await gw2.get_cached("/professions", STATIC_TTL, {"ids": "all"})
        spec_ids = [s for p in professions for s in p.get("specializations", [])]
        specs = await gw2.get_many("/specializations", spec_ids, STATIC_TTL)
    except GW2Error:
        return None, None
    api_icons = {s["name"]: s.get("profession_icon_big") for s in specs.values() if s.get("elite")}
    api_icons.update({p["id"]: p.get("icon_big") for p in professions})
    # Only known names, so the route can't be used to fetch other wiki files.
    if name not in api_icons:
        return None, None
    try:
        found = await wiki.image(f"{name} tango icon 48px.png")
        if found:
            return found, None
        ttl = None
    except WikiUnavailable:
        ttl = MISS_TTL  # try the wiki again later
    return await _download(gw2, api_icons[name] or ""), ttl


async def _fetch(gw2: GW2Client, path: str, id_: int | str) -> dict | None:
    try:
        found = (await gw2.get_many(path, [id_], STATIC_TTL)).get(id_, {})
    except GW2Error:
        return None
    return await _download(gw2, found.get("icon") or "")


async def _download(gw2: GW2Client, url: str) -> dict | None:
    # Only the render service, so the route can't be used to fetch other URLs.
    if not url.startswith(RENDER_URL):
        return None
    try:
        response = await gw2.http.get(url)
    except httpx.HTTPError:
        return None
    media_type = response.headers.get("content-type", "").split(";")[0].strip()
    if response.status_code != 200 or media_type not in TYPES:
        return None
    return {"type": media_type, "data": base64.b64encode(response.content).decode()}

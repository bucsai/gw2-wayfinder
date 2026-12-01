"""Game icons from render.guildwars2.com, fetched once and served from the cache."""

import base64
import re

import httpx

from app.cache import MISS
from app.gw2 import GW2Client, GW2Error
from app.tools import STATIC_TTL

KINDS = {
    "item": "/items",
    "currency": "/currencies",
    "skill": "/skills",
    "trait": "/traits",
    "specialization": "/specializations",
    "profession": "/professions",
    "discipline": "/files",  # crafting disciplines, from the map icons of the crafting stations
    "coin": "/files",  # gold, silver and copper
}
RENDER_URL = "https://render.guildwars2.com/file/"
TYPES = {"image/png", "image/jpeg"}
MISS_TTL = 24 * 3600  # unknown ids and failed fetches are retried after a day


def parse_id(kind: str, raw: str) -> int | str | None:
    """The id from the URL, or None if it doesn't fit the kind. Professions and disciplines use names."""
    if kind == "coin":
        return raw if raw in ("gold", "silver", "copper") else None
    if kind in ("profession", "discipline"):
        return raw if re.fullmatch(r"[A-Z][a-z]{2,15}", raw) else None
    if kind in KINDS and raw.isascii() and raw.isdigit() and 0 < int(raw) < 2**31:
        return int(raw)
    return None


async def icon(gw2: GW2Client, kind: str, id_: int | str) -> tuple[bytes, str] | None:
    """Return (image, media type) for a game object's icon, or None."""
    key = f"icon:{kind}/{id_}"
    value = gw2.cache.get(key)
    if value is MISS:
        value = await _fetch(gw2, KINDS[kind], _api_id(kind, id_))
        gw2.cache.set(key, value, None if value else MISS_TTL)
    if not isinstance(value, dict):
        return None
    return base64.b64decode(value["data"]), value["type"]


def _api_id(kind: str, id_: int | str) -> int | str:
    if kind == "discipline":
        return f"map_crafting_{'cook' if id_ == 'Chef' else str(id_).lower()}"
    if kind == "coin":
        return f"ui_coin_{id_}"
    return id_


async def _fetch(gw2: GW2Client, path: str, id_: int | str) -> dict | None:
    try:
        found = (await gw2.get_many(path, [id_], STATIC_TTL)).get(id_, {})
        url = found.get("icon_big") or found.get("icon") or ""  # icon_big is the sharper profession icon
        # Only the render service, so the route can't be used to fetch other URLs.
        if not url.startswith(RENDER_URL):
            return None
        response = await gw2.http.get(url)
    except GW2Error, httpx.HTTPError:
        return None
    media_type = response.headers.get("content-type", "").split(";")[0].strip()
    if response.status_code != 200 or media_type not in TYPES:
        return None
    return {"type": media_type, "data": base64.b64encode(response.content).decode()}

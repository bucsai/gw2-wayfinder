"""Where to get items: achievements that reward them, vendors, and the wiki's hint."""

import math
import re
from collections import Counter
from typing import Any

from pydantic_ai import RunContext

from app.cache import MISS
from app.gw2 import GW2Client
from app.tools import (
    STATIC_TTL,
    WIKI_FETCHES_PER_BATCH_CALL,
    Deps,
    WikiLimitReached,
    account_get,
    coins,
    item_names,
    tool,
    wiki_counter,
)
from app.tools.account import account_achievements
from app.wiki import WikiUnavailable

REWARDS_KEY = "gw2:achievements:by_reward"
REWARDS_TTL = 2 * 24 * 3600  # rebuilt daily, see app/main.py
REPEATING = {"Daily", "Weekly", "Monthly", "Repeatable"}
OFFERS_SHOWN = 3


async def build_rewards_index(gw2: GW2Client) -> None:
    """Index achievements by the items they reward, such as precursor collections.

    Takes about a minute when the cached achievements have expired, so it runs in the background.
    Repeating achievements are left out: their rewards, such as Mystic Coins, are no way to plan for an item.
    """
    ids = await gw2.get_cached("/achievements", STATIC_TTL)
    index: dict[int, list[int]] = {}
    for a in (await gw2.get_many("/achievements", ids, STATIC_TTL)).values():
        if REPEATING & set(a.get("flags") or []):
            continue
        for r in a.get("rewards") or []:
            if r.get("type") == "Item":
                index.setdefault(r["id"], []).append(a["id"])
    gw2.cache.set(REWARDS_KEY, index, REWARDS_TTL)


def achievements_by_reward(gw2: GW2Client) -> dict[int, list[int]]:
    """Achievement ids by rewarded item id. Empty until the index is built."""
    index: Any = gw2.cache.get(REWARDS_KEY)
    return {} if index is MISS else {int(k): v for k, v in index.items()}  # JSON turns the keys into strings


def _cost(count: int, currency: str) -> str:
    return coins(count) if currency == "Coin" else f"{count:,} {currency}"


def reward_track_text(tracks: dict[str, list[str]]) -> str:
    """Such as "WvW Reward Track: Gift of Battle Item". Items on many tracks, such as Shard of Glory, get no names."""
    modes = " or ".join(sorted({m for found in tracks.values() for m in found})) or "PvP or WvW"
    if len(tracks) > 2:
        return f"{modes} Reward Tracks"
    return f"{modes} Reward Track: " + " or ".join(t.removesuffix(" Reward Track") for t in tracks)


async def currencies_by_id(gw2: GW2Client) -> dict[int, dict]:
    return await gw2.get_many("/currencies", await gw2.get_cached("/currencies", STATIC_TTL), STATIC_TTL)


def currency_ids(currencies: dict[int, dict]) -> dict[str, int]:
    """Currency ids by name. Vendor costs on the wiki use the singular of a few plural names, such as Tale of Dungeon
    Delving for Tales of Dungeon Delving, so those are added with each word ending in s made singular.
    """
    ids = {c["name"]: c["id"] for c in currencies.values()}
    for name, id_ in list(ids.items()):
        words = name.split()
        for i, word in enumerate(words):
            if word.endswith("s"):
                ids.setdefault(" ".join([*words[:i], word[:-1], *words[i + 1 :]]), id_)
    return ids


async def wallet(ctx: RunContext[Deps]) -> dict[int, int]:
    """The player's wallet by currency id. Empty without the wallet permission."""
    if not {"account", "wallet"} <= ctx.deps.session.permissions:
        return {}
    return {w["id"]: w["value"] for w in await account_get(ctx, "/account/wallet")}


async def unfinished_achievements(ctx: RunContext[Deps], ids) -> tuple[dict[int, int], dict[int, dict]]:
    """Per item id the first achievement that rewards it and is not finished, since a finished one won't give it
    again. Also the player's progress on those achievements.
    """
    rewards = achievements_by_reward(ctx.deps.gw2)
    candidates = {i: rewards[i] for i in ids if i in rewards}
    progress = {}
    if "progression" in ctx.deps.session.permissions:
        progress = await account_achievements(ctx, [a for found in candidates.values() for a in found])
    achievement_ids = {}
    for i, found in candidates.items():
        unfinished = [a for a in found if not progress.get(a, {}).get("done")]
        if unfinished:
            achievement_ids[i] = unfinished[0]
    return achievement_ids, progress


async def item_achievements(ctx: RunContext[Deps], ids, on_fetch) -> dict[int, dict]:
    """Per item id the unfinished achievement that rewards it, as {id, name, requirement, max, bits, progress}.
    Achievements missing from the API, such as Tenebral Ward Armor Collection, come from the wiki, with their
    collection's items and skins as bits. bits are as in the API: {type, id or text}. progress is the player's, if any.
    """
    gw2 = ctx.deps.gw2
    achievement_ids, progress = await unfinished_achievements(ctx, ids)
    from_api = await gw2.get_many("/achievements", achievement_ids.values(), STATIC_TTL)
    found = {}
    for i, a_id in achievement_ids.items():
        if a := from_api.get(a_id):
            # The API leaves the count out of some requirements, such as "Complete  map achievements".
            top = a["tiers"][-1]["count"] if a.get("tiers") else 1
            requirement = re.sub(r"(\w)  (\w)", rf"\1 {top} \2", a.get("requirement", ""), count=1)
            found[i] = {
                "id": a_id,
                "name": a["name"],
                "requirement": requirement,
                "max": top,
                "bits": a.get("bits") or [],
            }
    from_wiki = await ctx.deps.wiki.achievements([i for i in ids if i not in found], on_fetch)
    if from_wiki:
        # Only achievements missing from the API. The others are in the rewards index or left out of it on purpose.
        in_api = set(await gw2.get_cached("/achievements", STATIC_TTL))
        from_wiki = {i: a for i, a in from_wiki.items() if a["id"] not in in_api}
        if from_wiki and "progression" in ctx.deps.session.permissions:
            progress |= await account_achievements(ctx, [a["id"] for a in from_wiki.values()])
        for i, a in from_wiki.items():
            if not progress.get(a["id"], {}).get("done"):
                bits = [
                    {"type": "Skin", "text": t.removesuffix(" (skin)")}
                    if t.endswith(" (skin)")
                    else {"type": "Item", "text": t}
                    for t in a["collection"]
                ]
                found[i] = {"id": a["id"], "name": a["name"], "requirement": a["requirement"]}
                found[i] |= {"max": len(bits) or 1, "bits": bits}
    for a in found.values():
        a["progress"] = progress.get(a["id"], {})
    return found


def can_pay(offer: dict, units: int, wallet: dict[int, int], currency_ids: dict[str, int]) -> bool:
    return all(wallet.get(currency_ids.get(c["currency"], 0), 0) >= c["count"] * units for c in offer["cost"])


def rank_offers(
    offers: list[dict], count: int, wallet: dict[int, int], currency_ids: dict[str, int]
) -> list[tuple[dict, int]]:
    """Vendor offers with the units to buy for count items. Offers the wallet can pay come first, then offers in
    wallet currencies, by how much of the cost the wallet covers, then offers that cost items.
    """
    units = [(o, math.ceil(count / o["quantity"])) for o in offers]

    def covered(o: dict, n: int) -> float:
        return min(wallet.get(currency_ids.get(c["currency"], 0), 0) / (c["count"] * n or 1) for c in o["cost"])

    def key(offer_units):
        o, n = offer_units
        in_wallet = all(c["currency"] in currency_ids for c in o["cost"])
        return not can_pay(o, n, wallet, currency_ids), not in_wallet, -covered(o, n)

    return sorted(units, key=key)


def wallet_cost(offer: dict, units: int, currency_ids: dict[str, int]) -> Counter[int]:
    """What units of the offer cost in wallet currencies, by currency id. Costs in items are left out."""
    cost: Counter[int] = Counter()
    for c in offer["cost"]:
        if c["currency"] in currency_ids:
            cost[currency_ids[c["currency"]]] += c["count"] * units
    return cost


@tool()
async def item_sources(ctx: RunContext[Deps], ids: list[int], quantities: dict[int, int] | None = None) -> dict:
    """Find where to get items that are not crafted or bought on the Trading Post: an unfinished achievement or
    collection that rewards them, vendor offers, PvP and WvW reward tracks, and how the wiki says to get them.
    description is the in-game text, not a source, though it sometimes names one.

    Pass quantities (item id to count) to get vendor total_cost for that many and the wallet currencies needed in
    total.
    Vendor offers the player's wallet can pay come first.
    """
    gw2, wiki = ctx.deps.gw2, ctx.deps.wiki
    quantities = quantities or {}
    on_fetch = wiki_counter(ctx.deps, WIKI_FETCHES_PER_BATCH_CALL)
    notes = []
    try:
        offers = await wiki.vendor_offers(ids, on_fetch)
        tracks = await wiki.reward_tracks(ids, on_fetch)
        hints = await wiki.items(ids, on_fetch)  # cached by vendor_offers
    except WikiLimitReached, WikiUnavailable:
        # Finished batches are cached, so the next call continues from here.
        offers, tracks, hints = {}, {}, {}
        notes.append("Vendors, reward tracks and wiki hints are missing for now. Asking again later fills them in.")

    achievement_ids, progress = await unfinished_achievements(ctx, ids)
    achievements = await gw2.get_many("/achievements", achievement_ids.values(), STATIC_TTL)
    have = await wallet(ctx)
    currencies = await currencies_by_id(gw2)
    ids_by_name = currency_ids(currencies)

    names = await item_names(gw2, ids)
    needed: Counter[int] = Counter()
    rows = []
    for i in ids:
        count = quantities.get(i, 1)
        row: dict[str, Any] = {"item": names.get(i, i), "id": i}
        if i in quantities:
            row["quantity"] = count
        if i in achievement_ids:
            a_id = achievement_ids[i]
            row["achievement"] = {"name": achievements.get(a_id, {}).get("name"), "id": a_id}
            if a_id in progress:
                row["achievement"]["progress"] = f"{progress[a_id].get('current', 0)}/{progress[a_id].get('max', '?')}"
        if i in offers:
            cost_key = "total_cost" if i in quantities else "cost"  # for the whole quantity, not each
            ranked = rank_offers(offers[i], count, have, ids_by_name)
            row["vendors"] = [
                {
                    "vendors": o["vendors"][:3],
                    cost_key: ", ".join(_cost(c["count"] * units, c["currency"]) for c in o["cost"]),
                    "wallet_can_pay": can_pay(o, units, have, ids_by_name),
                }
                for o, units in ranked[:OFFERS_SHOWN]
            ]
            if i in quantities and i not in achievement_ids:
                needed += wallet_cost(*ranked[0], ids_by_name)
        if i in tracks:
            row["reward_track"] = reward_track_text(tracks[i])
        if i in hints:
            h = hints[i]
            row |= {"how": h["hint"]} if h["hint"] else {}
            row |= {"description": h["description"]} if h["description"] else {}
            row["wiki_page"] = h["title"]
        rows.append(row)

    result: dict[str, Any] = {"items": rows}
    if notes:
        result["notes"] = notes
    if needed:
        result["wallet_needed_for_first_offers"] = [
            {
                "currency": currencies[c]["name"],
                "need": coins(n) if c == 1 else n,
                **({"have": coins(have.get(c, 0)) if c == 1 else have.get(c, 0)} if have else {}),
            }
            for c, n in needed.items()
        ]
    return result

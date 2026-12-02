"""Where to get items: achievements that reward them, vendors, and the wiki's hint."""

import math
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


@tool()
async def item_sources(ctx: RunContext[Deps], ids: list[int], quantities: dict[int, int] | None = None) -> dict:
    """Find where to get items that are not crafted or bought on the Trading Post: an unfinished achievement or
    collection that rewards them, vendor offers, and how the wiki says to get them. description is the in-game text,
    not a source, though it sometimes names one.

    Pass quantities (item id to count) to get vendor total_cost for that many and the wallet currencies needed in
    total.
    Vendor offers the player's wallet can pay come first.
    """
    gw2, wiki, permissions = ctx.deps.gw2, ctx.deps.wiki, ctx.deps.session.permissions
    quantities = quantities or {}
    on_fetch = wiki_counter(ctx.deps, WIKI_FETCHES_PER_BATCH_CALL)
    notes = []
    try:
        offers = await wiki.vendor_offers(ids, on_fetch)
        hints = await wiki.items(ids, on_fetch)  # cached by vendor_offers
    except WikiLimitReached, WikiUnavailable:
        # Finished batches are cached, so the next call continues from here.
        offers, hints = {}, {}
        notes.append("Vendors and wiki hints are missing for now. Asking again later fills them in.")

    rewards = achievements_by_reward(gw2)
    candidates = {i: rewards[i] for i in ids if i in rewards}
    progress = {}
    if "progression" in permissions:
        progress = await account_achievements(ctx, [a for found in candidates.values() for a in found])
    # A finished achievement won't give the item again.
    achievement_ids = {}
    for i, found in candidates.items():
        unfinished = [a for a in found if not progress.get(a, {}).get("done")]
        if unfinished:
            achievement_ids[i] = unfinished[0]
    achievements = await gw2.get_many("/achievements", achievement_ids.values(), STATIC_TTL)

    wallet = {}
    if {"account", "wallet"} <= permissions:
        wallet = {w["id"]: w["value"] for w in await account_get(ctx, "/account/wallet")}
    currencies = await gw2.get_many("/currencies", await gw2.get_cached("/currencies", STATIC_TTL), STATIC_TTL)
    currency_by_name = {c["name"]: c["id"] for c in currencies.values()}

    def can_pay(cost: list[dict], units: int) -> bool:
        return all(wallet.get(currency_by_name.get(c["currency"], 0), 0) >= c["count"] * units for c in cost)

    def in_wallet(cost: list[dict]) -> bool:
        return all(c["currency"] in currency_by_name for c in cost)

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
            units = {id(o): math.ceil(count / o["quantity"]) for o in offers[i]}
            cost_key = "total_cost" if i in quantities else "cost"  # for the whole quantity, not each
            # Offers the wallet can pay, then offers in wallet currencies, then offers that cost items.
            ranked = sorted(offers[i], key=lambda o: (not can_pay(o["cost"], units[id(o)]), not in_wallet(o["cost"])))
            row["vendors"] = [
                {
                    "vendors": o["vendors"][:3],
                    cost_key: ", ".join(_cost(c["count"] * units[id(o)], c["currency"]) for c in o["cost"]),
                    "wallet_can_pay": can_pay(o["cost"], units[id(o)]),
                }
                for o in ranked[:OFFERS_SHOWN]
            ]
            if i in quantities and i not in achievement_ids:
                for c in ranked[0]["cost"]:
                    if c["currency"] in currency_by_name:
                        needed[currency_by_name[c["currency"]]] += c["count"] * units[id(ranked[0])]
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
                **({"have": coins(wallet.get(c, 0)) if c == 1 else wallet.get(c, 0)} if wallet else {}),
            }
            for c, n in needed.items()
        ]
    return result

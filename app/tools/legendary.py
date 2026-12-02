"""Legendary crafting planner."""

from typing import Any

from app.cache import MISS
from app.gw2 import GW2Client
from app.tools import STATIC_TTL

REWARDS_KEY = "gw2:achievements:by_reward"
REWARDS_TTL = 2 * 24 * 3600  # rebuilt daily, see app/main.py
REPEATING = {"Daily", "Weekly", "Monthly", "Repeatable"}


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

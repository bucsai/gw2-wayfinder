"""Legendary crafting planner: a deferred capability with the recipe tree expander and how to use it with other tools.

The expander works out what is still needed, as a checklist, from the account on every call.
Owned items are taken top-down from one pool: an owned gift covers its whole subtree, and no item counts twice.
"""

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from pydantic_ai import RunContext, Tool
from pydantic_ai.capabilities import Capability

from app.gw2 import GW2Client
from app.tools import (
    PRICE_TTL,
    STATIC_TTL,
    WIKI_FETCHES_PER_BATCH_CALL,
    Deps,
    WikiLimitReached,
    account_get,
    find_recipes,
    item_names,
    tool,
    wiki_counter,
)
from app.tools.account import owned_items
from app.wiki import WikiClient, WikiUnavailable

MAX_DEPTH = 10


@dataclass
class Step:
    depth: int
    action: str = ""  # craft, forge, buy or get
    recipe: dict | None = None  # {craft, output, ingredients: [{type, id, count}]}
    need: int = 0
    have: int = 0  # taken from the pool for this step


@dataclass
class Plan:
    steps: dict[int, Step] = field(default_factory=dict)
    currencies: Counter[int] = field(default_factory=Counter)  # currency id -> amount needed by recipes
    wiki_incomplete: bool = False


async def _recipes(gw2: GW2Client, wiki: WikiClient, ids: list[int], forge_ids: list[int], plan: Plan, on_fetch):
    """The first usable recipe per item: from the API, else the first Mystic Forge recipe on the wiki for forge_ids."""
    recipes = {}
    for i, found in (await find_recipes(gw2, ids)).items():
        r = found[0]
        recipes[i] = {
            "craft": " or ".join(r["disciplines"]) + f" {r['min_rating']}",
            "output": r["output_item_count"],
            "ingredients": [x for x in r["ingredients"] if x["type"] in ("Item", "Currency")],
        }
    try:
        forge = await wiki.forge_recipes([i for i in forge_ids if i not in recipes], on_fetch)
    except WikiLimitReached, WikiUnavailable:
        plan.wiki_incomplete = True
        forge = {}
    for i, found in forge.items():
        # Skip recipes that use their own output, such as 1 Obsidian Shard and more into 3.
        usable = [r for r in found if all(x["id"] != i for x in r["ingredients"])]
        if usable:
            ingredients = [{"type": "Item", **x} for x in usable[0]["ingredients"]]
            recipes[i] = {"craft": "Mystic Forge", "output": usable[0]["output"], "ingredients": ingredients}
    return recipes


async def expand(gw2: GW2Client, wiki: WikiClient, item_id: int, pool: Counter[int], on_fetch) -> Plan:
    """Walk the recipe tree level by level, so each level needs one batched wiki query.

    The item itself is always made. Tradable parts are bought, unless the player owns something to craft them from.
    Parts that can be neither made nor bought are left to get.
    """
    plan = Plan()
    level: Counter[int] = Counter({item_id: 1})
    for depth in range(MAX_DEPTH + 1):
        ids = list(level)
        prices = await gw2.get_many("/commerce/prices", ids, PRICE_TTL)
        buyable = {i for i, p in prices.items() if p["sells"]["quantity"]}
        # Bought parts don't need their Mystic Forge recipe, which keeps wiki requests down.
        forge_ids = [i for i in ids if i == item_id or i not in buyable]
        recipes = await _recipes(gw2, wiki, ids, forge_ids, plan, on_fetch)
        below: Counter[int] = Counter()
        for id_, need in level.items():
            step = plan.steps.setdefault(id_, Step(depth))
            step.depth = max(step.depth, depth)
            take = min(pool[id_], need)
            pool[id_] -= take
            step.need += need
            step.have += take
            missing = need - take
            if not missing:
                continue
            if not step.action:
                recipe = recipes.get(id_)
                owns_ingredient = recipe and any(pool[x["id"]] for x in recipe["ingredients"] if x["type"] == "Item")
                if recipe and depth < MAX_DEPTH and (id_ == item_id or id_ not in buyable or owns_ingredient):
                    step.action, step.recipe = ("forge" if recipe["craft"] == "Mystic Forge" else "craft"), recipe
                else:
                    step.action = "buy" if id_ in buyable else "get"
            if step.recipe:
                crafts = math.ceil(missing / step.recipe["output"])
                for x in step.recipe["ingredients"]:
                    counter = plan.currencies if x["type"] == "Currency" else below
                    counter[x["id"]] += x["count"] * crafts
        if not below:
            break
        level = below
    return plan


PLANNER_TOOLS: list[Tool[Deps]] = []


@tool(into=PLANNER_TOOLS)
async def plan_legendary(ctx: RunContext[Deps], item_id: int) -> dict:
    """Plan what the player still needs to make an item, usually a legendary, as a checklist worked out from the
    account. Call it again to check progress.

    item_id is the item's id. Steps are in the order to do them, done steps included, each with have and need.
    to_buy and to_get map item ids to the missing counts, ready to pass as quantities to get_prices and item_sources.
    """
    gw2, wiki, permissions = ctx.deps.gw2, ctx.deps.wiki, ctx.deps.session.permissions
    root = (await gw2.get_many("/items", [item_id], STATIC_TTL)).get(item_id)
    if not root:
        return {"error": f"Unknown item id {item_id}."}

    pool: Counter[int] = Counter()
    if {"account", "inventories"} <= permissions:
        for (id_, _), count in (await owned_items(ctx)).items():
            pool[id_] += count
    plan = await expand(gw2, wiki, item_id, pool, wiki_counter(ctx.deps, WIKI_FETCHES_PER_BATCH_CALL))

    names = await item_names(gw2, plan.steps)
    do = {"forge": "Combine in the Mystic Forge", "buy": "Buy on the Trading Post", "get": "Get, see item_sources"}
    rows, missing = [], {"buy": {}, "get": {}}
    for id_, s in sorted(plan.steps.items(), key=lambda kv: (-kv[1].depth, kv[1].action in ("craft", "forge"))):
        row: dict[str, Any] = {"done": s.have >= s.need, "item": names.get(id_, id_), "id": id_}
        row |= {"have": s.have, "need": s.need}
        if s.recipe and s.action == "craft":
            row["do"] = f"Craft ({s.recipe['craft']})"
        elif s.action:
            row["do"] = do[s.action]
        if s.action in missing and s.need > s.have:
            missing[s.action][id_] = s.need - s.have
        rows.append(row)

    result: dict[str, Any] = {"item": root["name"], "id": item_id, "steps": rows}
    result |= {"to_buy": missing["buy"], "to_get": missing["get"]}
    if plan.currencies:
        currencies = await gw2.get_many("/currencies", plan.currencies, STATIC_TTL)
        result["currencies_for_recipes"] = [
            {"currency": currencies.get(c, {}).get("name", c), "need": n} for c, n in plan.currencies.items()
        ]
    if {"account", "inventories", "unlocks"} <= permissions:
        armory = await account_get(ctx, "/account/legendaryarmory")
        result["in_legendary_armory"] = any(e["id"] == item_id for e in armory)
    notes = []
    if "inventories" not in permissions:
        notes.append("The API key lacks the inventories permission, so owned items are not counted.")
    if plan.wiki_incomplete:
        notes.append("Some Mystic Forge recipes could not be read from the wiki. Asking again later fills them in.")
    if notes:
        result["notes"] = notes
    return result


INSTRUCTIONS = """\
To plan a legendary or check progress on one:

1. Call plan_legendary with the item id. Find the id on the wiki first if no tool result gave it.
2. Then, in one step, call get_prices with the ids and quantities from to_buy, and item_sources with the ids and \
quantities from to_get. Skip a call when its map is empty.
3. Show the plan as a markdown task list in the order of the steps: - [x] for done, - [ ] for open. Write have/need \
on each line, with the price or where to get it. Collapse many done steps into one line, such as "- [x] 12 \
materials done".
4. Then give the Trading Post total from get_prices totals: buying instantly costs the sell total, buy orders \
cost the buy total. Then the wallet currencies needed, from item_sources. Vendor total_cost is for the whole \
quantity, not each.

When the player comes back or asks about progress, run these steps again. If an earlier plan is in the chat, say \
what changed since then.
"""

capability = Capability(
    id="legendary_planner",
    description="Plan making a legendary item as a checklist of what the player still needs, and check progress on it.",
    instructions=INSTRUCTIONS,
    tools=PLANNER_TOOLS,
    defer_loading=True,
)

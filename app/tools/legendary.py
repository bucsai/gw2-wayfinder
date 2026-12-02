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
GIFT_RARITIES = {"Exotic", "Ascended", "Legendary"}


@dataclass
class Step:
    action: str = ""  # craft, forge, exchange, buy or get
    recipe: dict | None = None  # {action, source, output, ingredients: [{type, id, count}]}
    need: int = 0
    have: int = 0  # taken from the pool for this step


@dataclass
class Plan:
    steps: dict[int, Step] = field(default_factory=dict)
    currencies: Counter[int] = field(default_factory=Counter)  # currency id -> amount needed by recipes
    wiki_incomplete: bool = False


def _is_gift(item: dict) -> bool:
    """Gifts and similar legendary parts, such as Gift of Reality. Materials such as Chromatic Sap are Basic."""
    return item.get("type") == "CraftingMaterial" and item.get("rarity") in GIFT_RARITIES


async def _recipes(gw2: GW2Client, wiki: WikiClient, ids: list[int], wiki_ids: list[int], plan: Plan, on_fetch):
    """The first usable recipe per item: from the API, else for wiki_ids the first Mystic Forge recipe on the wiki,
    else for gifts the first vendor offer paid only with items, which works like a recipe.
    """
    recipes = {}
    for i, found in (await find_recipes(gw2, ids)).items():
        r = found[0]
        recipes[i] = {
            "action": "craft",
            "source": " or ".join(r["disciplines"]) + f" {r['min_rating']}",
            "output": r["output_item_count"],
            "ingredients": [x for x in r["ingredients"] if x["type"] in ("Item", "Currency")],
        }

    def add(i: int, action: str, source: str, output: int, ingredients: list[dict]) -> None:
        # Skip recipes that use their own output, such as 1 Obsidian Shard and more into 3.
        if i not in recipes and all(x["id"] != i for x in ingredients):
            ingredients = [{"type": "Item", **x} for x in ingredients]
            recipes[i] = {"action": action, "source": source, "output": output, "ingredients": ingredients}

    try:
        for i, found in (await wiki.forge_recipes([i for i in wiki_ids if i not in recipes], on_fetch)).items():
            for r in found:
                add(i, "forge", "Mystic Forge", r["output"], r["ingredients"])
        # Vendor exchanges count only for gifts. For other items they convert between materials that are farmed.
        items = await gw2.get_many("/items", wiki_ids, STATIC_TTL)
        gifts = [i for i in wiki_ids if i not in recipes and _is_gift(items.get(i, {}))]
        offers = await wiki.vendor_offers(gifts, on_fetch)
        currencies = await gw2.get_many("/currencies", await gw2.get_cached("/currencies", STATIC_TTL), STATIC_TTL)
        in_wallet = {c["name"] for c in currencies.values()}  # some, such as Spirit Shard, also have an item page
        names = {c["currency"] for found in offers.values() for o in found for c in o["cost"]} - in_wallet
        item_ids = await wiki.item_ids(names, on_fetch)
    except WikiLimitReached, WikiUnavailable:
        plan.wiki_incomplete = True
        return recipes
    for i, found in offers.items():
        for o in found:
            if all(c["currency"] in item_ids for c in o["cost"]):
                ingredients = [{"id": item_ids[c["currency"]], "count": c["count"]} for c in o["cost"]]
                add(i, "exchange", o["vendors"][0], o["quantity"], ingredients)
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
        # Bought parts don't need a recipe from the wiki, which keeps wiki requests down.
        wiki_ids = [i for i in ids if i == item_id or i not in buyable]
        recipes = await _recipes(gw2, wiki, ids, wiki_ids, plan, on_fetch)
        below: Counter[int] = Counter()
        for id_, need in level.items():
            step = plan.steps.setdefault(id_, Step())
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
                    step.action, step.recipe = recipe["action"], recipe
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


def tree_order(plan: Plan, item_id: int) -> dict[int, int]:
    """Step ids with their level in the recipe tree, each item before its ingredients. An ingredient used in several
    parts is listed under the first one.
    """
    order: dict[int, int] = {}
    seen: set[int] = set()

    def visit(id_: int, level: int) -> None:
        if id_ in seen or id_ not in plan.steps:
            return
        seen.add(id_)
        order[id_] = level
        recipe = plan.steps[id_].recipe
        for x in recipe["ingredients"] if recipe else []:
            if x["type"] == "Item":
                visit(x["id"], level + 1)

    visit(item_id, 0)
    return order


PLANNER_TOOLS: list[Tool[Deps]] = []


@tool(into=PLANNER_TOOLS)
async def plan_legendary(ctx: RunContext[Deps], item_id: int) -> dict:
    """Plan what the player still needs to make an item, usually a legendary, as a checklist worked out from the
    account. Call it again to check progress.

    item_id is the item's id. Steps are a tree: the item first, then each part followed by its ingredients, done
    steps included, each with have, need and missing. indent is the markdown list indent for the step's level.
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
    do = {
        "craft": "Craft ({})",
        "forge": "Combine in the Mystic Forge",
        "exchange": "Exchange the ingredients at a vendor ({})",
        "buy": "Buy on the Trading Post",
        "get": "Get, see item_sources",
    }
    rows, missing = [], {"buy": {}, "get": {}}
    for id_, level in tree_order(plan, item_id).items():
        s = plan.steps[id_]
        row: dict[str, Any] = {"indent": "  " * level, "done": s.have >= s.need}
        row |= {"item": names.get(id_, id_), "id": id_}
        row |= {"have": s.have, "need": s.need, "missing": max(0, s.need - s.have)}
        if s.action:
            row["do"] = do[s.action].format(s.recipe["source"] if s.recipe else "")
        if s.action in missing and row["missing"]:
            missing[s.action][id_] = row["missing"]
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
        notes.append("Some recipes could not be read from the wiki. Asking again later fills them in.")
    if notes:
        result["notes"] = notes
    return result


INSTRUCTIONS = """\
To plan a legendary or check progress on one:

1. Call plan_legendary with the item id. Find the id on the wiki first if no tool result gave it.
2. Then, in one step, call get_prices with the ids and quantities from to_buy, and item_sources with the ids and \
quantities from to_get. Skip a call when its map is empty.
3. Show the plan as one nested task list, one line per step in the given order, with nothing between the lines. \
Each line is its indent exactly as given, then "- [x] " if done or "- [ ] " if not, then the item's icon and name, \
have/need, and how: "Buy on the Trading Post" followed by the item's sell_total from get_prices, the first vendor or \
source with its total_cost from item_sources, or the discipline, Mystic Forge or vendor to make it with. Every line \
to buy or get shows its cost. For example:
- [ ] ![](/icons/item/30689.png) Eternity · 0/1 · Mystic Forge
  - [x] ![](/icons/item/30690.png) Twilight · 1/1 · Done
  - [ ] ![](/icons/item/19675.png) Mystic Clover · 7/77 · Mystic Forge
    - [ ] ![](/icons/item/19976.png) Mystic Coin · 20/77 · Buy on the Trading Post, 45g 12s
Keep done steps in place so progress shows. Don't group, reorder or estimate lines, and don't use a table or code \
block for the list.
4. Then a totals table: the Trading Post cost from get_prices totals (buying instantly costs the sell total, buy \
orders cost the buy total), then each wallet currency needed from item_sources with need and have. Vendor total_cost \
is for the whole quantity, not each.
5. Add nothing else after the totals, no comments on the lines. Don't refer to tool results: the player only sees \
your answer.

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

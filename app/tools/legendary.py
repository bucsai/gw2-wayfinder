"""Legendary crafting planner: a deferred capability with the recipe tree expander and how to use it with other tools.

The expander works out what is still needed, as a checklist, from the account on every call.
Owned items are taken top-down from one pool: an owned gift covers its whole subtree, and no item counts twice.
"""

import math
from collections import Counter
from collections.abc import Awaitable, Callable, Container
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic_ai import RunContext, Tool, ToolReturn
from pydantic_ai.capabilities import Capability

from app.gw2 import GW2Client
from app.tools import (
    PRICE_TTL,
    STATIC_TTL,
    WIKI_FETCHES_PER_BATCH_CALL,
    Deps,
    WikiLimitReached,
    account_get,
    coins,
    find_recipes,
    tool,
    wiki_counter,
)
from app.tools.account import owned_items
from app.tools.sources import (
    currencies_by_id,
    currency_ids,
    item_achievements,
    rank_offers,
    reward_track_text,
    wallet,
)
from app.wiki import WikiClient, WikiUnavailable

MAX_DEPTH = 10
GIFT_RARITIES = {"Exotic", "Ascended", "Legendary"}
GEAR = {"Weapon", "Armor", "Trinket", "Back"}  # item types of parts such as precursors, which get their own quest
COIN = 1  # currency id of gold, silver and copper
MODES = ("fast", "cheap")  # fast: instant buy, buy tradable parts. cheap: buy orders, craft when cheaper.
MADE = ("craft", "forge", "exchange")  # recipe actions that make an item, each a quest in the widget
HOW = {"craft": "Craft: {}", "forge": "Mystic Forge", "exchange": "Exchange: {}", "vendor": "Vendor: {}"}
ACHIEVEMENT_LEFT_SHOWN = 10
SOURCES = {19677: "World Completion: Central Tyria"}  # items to get that the wiki data has no source for
CHANCE_NOTE = (
    "Some Mystic Forge steps give their output only by chance, such as Mystic Clovers. Their ingredient counts and "
    "costs are averages."
)


@dataclass
class Step:
    action: str = ""  # craft, forge, exchange, vendor, buy or get
    recipe: dict | None = None  # {action, source, output, ingredients: [{type, id, count}]}
    need: int = 0
    have: int = 0  # taken from the pool for this step


@dataclass
class Plan:
    steps: dict[int, Step] = field(default_factory=dict)
    # How much each made item uses of each ingredient: (item id, "Item" or "Currency", ingredient id) -> count
    uses: Counter[tuple[int, str, int]] = field(default_factory=Counter)
    sheets: set[int] = field(default_factory=set)  # recipe sheets to learn recipes from
    wiki_incomplete: bool = False


def _by_chance(recipe: dict | None) -> bool:
    """Chance-based forge recipes have their average output, such as 0.31."""
    return bool(recipe) and recipe["output"] != int(recipe["output"])


def _same_name(name: str) -> str:
    """The name in lower case and with straight apostrophes, such as aurene's scale."""
    return name.strip().replace("’", "'").lower()


def _unit_price(p: dict | None, mode: str) -> int:
    """The Trading Post price of one item. Without buy orders, a buy order costs as much as buying instantly."""
    if not p:
        return 0
    return p["buys"]["unit_price"] if mode == "cheap" and p["buys"]["unit_price"] else p["sells"]["unit_price"]


def _cheaper_to_craft(recipe: dict, price: dict, prices: dict[int, dict], mode: str) -> bool:
    """Whether a recipe's ingredients cost less on the Trading Post than its output. Ingredients that can't be bought
    rule it out.
    """
    cost = 0
    for x in recipe["ingredients"]:
        p = prices.get(x["id"]) if x["type"] == "Item" else None
        if not p or not p["sells"]["quantity"]:
            return False
        cost += _unit_price(p, mode) * x["count"]
    return cost < _unit_price(price, mode) * recipe["output"]


def _is_gift(item: dict) -> bool:
    """Gifts and similar legendary parts, such as Gift of Reality. Materials such as Chromatic Sap are Basic."""
    return item.get("type") == "CraftingMaterial" and item.get("rarity") in GIFT_RARITIES


async def _recipes(gw2: GW2Client, wiki: WikiClient, ids: list[int], wiki_ids: list[int], plan: Plan, on_fetch):
    """The first usable recipe per item: from the API, else for wiki_ids the Mystic Forge recipe on the wiki with the
    lowest expected cost, else for gifts the first vendor offer paid only with items, which works like a recipe.
    """
    recipes = {}
    for i, found in (await find_recipes(gw2, ids)).items():
        r = found[0]
        recipes[i] = {
            "action": "craft",
            "source": " or ".join(r["disciplines"]) + f" {r['min_rating']}",
            "output": r["output_item_count"],
            "ingredients": [x for x in r["ingredients"] if x["type"] in ("Item", "Currency")],
            "id": r["id"],
            "from_sheet": "LearnedFromItem" in r.get("flags", []),
        }

    def add(i: int, action: str, source: str, output: int, ingredients: list[dict]) -> None:
        # Skip recipes that use their own output, such as 1 Obsidian Shard and more into 3.
        if i not in recipes and all(x["id"] != i for x in ingredients):
            ingredients = [{"type": "Item", **x} for x in ingredients]
            recipes[i] = {"action": action, "source": source, "output": output, "ingredients": ingredients}

    try:
        forge = await wiki.forge_recipes([i for i in wiki_ids if i not in recipes], on_fetch)
        choices = [x["id"] for found in forge.values() if len(found) > 1 for r in found for x in r["ingredients"]]
        prices = await gw2.get_many("/commerce/prices", choices, PRICE_TTL)

        def expected_cost(r: dict) -> tuple[int, float]:
            """Trading Post cost per item made. Recipes with ingredients that can't be bought come last."""
            sells = {x["id"]: prices.get(x["id"], {}).get("sells", {}) for x in r["ingredients"]}
            unbuyable = sum(not s.get("quantity") for s in sells.values())
            cost = sum(sells[x["id"]].get("unit_price", 0) * x["count"] for x in r["ingredients"])
            return unbuyable, cost / r["output"]

        for i, found in forge.items():
            for r in sorted(found, key=expected_cost):
                add(i, "forge", "Mystic Forge", r["output"], r["ingredients"])
        # Vendor exchanges count only for gifts. For other items they convert between materials that are farmed.
        items = await gw2.get_many("/items", wiki_ids, STATIC_TTL)
        gifts = [i for i in wiki_ids if i not in recipes and _is_gift(items.get(i, {}))]
        offers = await wiki.vendor_offers(gifts, on_fetch)
        in_wallet = {
            c["name"] for c in (await currencies_by_id(gw2)).values()
        }  # some, such as Spirit Shard, also have an item page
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


async def _vendor_recipes(
    gw2: GW2Client,
    wiki: WikiClient,
    missing: dict[int, int],
    wallet: dict[int, int],
    above: dict[int, set[int]],
    on_fetch,
) -> dict[int, dict]:
    """The vendor offer per item, ranked by the wallet as in item_sources, as a recipe with the wallet currencies and
    items it costs as ingredients. Offers paid with the item or an item it is a part of are skipped, since they loop.
    Item costs whose page the wiki can't match are left out.
    """
    offers = await wiki.vendor_offers(list(missing), on_fetch)
    ids_by_name = currency_ids(await currencies_by_id(gw2))
    names = {c["currency"] for found in offers.values() for o in found for c in o["cost"]} - ids_by_name.keys()
    item_ids = await wiki.item_ids(names, on_fetch) if names else {}
    recipes = {}
    for i, found in offers.items():
        loops = above.get(i, set()) | {i}
        usable = [o for o in found if not any(item_ids.get(c["currency"]) in loops for c in o["cost"])]
        if not usable:
            continue
        offer, _ = rank_offers(usable, missing[i], wallet, ids_by_name)[0]
        ingredients = [
            {"type": "Currency", "id": ids_by_name[c["currency"]], "count": c["count"]}
            if c["currency"] in ids_by_name
            else {"type": "Item", "id": item_ids[c["currency"]], "count": c["count"]}
            for c in offer["cost"]
            if c["currency"] in ids_by_name or c["currency"] in item_ids
        ]
        # Some vendors are wiki subpages, such as Dungeon Armor and Weapons/Crucible of Eternity.
        vendor = min(offer["vendors"], key=lambda v: "/" in v)
        recipes[i] = {"action": "vendor", "source": vendor, "output": offer["quantity"], "ingredients": ingredients}
    return recipes


async def expand(
    gw2: GW2Client,
    wiki: WikiClient,
    item_id: int,
    pool: Counter[int],
    on_fetch,
    mode: str = "fast",
    known: Container[int] = (),
    wallet: dict[int, int] | None = None,
    elsewhere: Callable[[list[int]], Awaitable[Container[int]]] | None = None,
) -> Plan:
    """Walk the recipe tree level by level, so each level needs one batched wiki query.

    The item itself is always made. Tradable parts are bought, unless in the cheap mode the player owns something to
    craft them from or their ingredients cost less at buy-order prices. Parts that can be neither made nor bought are
    bought from a vendor, with the items the vendor wants as parts, unless elsewhere returns them as gotten another
    way. Other parts are left to get.
    A crafted part whose recipe is learned from a recipe sheet and not in known recipe ids gets the sheet as a part,
    once per plan.
    """
    plan = Plan()
    above: dict[int, set[int]] = {}  # the items each item is a part of, to skip vendor offers that loop
    level: Counter[int] = Counter({item_id: 1})
    for depth in range(MAX_DEPTH + 1):
        ids = list(level)
        prices = await gw2.get_many("/commerce/prices", ids, PRICE_TTL)
        buyable = {i for i, p in prices.items() if p["sells"]["quantity"]}
        # Bought parts don't need a recipe from the wiki, which keeps wiki requests down.
        wiki_ids = [i for i in ids if i == item_id or i not in buyable]
        recipes = await _recipes(gw2, wiki, ids, wiki_ids, plan, on_fetch)
        ingredients = [
            x["id"] for i in buyable if i in recipes for x in recipes[i]["ingredients"] if x["type"] == "Item"
        ]
        ingredient_prices = await gw2.get_many("/commerce/prices", ingredients, PRICE_TTL)
        below: Counter[int] = Counter()
        to_learn: dict[int, int] = {}  # recipe id -> crafted item id
        missing_at: dict[int, int] = {}
        to_get: list[int] = []
        for id_, need in level.items():
            step = plan.steps.setdefault(id_, Step())
            take = min(pool[id_], need)
            pool[id_] -= take
            step.need += need
            step.have += take
            missing_at[id_] = missing = need - take
            if not missing:
                # Owned parts that can't be bought keep their recipe, so the quest log shows them as done quests.
                if not step.recipe and id_ not in buyable and id_ in recipes:
                    step.recipe = recipes[id_]
                continue
            if not step.action:
                recipe = recipes.get(id_)
                if (
                    recipe
                    and depth < MAX_DEPTH
                    and (
                        id_ == item_id
                        or id_ not in buyable
                        or (
                            mode == "cheap"
                            and (
                                any(pool[x["id"]] for x in recipe["ingredients"] if x["type"] == "Item")
                                or _cheaper_to_craft(recipe, prices[id_], ingredient_prices, mode)
                            )
                        )
                    )
                ):
                    step.action, step.recipe = recipe["action"], recipe
                    if recipe.get("from_sheet") and recipe["id"] not in known:
                        to_learn[recipe["id"]] = id_
                else:
                    step.action = "buy" if id_ in buyable else "get"
                    if step.action == "get":
                        to_get.append(id_)
        if to_get and depth < MAX_DEPTH:
            try:
                skip = await elsewhere(to_get) if elsewhere else ()
                missing = {i: missing_at[i] for i in to_get if i not in skip}
                vendor = await _vendor_recipes(gw2, wiki, missing, wallet or {}, above, on_fetch) if missing else {}
            except WikiLimitReached, WikiUnavailable:
                vendor, plan.wiki_incomplete = {}, True
            for i, recipe in vendor.items():
                plan.steps[i].action, plan.steps[i].recipe = "vendor", recipe
        for id_ in level:
            step, missing = plan.steps[id_], missing_at[id_]
            if missing and step.recipe:
                # Rounded first, so that 31 / 0.31 makes 100 combines, not 101.
                crafts = math.ceil(round(missing / step.recipe["output"], 6))
                for x in step.recipe["ingredients"]:
                    plan.uses[id_, x["type"], x["id"]] += x["count"] * crafts
                    if x["type"] == "Item":
                        below[x["id"]] += x["count"] * crafts
                        above.setdefault(x["id"], set()).update(above.get(id_, set()) | {id_})
        try:
            sheets = await wiki.recipe_sheets(list(to_learn), on_fetch) if to_learn else {}
        except WikiLimitReached, WikiUnavailable:
            sheets, plan.wiki_incomplete = {}, True
        for recipe_id, sheet in sheets.items():
            # One sheet can teach several recipes.
            if sheet not in plan.sheets:
                plan.sheets.add(sheet)
                plan.uses[to_learn[recipe_id], "Item", sheet] += 1
                below[sheet] += 1
        if not below:
            break
        level = below
    return plan


def tree(plan: Plan, item_id: int) -> dict:
    """The steps as a tree of {id, need, have, currencies, parts}. An item used by several parts is listed under
    each with its share. Owned items go to the first places that need them, and each place of a made item gets its
    share of the ingredients by how many of it are still missing there. currencies are the recipe's own.
    """
    have_left = {i: s.have for i, s in plan.steps.items()}
    missing_left = {i: s.need - s.have for i, s in plan.steps.items()}
    uses_left = plan.uses.copy()

    def node(id_: int, need: int) -> dict:
        s = plan.steps[id_]
        have = min(have_left[id_], need)
        have_left[id_] -= have
        missing = need - have
        parts, currencies = [], Counter[int]()
        if missing and s.recipe:
            # The recipe's ingredients, and its recipe sheet if it needs one.
            for key in [k for k in plan.uses if k[0] == id_]:
                _, type_, part = key
                # The last place takes what is left, so the shares add up.
                share = (
                    uses_left[key] if missing >= missing_left[id_] else plan.uses[key] * missing // (s.need - s.have)
                )
                uses_left[key] -= share
                if not share:
                    continue
                if type_ == "Currency":
                    currencies[part] += share
                elif part in plan.steps:
                    parts.append(node(part, share))
        missing_left[id_] -= missing
        return {"id": id_, "need": need, "have": have, "currencies": currencies, "parts": parts}

    return node(item_id, plan.steps[item_id].need)


def quests(root: dict) -> list[dict]:
    """The made places and gear parts of a widget tree as quests, in recipe order with parts first. A quest's
    objectives are what it takes: items to buy or get, the items a vendor wants before its offer, parts from other
    quests, then making it. A gear part, such as a precursor, is a quest of getting it. A part from an unfinished
    achievement is a quest of completing it, with what the achievement asks for. Costs are the objectives' own,
    so the quests add up to the totals. A quest waiting on another quest is locked.
    """
    found: list[dict] = []

    def objectives(parts: list[dict], as_parts: bool = True) -> list[dict]:
        steps = []
        for p in parts:
            o = {"id": p["id"], "name": p["name"], "have": p["have"], "need": p["need"]}
            if as_parts and (p["make"] or p["gear"] or p["done"] or p.get("achievement")):
                steps.append(o | {"kind": "part"})
            elif p["how"].startswith("Vendor: "):
                # The items the vendor wants come first, then the offer at its own cost.
                steps += objectives(p["parts"])
                own = Counter(p["cost"]) - sum((Counter(x["cost"]) for x in p["parts"]), Counter())
                steps.append(o | {"kind": "vendor", "where": p["how"].removeprefix("Vendor: "), "cost": dict(own)})
            elif p["how"] == "Trading Post":
                steps.append(o | {"kind": "buy", "cost": p["cost"]})
            else:
                steps.append(o | {"kind": "get", "where": "" if p["how"] == "Get" else p["how"]})
        return steps

    def visit(n: dict) -> None:
        for p in n["parts"]:
            visit(p)
        if achievement := n.get("achievement"):
            steps = achievement["objectives"]
            n = n | {"make": "achievement", "source": achievement["name"], "how": f"Reward: {n['name']}"}
        elif not n["make"] and not n["gear"]:
            return
        elif not n["make"]:
            steps = [] if n["done"] else objectives([n], as_parts=False)
            n = n | {"make": "obtain"}
        else:
            steps = objectives(n["parts"])
        if n["make"] not in ("obtain", "achievement") and not n["done"]:
            own = Counter(n["cost"]) - sum((Counter(p["cost"]) for p in n["parts"]), Counter())
            steps.append({"kind": "make", "cost": dict(own)})
        cost = sum((Counter(o.get("cost", {})) for o in steps), Counter())
        waiting = [o["name"] for o in steps if o["kind"] == "part" and o["have"] < o["need"]]
        quest = {k: n[k] for k in ("id", "name", "have", "need", "done", "make", "source", "how")}
        found.append(quest | {"cost": dict(cost), "needs": waiting, "objectives": steps})

    visit(root)
    return found


PLANNER_TOOLS: list[Tool[Deps]] = []


@tool(into=PLANNER_TOOLS)
async def list_legendaries(ctx: RunContext[Deps], kind: Literal["Weapon", "Armor", "Trinket", "Back item"]) -> dict:
    """List the current legendary items of a kind with their type, such as Shield or Helm, and id."""
    found = await ctx.deps.wiki.legendaries(wiki_counter(ctx.deps))
    return {"legendaries": [{"name": x["name"], "type": x["type"], "id": x["id"]} for x in found if x["kind"] == kind]}


@tool(into=PLANNER_TOOLS)
async def plan_legendary(ctx: RunContext[Deps], item_id: int, name: str) -> dict | ToolReturn:
    """Plan what the player still needs to make an item, usually a legendary, worked out from the account, with
    costs. Call it again to check progress. The player sees the plan as a widget.

    item_id is the item's id and name its name, such as "The Bifrost". A name that doesn't match the id is an error.
    Steps are the recipe tree in order: the item first, then each part followed by its ingredients, done steps
    included. An item used by several parts is listed under each with its share. cost is for the missing count, for
    made parts the sum of their ingredients, at instant-buy prices. Tradable parts are bought.
    Recipe sheets for recipes the account does not know yet are parts of the steps that need them. Items a vendor
    wants in payment are parts of what it sells. Parts from an unfinished achievement have achievement_left, what it
    still asks for, and their cost includes its items to buy.
    The widget shows the plan as quests, one per made part, with the next one to do first. It also lists the materials
    to buy and can show the cheapest plan instead: buy-order prices, with tradable parts crafted when that is cheaper.
    """
    gw2, wiki, permissions = ctx.deps.gw2, ctx.deps.wiki, ctx.deps.session.permissions
    root = (await gw2.get_many("/items", [item_id], STATIC_TTL)).get(item_id)
    if not root:
        return {"error": f"Unknown item id {item_id}."}
    if _same_name(root["name"]) != _same_name(name):
        return {"error": f"Item {item_id} is {root['name']}, not {name}. Find the id of {name} on the wiki."}

    pool: Counter[int] = Counter()
    if {"account", "inventories"} <= permissions:
        for (id_, _), count in (await owned_items(ctx)).items():
            pool[id_] += count
    known = set(await account_get(ctx, "/account/recipes")) if {"account", "unlocks"} <= permissions else set()
    on_fetch = wiki_counter(ctx.deps, WIKI_FETCHES_PER_BATCH_CALL)
    have = await wallet(ctx)

    async def elsewhere(ids: list[int]) -> set[int]:
        """Items with a known source or an unfinished achievement that rewards them, which come before vendors."""
        return set(SOURCES).union(await item_achievements(ctx, ids, on_fetch))

    # Each mode crafts and buys different parts, so each has its own plan.
    plans = {
        mode: await expand(gw2, wiki, item_id, pool.copy(), on_fetch, mode, known, have, elsewhere) for mode in MODES
    }

    # Costs, as get_prices and item_sources work them out.
    def missing_of(plan: Plan, action: str) -> list[int]:
        return [i for i, s in plan.steps.items() if s.action == action and s.need > s.have]

    items = await gw2.get_many("/items", {i for plan in plans.values() for i in plan.steps}, STATIC_TTL)
    names = {i: x["name"] for i, x in items.items()}
    to_get = list(dict.fromkeys(i for plan in plans.values() for i in missing_of(plan, "get")))
    prices = await gw2.get_many(
        "/commerce/prices", [i for p in plans.values() for i in missing_of(p, "buy")], PRICE_TTL
    )
    currencies = await currencies_by_id(gw2)
    wiki_incomplete = any(plan.wiki_incomplete for plan in plans.values())
    try:
        achievements = await item_achievements(ctx, to_get, on_fetch)
        tracks = await wiki.reward_tracks([i for i in to_get if i not in achievements], on_fetch)
    except WikiLimitReached, WikiUnavailable:
        achievements, tracks = {}, {}
        wiki_incomplete = True
    # Names and prices of what the achievements ask for.
    bits = [b for a in achievements.values() for b in a["bits"] if "id" in b]
    bit_items = [b["id"] for b in bits if b["type"] == "Item"]
    names |= {i: x["name"] for i, x in (await gw2.get_many("/items", bit_items, STATIC_TTL)).items()}
    bit_prices = await gw2.get_many("/commerce/prices", bit_items, PRICE_TTL)
    unlocks = {
        kind: await gw2.get_many(path, [b["id"] for b in bits if b["type"] == kind], STATIC_TTL)
        for kind, path in (("Skin", "/skins"), ("Minipet", "/minis"))
    }

    def achievement_objectives(a: dict, mode: str) -> list[dict]:
        """What an achievement asks for, as objectives: items to buy or get, skins and minis to unlock, and text.
        Without bits, its requirement with the player's progress."""
        progress = a["progress"]
        if not a["bits"]:
            need = progress.get("max", a["max"])
            have = min(progress.get("current", 0), need)
            return [
                {"id": a["id"], "name": a["requirement"] or a["name"], "have": have, "need": need, "kind": "progress"}
            ]
        done = set(progress.get("bits") or [])
        steps = []
        for index, b in enumerate(a["bits"]):
            o: dict[str, Any] = {"id": b.get("id"), "have": int(index in done), "need": 1}
            if b["type"] == "Item":
                price = bit_prices.get(b.get("id", 0))
                o["name"] = names.get(b["id"], str(b["id"])) if "id" in b else b.get("text", "")
                if price and price["sells"]["quantity"] and not o["have"]:
                    o |= {"kind": "buy", "cost": {COIN: _unit_price(price, mode)}}
                else:
                    o["kind"] = "get"
            elif b["type"] in unlocks:
                o["name"] = unlocks[b["type"]].get(b.get("id", 0), {}).get("name") or b.get("text", "")
                o["kind"] = "unlock"
            else:
                o |= {"name": b.get("text", ""), "kind": "text"}
            steps.append(o)
        return steps

    def cost_text(cost: Counter[int]) -> str:
        return ", ".join(
            coins(n) if c == COIN else f"{n:,} {currencies.get(c, {}).get('name', c)}"
            for c, n in sorted(cost.items(), key=lambda cn: cn[0] != COIN)
        )

    def priced(plan: Plan, mode: str) -> dict:
        """The plan's rows for the model, and its tree, quests, totals and shopping list for the widget, at mode
        prices.
        """
        missing = {i: max(0, s.need - s.have) for i, s in plan.steps.items()}

        def own_cost(n: dict, missing: int) -> tuple[Counter[int], str]:
            """A place's own cost by currency id, without its ingredients, and how to do it."""
            id_, s, cost = n["id"], plan.steps[n["id"]], Counter[int]()
            if not missing:
                return cost, ""
            if s.action == "buy":
                cost[COIN] = _unit_price(prices.get(id_), mode) * missing
                return cost, "Trading Post"
            if s.recipe:
                how = HOW[s.action].format(s.recipe["source"])
                return n["currencies"].copy(), f"{how}, by chance" if _by_chance(s.recipe) else how
            if id_ in SOURCES:
                return cost, SOURCES[id_]
            if id_ in achievements:
                for o in achievement_objectives(achievements[id_], mode):
                    cost.update(o.get("cost", {}))
                return cost, f"Achievement: {achievements[id_]['name']}"
            if id_ in tracks:
                return cost, reward_track_text(tracks[id_])
            return cost, "Get"

        rows: list[dict] = []  # for the model
        bought: dict[int, dict] = {}  # items to buy for achievements, for the shopping list
        vendor_items: dict[int, dict] = {}  # for the shopping list, added up over the places of each item

        def build(n: dict, level: int) -> tuple[dict, Counter[int]]:
            """The widget's node for a step, with its cost including its parts."""
            id_, need, owned = n["id"], n["need"], n["have"]
            cost, how = own_cost(n, need - owned)
            if how.startswith("Vendor: "):
                s = plan.steps[id_]
                item = {"id": id_, "name": names.get(id_, str(id_)), "have": s.have, "need": s.need}
                item = vendor_items.setdefault(id_, item | {"count": 0, "vendor": how.removeprefix("Vendor: ")})
                item["count"] += need - owned
                item["cost"] = dict(Counter(item.get("cost", {})) + cost)
                item_cost = item.setdefault("items", {})  # the items the vendor wants, which are the parts
                for p in n["parts"]:
                    item_cost[p["id"]] = item_cost.get(p["id"], 0) + p["need"]
            row: dict[str, Any] = {"level": level, "item": names.get(id_, id_), "id": id_, "have": owned, "need": need}
            row |= {"missing": need - owned, "how": how}
            steps = achievement_objectives(achievements[id_], mode) if need > owned and id_ in achievements else []
            if left := [o["name"] for o in steps if o["have"] < o["need"]]:
                row["achievement_left"] = left[:ACHIEVEMENT_LEFT_SHOWN]
            rows.append(row)
            parts = []
            for p in n["parts"]:
                part, part_cost = build(p, level + 1)
                parts.append(part)
                cost += part_cost
            if cost:
                row["cost"] = cost_text(cost)
            node = {"id": id_, "name": names.get(id_, str(id_)), "have": owned, "need": need, "done": owned >= need}
            # make: how the item is made, if it is, also for done places.
            recipe = plan.steps[id_].recipe or {}
            made = recipe.get("action") in MADE
            node |= {"make": recipe["action"] if made else "", "source": recipe["source"] if made else ""}
            node["gear"] = id_ != item_id and items.get(id_, {}).get("type") in GEAR
            if steps:
                node["achievement"] = {"name": achievements[id_]["name"], "objectives": steps}
                for o in steps:
                    if o["kind"] == "buy":
                        bought[o["id"]] = {"id": o["id"], "name": o["name"], "price": o["cost"][COIN]}
            return node | {"how": how, "cost": dict(cost), "parts": parts}, cost

        widget_tree, total = build(tree(plan, item_id), 0)
        totals = []  # gold first, then other currencies, with the wallet also what the player has and still needs
        for c, n in sorted(total.items(), key=lambda cn: cn[0] != COIN):
            row = {"id": c, "name": "Gold" if c == COIN else currencies.get(c, {}).get("name", str(c)), "need": n}
            if {"account", "wallet"} <= permissions:
                row |= {"have": have.get(c, 0), "missing": max(0, n - have.get(c, 0))}
            totals.append(row)
        # Every item to buy once, in tree order, with its count over all steps.
        trading_post = [
            {"id": i, "name": names.get(i, str(i)), "have": plan.steps[i].have, "need": plan.steps[i].need}
            | {"count": missing[i], "price": _unit_price(prices.get(i), mode)}
            for i in dict.fromkeys(r["id"] for r in rows)
            if plan.steps[i].action == "buy" and missing[i]
        ]
        listed = {t["id"]: t for t in trading_post}
        for b in bought.values():
            if b["id"] in listed:
                listed[b["id"]]["count"] += 1
            else:
                trading_post.append(b | {"have": 0, "need": 1, "count": 1})
        vendors = [
            v | {"items": [{"id": i, "name": names.get(i, str(i)), "count": n} for i, n in v["items"].items()]}
            for v in vendor_items.values()
        ]
        shopping = {"trading_post": trading_post, "vendors": vendors}
        view = {"rows": rows, "tree": widget_tree, "quests": quests(widget_tree), "totals": totals}
        return view | {"shopping": shopping}

    views = {mode: priced(plan, mode) for mode, plan in plans.items()}
    fast = views["fast"]
    result: dict[str, Any] = {"item": root["name"], "id": item_id, "steps": fast["rows"]}
    result["totals"] = [
        {"currency": t["name"]}
        | {k: coins(v) if t["id"] == COIN else v for k, v in t.items() if k not in ("id", "name")}
        for t in fast["totals"]
    ]
    if {"account", "inventories", "unlocks"} <= permissions:
        armory = await account_get(ctx, "/account/legendaryarmory")
        result["in_legendary_armory"] = any(e["id"] == item_id for e in armory)
    notes = []
    if "inventories" not in permissions:
        notes.append("The API key lacks the inventories permission, so owned items are not counted.")
    if "wallet" not in permissions:
        notes.append("The API key lacks the wallet permission, so the currencies you have are not shown.")
    if "unlocks" not in permissions and any(plan.sheets for plan in plans.values()):
        notes.append(
            "The API key lacks the unlocks permission, so recipes you already know are not checked and their recipe "
            "sheets are counted."
        )
    if any(_by_chance(s.recipe) and s.need > s.have for plan in plans.values() for s in plan.steps.values()):
        notes.append(CHANCE_NOTE)
    if wiki_incomplete:
        notes.append("Some recipes or vendors could not be read from the wiki. Asking again later fills them in.")
    if notes:
        result["notes"] = notes
    widget: dict[str, Any] = {m: {k: v for k, v in view.items() if k != "rows"} for m, view in views.items()}
    widget |= {"notes": notes, "in_legendary_armory": result.get("in_legendary_armory", False)}
    return ToolReturn(result, metadata={"plan": widget})


INSTRUCTIONS = """\
To plan a legendary or check progress on one:

1. Call plan_legendary with the item id and name. If no tool result gave the id, find the item with \
list_legendaries, such as Aurene's Scale for "Aurene's shield". Use the wiki only for items it doesn't list.
2. The player sees the plan above your answer, with every step, its cost and the totals. Don't repeat the steps, \
costs or totals, and don't write a list or table of them.
3. Write only a short "What to do next" section: the few steps to work on first, such as the cheapest missing parts \
or parts that take time, like collections. Use item_sources only if a step's source is unclear.

When the player comes back or asks about progress, call plan_legendary again. If an earlier plan is in the chat, say \
what changed since then.
"""

capability = Capability(
    id="legendary_planner",
    description="Plan making a legendary item as a checklist of what the player still needs, and check progress on it.",
    instructions=INSTRUCTIONS,
    tools=PLANNER_TOOLS,
    defer_loading=True,
)

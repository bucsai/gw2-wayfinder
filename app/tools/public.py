from collections import Counter

from pydantic_ai import RunContext

from app.tools import PRICE_TTL, STATIC_TTL, Deps, after_fees, clean, coins, item_names, tool

WIKI_FETCHES_PER_RUN = 3
WIKI_FETCHES_PER_SESSION = 20
TIERS = {1: "Adept", 2: "Master", 3: "Grandmaster"}


class WikiLimitReached(Exception):
    pass


@tool()
async def get_items(ctx: RunContext[Deps], ids: list[int]) -> dict:
    """Get item details by item id."""
    items = await ctx.deps.gw2.get_many("/items", ids, STATIC_TTL)
    return {
        "items": [
            {
                "id": item["id"],
                "name": item["name"],
                "type": item["type"],
                "rarity": item["rarity"],
                "level": item["level"],
                "vendor_value": coins(item.get("vendor_value", 0)),
                "flags": item.get("flags", []),
                "description": clean(item.get("description")),
            }
            for item in items.values()
        ],
        "unknown_ids": [i for i in ids if i not in items],
    }


@tool()
async def get_prices(ctx: RunContext[Deps], ids: list[int], quantities: dict[int, int] | None = None) -> dict:
    """Get current Trading Post prices by item id. buy is the highest buy order, sell is the lowest listing.

    The _net values are what the player receives after the 15% Trading Post fees: buy_net when selling instantly
    to the highest buy order, sell_net when listing at the lowest sell price. Pass quantities (item id to count)
    to get the value of that many items and the totals over all items.
    """
    prices = await ctx.deps.gw2.get_many("/commerce/prices", ids, PRICE_TTL)
    names = await item_names(ctx.deps.gw2, prices)
    totals: Counter[str] = Counter()
    rows = []
    for id_, p in prices.items():
        buy, sell = p["buys"]["unit_price"], p["sells"]["unit_price"]
        unit = {
            "buy": buy,
            "buy_net": after_fees(buy) if buy else 0,
            "sell": sell,
            "sell_net": after_fees(sell) if sell else 0,
        }
        row = {
            "id": id_,
            "name": names.get(id_),
            **{k: coins(v) for k, v in unit.items()},
            "buy_orders": p["buys"]["quantity"],
            "listings": p["sells"]["quantity"],
        }
        if quantities and id_ in quantities:
            count = quantities[id_]
            row["quantity"] = count
            for k, v in unit.items():
                row[f"{k}_total"] = coins(v * count)
                totals[k] += v * count
        rows.append(row)
    result = {"prices": rows, "not_tradable": [i for i in ids if i not in prices]}
    if quantities:
        result["totals"] = {k: coins(v) for k, v in totals.items()}
    return result


@tool()
async def get_recipes(ctx: RunContext[Deps], item_id: int) -> dict:
    """Get the crafting recipes that produce an item."""
    gw2 = ctx.deps.gw2
    recipe_ids = await gw2.get_cached("/recipes/search", STATIC_TTL, {"output": item_id})
    recipes = (await gw2.get_many("/recipes", recipe_ids, STATIC_TTL)).values()
    ingredient_ids = [i["id"] for r in recipes for i in r["ingredients"] if i["type"] == "Item"]
    names = await item_names(gw2, ingredient_ids)
    return {
        "recipes": [
            {
                "disciplines": r["disciplines"],
                "min_rating": r["min_rating"],
                "output_count": r["output_item_count"],
                "ingredients": [
                    {"name": names.get(i["id"], f"{i['type']} {i['id']}"), "id": i["id"], "count": i["count"]}
                    for i in r["ingredients"]
                ],
            }
            for r in recipes
        ]
    }


@tool()
async def get_achievements(ctx: RunContext[Deps], ids: list[int]) -> dict:
    """Get achievement details by achievement id."""
    achievements = await ctx.deps.gw2.get_many("/achievements", ids, STATIC_TTL)
    return {
        "achievements": [
            {
                "id": a["id"],
                "name": a["name"],
                "description": clean(a.get("description")),
                "requirement": clean(a.get("requirement")),
                "tiers": a.get("tiers", []),
                "rewards": a.get("rewards", []),
            }
            for a in achievements.values()
        ]
    }


@tool()
async def get_specializations(ctx: RunContext[Deps], ids: list[int]) -> dict:
    """Get specializations by id with their minor and major traits. A specialization's wiki page gives its id."""
    gw2 = ctx.deps.gw2
    specs = await gw2.get_many("/specializations", ids, STATIC_TTL)
    traits = await gw2.get_many(
        "/traits", [t for s in specs.values() for t in s["minor_traits"] + s["major_traits"]], STATIC_TTL
    )

    def trait(id_: int) -> dict:
        t = traits.get(id_, {})
        return {
            "id": id_,
            "name": t.get("name"),
            "tier": TIERS.get(t.get("tier", 0)),
            "description": clean(t.get("description")),
        }

    return {
        "specializations": [
            {
                "id": s["id"],
                "name": s["name"],
                "profession": s["profession"],
                "elite": s["elite"],
                "minor_traits": [trait(t) for t in s["minor_traits"]],
                "major_traits": [trait(t) for t in s["major_traits"]],
            }
            for s in specs.values()
        ],
        "unknown_ids": [i for i in ids if i not in specs],
    }


@tool()
async def get_skills(ctx: RunContext[Deps], ids: list[int]) -> dict:
    """Get skills by id: description, slot, weapon, professions and recharge in seconds. A skill's wiki page gives
    its id."""
    skills = await ctx.deps.gw2.get_many("/skills", ids, STATIC_TTL)
    return {
        "skills": [
            {
                "id": s["id"],
                "name": s["name"],
                "description": clean(s.get("description")),
                "slot": s.get("slot"),
                "weapon_type": s.get("weapon_type"),
                "professions": s.get("professions", []),
                "recharge": next((f["value"] for f in s.get("facts", []) if f.get("type") == "Recharge"), None),
            }
            for s in skills.values()
        ],
        "unknown_ids": [i for i in ids if i not in skills],
    }


def _count_wiki_fetch(deps: Deps):
    def on_fetch():
        if deps.wiki_fetches >= WIKI_FETCHES_PER_RUN or deps.session.wiki_fetches >= WIKI_FETCHES_PER_SESSION:
            raise WikiLimitReached()
        deps.wiki_fetches += 1
        deps.session.wiki_fetches += 1

    return on_fetch


@tool()
async def wiki_search(ctx: RunContext[Deps], query: str) -> dict:
    """Search the official GW2 Wiki. Returns page titles with short snippets."""
    try:
        return {"results": await ctx.deps.wiki.search(query, _count_wiki_fetch(ctx.deps))}
    except WikiLimitReached:
        return {"error": "Wiki request limit reached. Answer with what you have."}


@tool()
async def wiki_page(ctx: RunContext[Deps], title: str) -> dict:
    """Read a GW2 Wiki page by exact title. Returns the page text and any game ids from its infobox."""
    try:
        page = await ctx.deps.wiki.page(title, _count_wiki_fetch(ctx.deps))
    except WikiLimitReached:
        return {"error": "Wiki request limit reached. Answer with what you have."}
    return page or {"error": "Page not found. Use wiki_search to find the exact title."}

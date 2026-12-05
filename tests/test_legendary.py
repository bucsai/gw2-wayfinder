from collections import Counter
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx
from pydantic_ai import ToolReturn

from app.cache import Cache
from app.gw2 import BASE_URL, GW2Client
from app.tools import WikiLimitReached, wiki_counter
from app.tools.account import account_achievements
from app.tools.legendary import CHANCE_NOTE, expand, list_legendaries, plan_legendary
from app.tools.sources import (
    REWARDS_KEY,
    achievements_by_reward,
    build_rewards_index,
    currency_ids,
    item_sources,
    rank_offers,
    reward_track_text,
)
from app.wiki import WikiUnavailable

# Legend (1) = Gift (2) + Precursor (3) + 2 Ore (4), in the Mystic Forge.
# Gift (2) = 10 Ingot (5) + 3 Shard (6) + 100 Karma, crafted. Precursor (3) = 20 Dust (7), crafted.
# Shard (6) is not tradable. Its only forge recipe uses Shards, so it is to get.
NAMES = ["", "Legend", "Gift", "Precursor", "Ore", "Ingot", "Shard", "Dust"]
ITEMS = {i: {"id": i, "name": name} for i, name in enumerate(NAMES) if name}
PRICES = {
    i: {"id": i, "buys": {"unit_price": 50, "quantity": 9}, "sells": {"unit_price": 100, "quantity": 9}}
    for i in (1, 3, 4, 5, 7)
}
RECIPES = {
    20: {"id": 20, "disciplines": ["Weaponsmith"], "min_rating": 400, "output_item_count": 1,
         "ingredients": [{"type": "Item", "id": 5, "count": 10}, {"type": "Item", "id": 6, "count": 3},
                         {"type": "Currency", "id": 2, "count": 100}]},
    30: {"id": 30, "disciplines": ["Huntsman"], "min_rating": 400, "output_item_count": 1,
         "ingredients": [{"type": "Item", "id": 7, "count": 20}]},
}  # fmt: skip
SEARCH = {2: [20], 3: [30]}
FORGE = {
    1: [{"output": 1, "ingredients": [{"id": 2, "count": 1}, {"id": 3, "count": 1}, {"id": 4, "count": 2}]}],
    6: [{"output": 3, "ingredients": [{"id": 6, "count": 1}, {"id": 4, "count": 1}]}],
}


def gw2_api(account: dict | None = None):
    data: dict[str, Any] = {
        "/items": ITEMS,
        "/commerce/prices": PRICES,
        "/recipes": RECIPES,
        "/currencies": {23: {"id": 23, "name": "Spirit Shard"}},
        **(account or {}),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path, params = request.url.path.removeprefix("/v2"), request.url.params
        if path == "/recipes/search":
            return httpx.Response(200, json=SEARCH.get(int(params["output"]), []))
        value = data.get(path)
        if value is None:
            return httpx.Response(404, json={"text": "not found"})
        if "ids" in params:
            found = [value[int(i)] for i in params["ids"].split(",") if int(i) in value]
            return httpx.Response(200 if found else 404, json=found or {"text": "all ids provided are invalid"})
        return httpx.Response(200, json=list(value) if isinstance(value, dict) else value)

    return handler


class FakeWiki:
    def __init__(self, forge=None, offers=None, items=None, titles=None, tracks=None, sheets=None, achievements=None):
        self.forge, self.offers, self.items_, self.titles = forge or {}, offers or {}, items or {}, titles or {}
        self.tracks, self.sheets, self.achievements_ = tracks or {}, sheets or {}, achievements or {}
        self.forge_asked: list[int] = []
        self.titles_asked: set[str] = set()

    async def forge_recipes(self, ids, on_fetch=None):
        self.forge_asked += ids
        return {i: self.forge[i] for i in ids if i in self.forge}

    async def recipe_sheets(self, ids, on_fetch=None):
        return {i: self.sheets[i] for i in ids if i in self.sheets}

    async def vendor_offers(self, ids, on_fetch=None):
        return {i: self.offers[i] for i in ids if i in self.offers}

    async def achievements(self, ids, on_fetch=None):
        return {i: self.achievements_[i] for i in ids if i in self.achievements_}

    async def reward_tracks(self, ids, on_fetch=None):
        return {i: self.tracks[i] for i in ids if i in self.tracks}

    async def legendaries(self, on_fetch=None):
        return [
            {"name": "Aurene's Scale", "id": 96028, "kind": "Weapon", "type": "Shield"},
            {"name": "Ad Infinitum", "id": 74155, "kind": "Back item", "type": "Back item"},
        ]

    async def items(self, ids, on_fetch=None):
        return {i: self.items_[i] for i in ids if i in self.items_}

    async def item_ids(self, titles, on_fetch=None):
        self.titles_asked |= set(titles)
        return {t: self.titles[t] for t in titles if t in self.titles}


@pytest.fixture
async def gw2():
    with Cache(":memory:") as cache:
        async with httpx.AsyncClient() as http:
            yield GW2Client(http, cache)


def ctx_for(gw2, wiki, permissions=()) -> Any:
    session = SimpleNamespace(permissions={"account", *permissions}, wiki_fetches=0)
    return SimpleNamespace(deps=SimpleNamespace(gw2=gw2, wiki=wiki, key="KEY", session=session, wiki_fetches=0))


@respx.mock
async def test_expand_takes_owned_items_from_one_pool(gw2):
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api())
    wiki: Any = FakeWiki(FORGE)
    plan = await expand(gw2, wiki, 1, Counter({5: 4, 4: 1}), None)
    steps = {i: (s.action, s.have, s.need) for i, s in plan.steps.items()}
    assert steps == {
        1: ("forge", 0, 1),  # tradable, but the planned item is always made
        2: ("craft", 0, 1),
        3: ("buy", 0, 1),  # tradable, and no Dust is owned
        4: ("buy", 1, 2),
        5: ("buy", 4, 10),
        6: ("get", 0, 3),  # the forge recipe that uses Shards is skipped
    }
    assert 4 not in wiki.forge_asked and 6 in wiki.forge_asked  # bought parts need no forge recipe


@respx.mock
async def test_expand_crafts_tradable_parts_when_ingredients_are_owned_and_cheap(gw2):
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api())
    wiki: Any = FakeWiki(FORGE)
    plan = await expand(gw2, wiki, 1, Counter({7: 5, 2: 1}), None, "cheap")
    assert plan.steps[3].action == "craft"
    assert (plan.steps[7].have, plan.steps[7].need) == (5, 20)
    assert (plan.steps[2].have, plan.steps[2].need) == (1, 1)
    assert 5 not in plan.steps and 6 not in plan.steps  # an owned gift covers its subtree


@respx.mock
async def test_expand_buys_tradable_parts_when_ingredients_are_owned_and_fast(gw2):
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api())
    wiki: Any = FakeWiki(FORGE)
    plan = await expand(gw2, wiki, 1, Counter({7: 5}), None, "fast")
    assert plan.steps[3].action == "buy"
    assert 7 not in plan.steps


@respx.mock
@pytest.mark.parametrize("rarity", ["Legendary", "Basic"])
async def test_expand_uses_vendor_offers_paid_with_items_for_gifts(gw2, rarity):
    shard = {**ITEMS[6], "type": "CraftingMaterial", "rarity": rarity}
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api({"/items": {**ITEMS, 6: shard}}))
    offers = {
        6: [
            {"vendors": ["Spirit"], "quantity": 1, "cost": [{"count": 5, "currency": "Spirit Shard"}]},
            {"vendors": ["Trader"], "quantity": 3, "cost": [{"count": 2, "currency": "Dust"}]},
        ]
    }
    wiki: Any = FakeWiki(FORGE, offers, titles={"Dust": 7, "Spirit Shard": 69910})
    plan = await expand(gw2, wiki, 1, Counter(), None)
    step = plan.steps[6]
    if rarity == "Basic":  # a material, not a gift: the exchange would be a conversion, so the vendor is paid
        assert (step.action, step.recipe and step.recipe["ingredients"]) == (
            "vendor", [{"type": "Currency", "id": 23, "count": 5}],
        )  # fmt: skip
        return
    assert (step.action, step.recipe and step.recipe["source"]) == ("exchange", "Trader")
    assert plan.steps[7].need == 2  # one exchange of 2 Dust gives the 3 Shards; the Precursor is bought
    assert "Spirit Shard" not in wiki.titles_asked  # a wallet currency, though it also has an item page


@respx.mock
async def test_plan_legendary_costs_steps_and_sends_the_plan_to_the_page(gw2):
    account = {
        "/account/bank": [{"id": 5, "count": 4}, None],
        "/account/materials": [{"id": 4, "count": 1}],
        "/account/inventory": [],
        "/account/legendaryarmory": [{"id": 9, "count": 1}],
        "/account/recipes": [],
        "/account/wallet": [{"id": 2, "value": 40}],
        "/currencies": {1: {"id": 1, "name": "Coin"}, 2: {"id": 2, "name": "Karma"}},
    }
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api(account))
    offers = {6: [{"vendors": ["Trader"], "quantity": 1, "cost": [{"count": 50, "currency": "Coin"}]}]}
    ctx = ctx_for(gw2, FakeWiki(FORGE, offers), {"inventories", "unlocks", "wallet"})
    returned = await plan_legendary(ctx, 1, "Legend")
    assert isinstance(returned, ToolReturn)
    result: Any = returned.return_value
    plan = returned.metadata["plan"]

    assert [s["item"] for s in result["steps"]] == ["Legend", "Gift", "Ingot", "Shard", "Precursor", "Ore"]
    assert result["steps"][2] == {
        "level": 2, "item": "Ingot", "id": 5, "have": 4, "need": 10, "missing": 6, "how": "Trading Post", "cost": "6s",
    }  # fmt: skip
    assert result["steps"][1]["how"] == "Craft: Weaponsmith 400"
    assert result["steps"][1]["cost"] == "7s 50c, 100 Karma"  # 6 Ingots, 3 Shards from the vendor and the Karma
    assert result["steps"][3]["how"] == "Vendor: Trader"
    assert result["totals"] == [
        {"currency": "Gold", "need": "9s 50c", "have": "0c", "missing": "9s 50c"},
        {"currency": "Karma", "need": 100, "have": 40, "missing": 60},
    ]
    assert result["in_legendary_armory"] is False
    assert "notes" not in result

    tree = plan["fast"]["tree"]
    # The cheapest plan uses buy orders at half the price: 6 Ingots, the Precursor and 1 Ore cost 4s instead of 8s.
    assert (tree["name"], tree["done"]) == ("Legend", False)
    assert (tree["cost"], plan["cheap"]["tree"]["cost"]) == ({1: 950, 2: 100}, {1: 550, 2: 100})
    assert [p["name"] for p in tree["parts"]] == ["Gift", "Precursor", "Ore"]
    assert [p["name"] for p in tree["parts"][0]["parts"]] == ["Ingot", "Shard"]
    assert plan["fast"]["totals"][1] == {"id": 2, "name": "Karma", "need": 100, "have": 40, "missing": 60}
    assert plan["cheap"]["totals"][0] == {"id": 1, "name": "Gold", "need": 550, "have": 0, "missing": 550}
    # 8s on the Trading Post and 1s 50c at the vendor make the 9s 50c of gold in the totals.
    assert plan["fast"]["shopping"]["trading_post"] == [
        {"id": 5, "name": "Ingot", "have": 4, "need": 10, "count": 6, "price": 100},
        {"id": 3, "name": "Precursor", "have": 0, "need": 1, "count": 1, "price": 100},
        {"id": 4, "name": "Ore", "have": 1, "need": 2, "count": 1, "price": 100},
    ]
    assert [i["price"] for i in plan["cheap"]["shopping"]["trading_post"]] == [50, 50, 50]
    assert plan["fast"]["shopping"]["vendors"] == [
        {"id": 6, "name": "Shard", "have": 0, "need": 3, "count": 3, "vendor": "Trader", "cost": {1: 150}, "items": []},
    ]

    # Quests: the Gift first, then the Legend, which waits on it. Their costs add up to the totals.
    gift, legend = plan["fast"]["quests"]
    assert (gift["name"], gift["make"], gift["source"], gift["needs"]) == ("Gift", "craft", "Weaponsmith 400", [])
    assert gift["objectives"] == [
        {"id": 5, "name": "Ingot", "have": 4, "need": 10, "kind": "buy", "cost": {1: 600}},
        {"id": 6, "name": "Shard", "have": 0, "need": 3, "kind": "vendor", "where": "Trader", "cost": {1: 150}},
        {"kind": "make", "cost": {2: 100}},
    ]
    assert gift["cost"] == {1: 750, 2: 100}
    assert (legend["name"], legend["make"], legend["needs"], legend["cost"]) == ("Legend", "forge", ["Gift"], {1: 200})
    assert [(o["kind"], o.get("name")) for o in legend["objectives"]] == [
        ("part", "Gift"), ("buy", "Precursor"), ("buy", "Ore"), ("make", None),
    ]  # fmt: skip


@respx.mock
async def test_plan_shows_an_owned_part_that_cant_be_bought_as_a_done_quest(gw2):
    account = {"/account/bank": [{"id": 2, "count": 1}], "/account/materials": [], "/account/inventory": []}
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api(account))
    returned = await plan_legendary(ctx_for(gw2, FakeWiki(FORGE), {"inventories"}), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    gift, legend = returned.metadata["plan"]["fast"]["quests"]
    assert (gift["name"], gift["done"], gift["make"], gift["objectives"]) == ("Gift", True, "craft", [])
    assert legend["needs"] == []
    assert legend["objectives"][0] == {"id": 2, "name": "Gift", "have": 1, "need": 1, "kind": "part"}


@respx.mock
async def test_plan_chooses_the_forge_recipe_with_the_lowest_expected_cost(gw2):
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api({"/currencies": {}}))
    forge = {
        1: [
            {"output": 1, "ingredients": [{"id": 6, "count": 1}]},  # cheapest, but Shards can't be bought
            {"output": 1, "ingredients": [{"id": 4, "count": 5}]},  # 5s per Legend
            {"output": 0.5, "ingredients": [{"id": 4, "count": 1}, {"id": 5, "count": 1}]},  # 4s per Legend on average
        ]
    }
    returned = await plan_legendary(ctx_for(gw2, FakeWiki(forge)), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    result: Any = returned.return_value
    assert [(s["item"], s["need"]) for s in result["steps"]] == [("Legend", 1), ("Ore", 2), ("Ingot", 2)]
    assert result["steps"][0]["how"] == "Mystic Forge, by chance"
    assert CHANCE_NOTE in result["notes"]


@respx.mock
async def test_plan_buys_tradable_parts_when_fast_and_crafts_them_when_cheaper(gw2, monkeypatch):
    # An Ingot from 2 Ore costs 1s instead of 3s with buy orders. The fast plan buys it anyway.
    ingot = {
        "id": 50,
        "disciplines": ["Armorsmith"],
        "min_rating": 0,
        "output_item_count": 1,
        "ingredients": [{"type": "Item", "id": 4, "count": 2}],
    }
    prices = {
        **PRICES,
        5: {"id": 5, "buys": {"unit_price": 300, "quantity": 9}, "sells": {"unit_price": 300, "quantity": 9}},
    }
    monkeypatch.setitem(SEARCH, 5, [50])
    api = {"/recipes": {**RECIPES, 50: ingot}, "/commerce/prices": prices}  # fmt: skip
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api(api))
    returned = await plan_legendary(ctx_for(gw2, FakeWiki(FORGE)), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    result: Any = returned.return_value
    plan = returned.metadata["plan"]

    assert result["steps"][2] == {
        "level": 2, "item": "Ingot", "id": 5, "have": 0, "need": 10, "missing": 10, "how": "Trading Post",
        "cost": "30s",
    }  # fmt: skip
    fast, cheap = (plan[mode]["tree"]["parts"][0]["parts"][0] for mode in ("fast", "cheap"))
    assert (fast["how"], fast["parts"], fast["cost"]) == ("Trading Post", [], {1: 3000})
    assert [(p["name"], p["need"]) for p in cheap["parts"]] == [("Ore", 20)]
    assert [i["name"] for i in plan["fast"]["shopping"]["trading_post"]] == ["Ingot", "Precursor", "Ore"]


@respx.mock
async def test_plan_lists_a_shared_ingredient_under_each_part(gw2):
    # The Precursor also takes 3 Ore here, and the cheapest plan crafts it since some Dust is owned.
    precursor = {**RECIPES[30], "ingredients": [*RECIPES[30]["ingredients"], {"type": "Item", "id": 4, "count": 3}]}
    account = {
        "/recipes": {**RECIPES, 30: precursor},
        "/account/bank": [{"id": 7, "count": 5}, {"id": 4, "count": 1}],
        "/account/materials": [],
        "/account/inventory": [],
        "/currencies": {},
    }
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api(account))
    returned = await plan_legendary(ctx_for(gw2, FakeWiki(FORGE), {"inventories"}), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    tree = returned.metadata["plan"]["cheap"]["tree"]

    def shape(node):
        return [(p["name"], p["have"], p["need"], shape(p)) for p in node["parts"]]

    assert shape(tree) == [
        ("Gift", 0, 1, [("Ingot", 0, 10, []), ("Shard", 0, 3, [])]),
        ("Precursor", 0, 1, [("Dust", 5, 20, []), ("Ore", 1, 3, [])]),  # owned Ore goes to the first place
        ("Ore", 0, 2, []),
    ]


@respx.mock
async def test_plan_buys_an_item_used_in_several_places_from_one_vendor(gw2):
    # The Precursor also takes 3 Shards, and the cheapest plan crafts it from owned Dust. The Karma pays for the Shards
    # of one place, but not for all 6.
    precursor = {**RECIPES[30], "ingredients": [*RECIPES[30]["ingredients"], {"type": "Item", "id": 6, "count": 3}]}
    account = {
        "/recipes": {**RECIPES, 30: precursor},
        "/account/bank": [{"id": 7, "count": 5}],
        "/account/materials": [],
        "/account/inventory": [],
        "/account/wallet": [{"id": 1, "value": 1000}, {"id": 2, "value": 200}],
        "/currencies": {1: {"id": 1, "name": "Coin"}, 2: {"id": 2, "name": "Karma"}},
    }
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api(account))
    offers = {
        6: [
            {"vendors": ["Karma Trader"], "quantity": 1, "cost": [{"count": 50, "currency": "Karma"}]},
            {"vendors": ["Coin Trader"], "quantity": 1, "cost": [{"count": 50, "currency": "Coin"}]},
        ]
    }
    returned = await plan_legendary(ctx_for(gw2, FakeWiki(FORGE, offers), {"inventories", "wallet"}), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    assert returned.metadata["plan"]["cheap"]["shopping"]["vendors"] == [
        {
            "id": 6,
            "name": "Shard",
            "have": 0,
            "need": 6,
            "count": 6,
            "vendor": "Coin Trader",
            "cost": {1: 300},
            "items": [],
        },
    ]


@respx.mock
async def test_plan_makes_the_items_a_vendor_wants_parts_of_what_it_sells(gw2):
    respx.route(url__startswith=BASE_URL).mock(
        side_effect=gw2_api({"/currencies": {1: {"id": 1, "name": "Coin"}, 2: {"id": 2, "name": "Karma"}}})
    )
    cost = [{"count": 10, "currency": "Coin"}, {"count": 2, "currency": "Dust"}]
    offers = {6: [{"vendors": ["Aggo"], "quantity": 1, "cost": cost}]}
    returned = await plan_legendary(ctx_for(gw2, FakeWiki(FORGE, offers, titles={"Dust": 7})), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    result: Any = returned.return_value
    plan = returned.metadata["plan"]["fast"]

    shard = next(s for s in result["steps"] if s["item"] == "Shard")
    assert (shard["how"], shard["cost"]) == ("Vendor: Aggo", "6s 30c")  # 6 Dust on the Trading Post and 30c
    gift = plan["tree"]["parts"][0]
    assert [(p["name"], p["need"], p["how"]) for p in gift["parts"][1]["parts"]] == [("Dust", 6, "Trading Post")]
    assert plan["shopping"]["vendors"][0]["items"] == [{"id": 7, "name": "Dust", "count": 6}]
    assert plan["shopping"]["vendors"][0]["cost"] == {1: 30}
    assert {"id": 7, "name": "Dust", "have": 0, "need": 6, "count": 6, "price": 100} in plan["shopping"]["trading_post"]


@respx.mock
async def test_expand_skips_vendor_offers_that_loop(gw2):
    # Shards cost Dust, and Dust, which can't be bought here, costs Shards.
    respx.route(url__startswith=BASE_URL).mock(
        side_effect=gw2_api({"/commerce/prices": {i: p for i, p in PRICES.items() if i != 7}})
    )
    offers = {
        6: [{"vendors": ["A"], "quantity": 1, "cost": [{"count": 2, "currency": "Dust"}]}],
        7: [{"vendors": ["B"], "quantity": 1, "cost": [{"count": 1, "currency": "Shard"}]}],
    }
    plan = await expand(gw2, FakeWiki(FORGE, offers, titles={"Dust": 7, "Shard": 6}), 1, Counter(), None)  # type: ignore[arg-type]
    assert (plan.steps[6].action, plan.steps[7].action) == ("vendor", "get")


@respx.mock
async def test_plan_prefers_an_unfinished_achievement_to_a_vendor(gw2):
    gw2.cache.set(REWARDS_KEY, {6: [100]})
    api = {
        "/achievements": {100: {"id": 100, "name": "Shard Collection"}},
        "/currencies": {1: {"id": 1, "name": "Coin"}},
    }
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api(api))
    offers = {6: [{"vendors": ["Trader"], "quantity": 1, "cost": [{"count": 50, "currency": "Coin"}]}]}
    returned = await plan_legendary(ctx_for(gw2, FakeWiki(FORGE, offers)), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    result: Any = returned.return_value
    assert [s["how"] for s in result["steps"] if s["item"] == "Shard"] == ["Achievement: Shard Collection"]


@respx.mock
async def test_plan_shows_an_achievement_as_a_quest_of_what_it_asks_for(gw2):
    gw2.cache.set(REWARDS_KEY, {6: [100]})
    bits = [
        {"type": "Item", "id": 4},
        {"type": "Item", "id": 5},
        {"type": "Skin", "id": 9},
        {"type": "Text", "text": "Win"},
    ]
    api = {
        "/achievements": {100: {"id": 100, "name": "Shard Collection", "tiers": [{"count": 4}], "bits": bits}},
        "/account/achievements": {100: {"id": 100, "current": 1, "max": 4, "done": False, "bits": [0]}},
        "/skins": {9: {"id": 9, "name": "Shard Skin"}},
    }
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api(api))
    returned = await plan_legendary(ctx_for(gw2, FakeWiki(FORGE), {"progression"}), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    view = returned.metadata["plan"]["fast"]
    quest = next(q for q in view["quests"] if q["make"] == "achievement")
    assert (quest["name"], quest["source"], quest["how"]) == ("Shard", "Shard Collection", "Reward: Shard")
    assert quest["objectives"] == [
        {"id": 4, "have": 1, "need": 1, "name": "Ore", "kind": "get"},
        {"id": 5, "have": 0, "need": 1, "name": "Ingot", "kind": "buy", "cost": {1: 100}},
        {"id": 9, "have": 0, "need": 1, "name": "Shard Skin", "kind": "unlock"},
        {"id": None, "have": 0, "need": 1, "name": "Win", "kind": "text"},
    ]
    assert quest["cost"] == {1: 100}
    assert "Shard" in next(q for q in view["quests"] if q["name"] == "Gift")["needs"]
    assert next(t for t in view["shopping"]["trading_post"] if t["id"] == 5)["count"] == 11  # 10 for the Gift
    assert view["quests"][-1]["cost"] == {1: 300}  # the Precursor and Ore, not the achievement's Ingot
    assert sum(t["need"] for t in view["totals"] if t["id"] == 1) == 1000 + 100 + 300  # with the achievement's Ingot
    result: Any = returned.return_value
    row = next(s for s in result["steps"] if s["item"] == "Shard")
    assert row["achievement_left"] == ["Ingot", "Shard Skin", "Win"]
    cheap = returned.metadata["plan"]["cheap"]["quests"][0]
    assert cheap["objectives"][1]["cost"] == {1: 50}


@respx.mock
async def test_plan_shows_the_progress_of_an_achievement_without_bits(gw2):
    gw2.cache.set(REWARDS_KEY, {6: [100]})
    achievement = {"id": 100, "name": "Mastery", "requirement": "Complete  map achievements.", "tiers": [{"count": 36}]}
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api({"/achievements": {100: achievement}}))
    returned = await plan_legendary(ctx_for(gw2, FakeWiki(FORGE)), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    quest = returned.metadata["plan"]["fast"]["quests"][0]
    assert quest["objectives"] == [
        {"id": 100, "name": "Complete 36 map achievements.", "have": 0, "need": 36, "kind": "progress"}
    ]


@respx.mock
async def test_plan_takes_an_achievement_missing_from_the_api_from_the_wiki(gw2):
    gw2.cache.set(REWARDS_KEY, {})
    api = {
        "/achievements": {7: {"id": 7, "name": "Daily"}},
        "/account/achievements": {300: {"id": 300, "current": 1, "max": 2, "done": False, "bits": [1]}},
    }
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api(api))
    collection = ["Shard Helmet (skin)", "Shard Boots"]
    achievements = {
        6: {"id": 300, "name": "Shard Armor", "requirement": "Unlock 2 skins.", "collection": collection},
        4: {"id": 7, "name": "Daily", "requirement": "", "collection": []},  # in the API, so left out
    }
    offers = {6: [{"vendors": ["Trader"], "quantity": 1, "cost": [{"count": 50, "currency": "Coin"}]}]}
    wiki = FakeWiki(FORGE, offers, achievements=achievements)
    returned = await plan_legendary(ctx_for(gw2, wiki, {"progression"}), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    quest = returned.metadata["plan"]["fast"]["quests"][0]
    assert (quest["source"], quest["name"]) == ("Shard Armor", "Shard")
    assert quest["objectives"] == [
        {"id": None, "have": 0, "need": 1, "name": "Shard Helmet", "kind": "unlock"},
        {"id": None, "have": 1, "need": 1, "name": "Shard Boots", "kind": "get"},
    ]


@respx.mock
async def test_plan_buys_from_a_vendor_after_a_finished_wiki_achievement(gw2):
    gw2.cache.set(REWARDS_KEY, {})
    api = {"/achievements": {}, "/account/achievements": {300: {"id": 300, "done": True}}}
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api(api))
    achievements = {6: {"id": 300, "name": "Shard Armor", "requirement": "", "collection": []}}
    offers = {6: [{"vendors": ["Trader"], "quantity": 1, "cost": [{"count": 50, "currency": "Spirit Shard"}]}]}
    wiki = FakeWiki(FORGE, offers, achievements=achievements)
    returned = await plan_legendary(ctx_for(gw2, wiki, {"progression"}), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    result: Any = returned.return_value
    assert [s["how"] for s in result["steps"] if s["item"] == "Shard"] == ["Vendor: Trader"]


@respx.mock
async def test_plan_names_the_reward_track_of_an_item_to_get(gw2):
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api({"/currencies": {}}))
    wiki = FakeWiki(FORGE, tracks={6: {"Shard Reward Track": ["PvP", "WvW"]}})
    returned = await plan_legendary(ctx_for(gw2, wiki), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    result: Any = returned.return_value
    assert [s["how"] for s in result["steps"] if s["item"] == "Shard"] == ["PvP or WvW Reward Track: Shard"]


def test_reward_track_text_names_few_tracks_only():
    assert reward_track_text({"A Reward Track": ["WvW"], "B Dungeon Track": ["WvW"]}) == (
        "WvW Reward Track: A or B Dungeon Track"
    )
    assert reward_track_text({t: ["PvP"] for t in "ABC"}) == "PvP Reward Tracks"


@respx.mock
async def test_plan_legendary_refuses_an_id_of_another_item(gw2):
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api({"/currencies": {}}))
    assert isinstance(await plan_legendary(ctx_for(gw2, FakeWiki(FORGE)), 1, " legend"), ToolReturn)
    assert await plan_legendary(ctx_for(gw2, FakeWiki(FORGE)), 1, "Gift") == {
        "error": "Item 1 is Legend, not Gift. Find the id of Gift on the wiki."
    }


@respx.mock
async def test_plan_legendary_without_inventories_says_so(gw2):
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api({"/currencies": {}}))
    returned = await plan_legendary(ctx_for(gw2, FakeWiki(FORGE)), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    result: Any = returned.return_value
    assert result["steps"][2]["missing"] == 10
    assert "inventories" in result["notes"][0]


SHEET = {"id": 8, "name": "Recipe: Gift"}
LEARNED = {i: {**r, "flags": ["LearnedFromItem"]} for i, r in RECIPES.items()}


@respx.mock
@pytest.mark.parametrize(("known", "sheet_need"), [((), 1), ((20,), 1), ((20, 30), None)])
async def test_expand_adds_a_recipe_sheet_once_for_unknown_recipes(gw2, known, sheet_need):
    # Gift and Precursor are both crafted, with owned Dust, and their recipes are learned from the same sheet.
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api({"/recipes": LEARNED}))
    wiki: Any = FakeWiki(FORGE, sheets={20: 8, 30: 8})
    plan = await expand(gw2, wiki, 1, Counter({7: 5}), None, "cheap", known=known)
    assert (plan.steps[8].need if 8 in plan.steps else None) == sheet_need


@respx.mock
@pytest.mark.parametrize("unlocks", [True, False])
async def test_plan_buys_the_recipe_sheet_of_an_unknown_recipe(gw2, unlocks):
    account = {
        "/items": {**ITEMS, 8: SHEET},
        "/recipes": {**RECIPES, 20: LEARNED[20]},
        "/account/recipes": [30],
        "/currencies": {1: {"id": 1, "name": "Coin"}},
    }
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api(account))
    offers = {8: [{"vendors": ["Miyani"], "quantity": 1, "cost": [{"count": 100000, "currency": "Coin"}]}]}
    wiki = FakeWiki(FORGE, offers, sheets={20: 8})
    returned = await plan_legendary(ctx_for(gw2, wiki, {"unlocks"} if unlocks else ()), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    result: Any = returned.return_value
    sheet = next(s for s in result["steps"] if s["id"] == 8)
    assert (sheet["level"], sheet["need"], sheet["how"], sheet["cost"]) == (2, 1, "Vendor: Miyani", "10g")
    gift = returned.metadata["plan"]["fast"]["tree"]["parts"][0]
    assert [p["name"] for p in gift["parts"]] == ["Ingot", "Shard", "Recipe: Gift"]
    assert gift["cost"][1] == 100000 + 10 * 100  # the sheet and 10 Ingots
    assert any("unlocks" in n for n in result.get("notes", [])) is not unlocks


@respx.mock
async def test_item_sources_ranks_offers_and_skips_finished_achievements(gw2):
    gw2.cache.set(REWARDS_KEY, {6: [100, 101], 7: [102]})
    account = {
        "/achievements": {i: {"id": i, "name": f"Collection {i}"} for i in (100, 101, 102)},
        "/account/achievements": {100: {"id": 100, "done": True}, 101: {"id": 101, "current": 2, "max": 5}},
        "/account/wallet": [{"id": 23, "value": 150}],
        "/currencies": {1: {"id": 1, "name": "Coin"}, 23: {"id": 23, "name": "Spirit Shard"}},
    }
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api(account))
    offers = {
        4: [
            {"vendors": ["A"], "quantity": 1, "cost": [{"count": 3, "currency": "Mystic Coin"}]},
            {"vendors": ["B"], "quantity": 1, "cost": [{"count": 100, "currency": "Spirit Shard"}]},
            {"vendors": ["C"], "quantity": 2, "cost": [{"count": 50, "currency": "Spirit Shard"}]},
        ]
    }
    wiki = FakeWiki(offers=offers, items={4: {"title": "Ore", "hint": "Mined.", "description": ""}})
    result = await item_sources(ctx_for(gw2, wiki, {"wallet", "progression"}), [4, 6], {4: 3, 6: 1})

    ore, shard = result["items"]
    assert [o["vendors"] for o in ore["vendors"]] == [["C"], ["B"], ["A"]]  # the wallet can pay C, but not B
    assert ore["vendors"][0] == {"vendors": ["C"], "total_cost": "100 Spirit Shard", "wallet_can_pay": True}
    assert ore["how"] == "Mined."
    assert shard["achievement"] == {"name": "Collection 101", "id": 101, "progress": "2/5"}
    assert result["wallet_needed_for_first_offers"] == [{"currency": "Spirit Shard", "need": 100, "have": 150}]


def test_rank_offers_prefers_the_offer_the_wallet_covers_most_when_none_can_be_paid():
    magic = [{"count": 96, "currency": "Coin"}, {"count": 100, "currency": "Volatile Magic"}]
    offers = [
        {"vendors": ["Magic"], "quantity": 1, "cost": magic},
        {"vendors": ["Karma"], "quantity": 1, "cost": [{"count": 2100, "currency": "Karma"}]},
    ]
    ids = {"Coin": 1, "Karma": 2, "Volatile Magic": 45}
    ranked = rank_offers(offers, 410, {1: 10**6, 2: 825_039, 45: 16_996}, ids)
    assert [o["vendors"] for o, _ in ranked] == [["Karma"], ["Magic"]]


def test_currency_ids_match_singular_wiki_names():
    ids = currency_ids({1: {"id": 1, "name": "Tales of Dungeon Delving"}, 2: {"id": 2, "name": "Canach Coins"}})
    assert (ids["Tale of Dungeon Delving"], ids["Canach Coin"], ids["Canach Coins"]) == (1, 2, 2)


@respx.mock
async def test_account_achievements_without_progress_is_empty(gw2):
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api({"/account/achievements": {}}))
    assert await account_achievements(ctx_for(gw2, None), [1, 2]) == {}


def test_wiki_counter_per_call_allowance_keeps_the_run_limit():
    deps: Any = SimpleNamespace(wiki_fetches=0, session=SimpleNamespace(wiki_fetches=0))
    plan_fetch = wiki_counter(deps, per_call=2)
    plan_fetch()
    plan_fetch()
    with pytest.raises(WikiLimitReached):
        plan_fetch()
    assert (deps.wiki_fetches, deps.session.wiki_fetches) == (0, 2)
    wiki_counter(deps)()
    assert (deps.wiki_fetches, deps.session.wiki_fetches) == (1, 3)


@respx.mock
async def test_rewards_index_skips_repeating_achievements(gw2):
    assert achievements_by_reward(gw2) == {}
    route = respx.get(f"{BASE_URL}/achievements")
    route.side_effect = [
        httpx.Response(200, json=[1, 2, 3, 4]),
        httpx.Response(
            200,
            json=[
                {"id": 1, "rewards": [{"type": "Item", "id": 100, "count": 1}, {"type": "Mastery", "id": 5}]},
                {"id": 2, "flags": ["Permanent"], "rewards": [{"type": "Item", "id": 100, "count": 1}]},
                {"id": 3, "flags": ["Daily"], "rewards": [{"type": "Item", "id": 19976, "count": 1}]},
                {"id": 4},
            ],
        ),
    ]
    await build_rewards_index(gw2)
    assert achievements_by_reward(gw2) == {100: [1, 2]}

    await build_rewards_index(gw2)  # the next day: achievements come from the cache
    assert route.call_count == 2


async def test_list_legendaries_of_a_kind(gw2):
    result = await list_legendaries(ctx_for(gw2, FakeWiki()), "Weapon")
    assert result == {"legendaries": [{"name": "Aurene's Scale", "type": "Shield", "id": 96028}]}


@respx.mock
async def test_plan_uses_a_known_source_of_an_item_to_get(gw2, monkeypatch):
    monkeypatch.setattr("app.tools.legendary.SOURCES", {6: "World Completion: Central Tyria"})
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api({"/currencies": {}}))
    returned = await plan_legendary(ctx_for(gw2, FakeWiki(FORGE)), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    result: Any = returned.return_value
    assert [s["how"] for s in result["steps"] if s["item"] == "Shard"] == ["World Completion: Central Tyria"]


class DownWiki(FakeWiki):
    async def vendor_offers(self, ids, on_fetch=None):
        raise WikiUnavailable()

    async def achievements(self, ids, on_fetch=None):
        return {i: self.achievements_[i] for i in ids if i in self.achievements_}

    async def reward_tracks(self, ids, on_fetch=None):
        raise WikiUnavailable()


@respx.mock
async def test_plan_says_when_the_wiki_is_down(gw2):
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api({"/currencies": {}}))
    returned = await plan_legendary(ctx_for(gw2, DownWiki(FORGE)), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    result: Any = returned.return_value
    assert [s["item"] for s in result["steps"]][:2] == ["Legend", "Gift"]
    assert any("could not be read from the wiki" in n for n in result["notes"])


@respx.mock
async def test_item_sources_says_when_the_wiki_is_down(gw2):
    gw2.cache.set(REWARDS_KEY, {})
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api())
    result = await item_sources(ctx_for(gw2, DownWiki()), [4], {4: 1})
    assert [i["item"] for i in result["items"]] == ["Ore"]
    assert any("missing for now" in n for n in result["notes"])


@respx.mock
async def test_plan_gets_a_gear_part_in_its_own_quest(gw2):
    items = ITEMS | {3: {"id": 3, "name": "Precursor", "type": "Weapon"}}
    respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api({"/items": items}))
    returned = await plan_legendary(ctx_for(gw2, FakeWiki(FORGE)), 1, "Legend")
    assert isinstance(returned, ToolReturn)
    gift, precursor, legend = returned.metadata["plan"]["fast"]["quests"]
    assert (precursor["make"], precursor["needs"], precursor["cost"]) == ("obtain", [], {1: 100})
    assert precursor["objectives"] == [
        {"id": 3, "name": "Precursor", "have": 0, "need": 1, "kind": "buy", "cost": {1: 100}},
    ]
    assert legend["needs"] == ["Gift", "Precursor"]
    assert legend["cost"] == {1: 200}  # 2 Ore, now that the Precursor has its own quest

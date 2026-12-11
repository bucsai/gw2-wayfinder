from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx

from app.anonymize import Pseudonymizer
from app.cache import Cache
from app.gw2 import BASE_URL, GW2Client
from app.tools import after_fees
from app.tools.account import character_details, trading_post_orders, wizards_vault
from app.tools.public import find_item, get_prices, get_recipes, get_skills, get_specializations, wiki_page

ITEMS = [{"id": 1, "name": "Mystic Coin"}, {"id": 2, "name": "Glob of Ectoplasm"}]


@pytest.fixture
async def ctx():
    with respx.mock:
        respx.get(f"{BASE_URL}/items").respond(200, json=ITEMS)
        with Cache(":memory:") as cache:
            async with httpx.AsyncClient() as http:
                ctx: Any = SimpleNamespace(deps=SimpleNamespace(gw2=GW2Client(http, cache), key="KEY"))
                yield ctx


def test_after_fees():
    assert after_fees(10000) == 8500  # 5% listing + 10% exchange
    assert after_fees(10000, listed=True) == 9000
    assert after_fees(1) == 0  # each fee is at least 1 copper, never below 0
    assert after_fees(10) == 8  # fees round half up: 0.5c -> 1c, 1c
    assert after_fees(150) == 127  # 7.5c -> 8c, 15c


async def test_get_prices_adds_net_values_and_totals(ctx):
    respx.get(f"{BASE_URL}/commerce/prices").respond(
        200,
        json=[
            {"id": 1, "buys": {"unit_price": 10000, "quantity": 5}, "sells": {"unit_price": 12000, "quantity": 7}},
            {"id": 2, "buys": {"unit_price": 2000, "quantity": 5}, "sells": {"unit_price": 0, "quantity": 0}},
        ],
    )
    result = await get_prices(ctx, [1, 2], {1: 3, 2: 10})

    coin = result["prices"][0]
    assert coin["buy_net"] == "85s"
    assert coin["sell_net"] == "1g 2s"
    assert coin["quantity"] == 3
    assert coin["sell_net_total"] == "3g 6s"
    assert result["prices"][1]["sell_net"] == "0c"  # no listings
    assert list(result["totals"]) == ["buy", "buy_net", "sell", "sell_net"]
    assert result["totals"] == {"buy": "5g", "buy_net": "4g 25s", "sell": "3g 60s", "sell_net": "3g 6s"}


async def test_get_prices_without_quantities_has_no_totals(ctx):
    respx.get(f"{BASE_URL}/commerce/prices").respond(
        200, json=[{"id": 1, "buys": {"unit_price": 100, "quantity": 1}, "sells": {"unit_price": 200, "quantity": 1}}]
    )
    result = await get_prices(ctx, [1])
    assert "totals" not in result
    assert "quantity" not in result["prices"][0]


async def test_get_recipes_names_item_ingredients(ctx):
    respx.get(f"{BASE_URL}/recipes/search").respond(200, json=[7])
    recipe = {
        "id": 7,
        "disciplines": ["Artificer"],
        "min_rating": 400,
        "output_item_count": 1,
        "ingredients": [{"type": "Item", "id": 1, "count": 2}, {"type": "Currency", "id": 9, "count": 5}],
    }
    respx.get(f"{BASE_URL}/recipes").respond(200, json=[recipe])
    result = await get_recipes(ctx, 3)

    assert result["recipes"][0]["ingredients"] == [
        {"name": "Mystic Coin", "id": 1, "count": 2},
        {"name": "Currency 9", "id": 9, "count": 5},
    ]


async def test_trading_post_orders_adds_totals(ctx):
    respx.get(f"{BASE_URL}/commerce/transactions/current/buys").respond(
        200, json=[{"item_id": 1, "price": 9000, "quantity": 2}, {"item_id": 2, "price": 2000, "quantity": 10}]
    )
    respx.get(f"{BASE_URL}/commerce/transactions/current/sells").respond(
        200, json=[{"item_id": 1, "price": 13000, "quantity": 4}]
    )
    respx.get(f"{BASE_URL}/commerce/delivery").respond(200, json={"coins": 0, "items": []})
    result = await trading_post_orders(ctx)

    assert result["buy_orders"][0]["total"] == "1g 80s"
    assert result["buy_orders_total"] == "3g 80s"
    assert result["listings_total"] == "5g 20s"
    assert result["listings_net_total"] == "4g 68s"  # only the 10% exchange fee is still due


async def test_wizards_vault_lists_objectives_per_period(ctx):
    objective = {
        "title": "Complete 3 events",
        "track": "PvE",
        "acclaim": 10,
        "progress_current": 1,
        "progress_complete": 3,
        "claimed": False,
    }
    respx.get(f"{BASE_URL}/account/wizardsvault/daily").respond(200, json={"objectives": [objective]})
    respx.get(f"{BASE_URL}/account/wizardsvault/weekly").respond(200, json={"objectives": []})
    respx.get(f"{BASE_URL}/account/wizardsvault/special").respond(200, json={})
    result = await wizards_vault(ctx)

    assert result["daily"] == [
        {"objective": "Complete 3 events", "track": "PvE", "acclaim": 10, "progress": "1/3", "claimed": False}
    ]
    assert result["weekly"] == [] and result["special"] == []


async def test_character_details_returns_skill_bars(ctx):
    pseudo = Pseudonymizer()
    alias = pseudo.alias("Real Name", "character")
    ctx.deps.session = SimpleNamespace(pseudo=pseudo)
    build = {
        "specializations": [],
        "skills": {"heal": 10, "utilities": [11, 12, None], "elite": 13},
        "aquatic_skills": {"heal": 10, "utilities": [11, None, None], "elite": None},
    }
    respx.get(f"{BASE_URL}/characters/Real%20Name").respond(
        200,
        json={"profession": "Warrior", "level": 80, "build_tabs": [{"is_active": True, "build": build}]},
    )
    names = {10: "Healing Signet", 11: "Bulls Charge", 12: "Shake It Off!", 13: "Signet of Rage"}
    respx.get(f"{BASE_URL}/skills").respond(200, json=[{"id": i, "name": n} for i, n in names.items()])
    result = await character_details(ctx, alias)

    def skill(id_):
        return {"name": names[id_], "id": id_}

    assert result["skills"] == {"heal": skill(10), "utilities": [skill(11), skill(12), None], "elite": skill(13)}
    assert result["aquatic_skills"] == {"heal": skill(10), "utilities": [skill(11), None, None], "elite": None}


async def test_character_details_returns_legends_and_pets(ctx):
    pseudo = Pseudonymizer()
    alias = pseudo.alias("Real Name", "character")
    ctx.deps.session = SimpleNamespace(pseudo=pseudo)
    build = {
        "specializations": [],
        "legends": ["Legend2", "Legend5"],
        "aquatic_legends": ["Legend2", None],
        "pets": {"terrestrial": [1, 2], "aquatic": [3, None]},
    }
    respx.get(f"{BASE_URL}/characters/Real%20Name").respond(
        200, json={"profession": "Revenant", "level": 80, "build_tabs": [{"is_active": True, "build": build}]}
    )
    respx.get(f"{BASE_URL}/legends").respond(200, json=[{"id": "Legend2", "swap": 20}, {"id": "Legend5", "swap": 50}])
    respx.get(f"{BASE_URL}/skills").respond(
        200, json=[{"id": 20, "name": "Legendary Assassin Stance"}, {"id": 50, "name": "Legendary Renegade Stance"}]
    )
    respx.get(f"{BASE_URL}/pets").respond(
        200,
        json=[
            {"id": 1, "name": "Juvenile Jaguar"},
            {"id": 2, "name": "Juvenile Wolf"},
            {"id": 3, "name": "Juvenile Shark"},
        ],
    )
    result = await character_details(ctx, alias)

    assassin = {"name": "Legendary Assassin Stance", "id": 20}
    assert result["legends"] == [assassin, {"name": "Legendary Renegade Stance", "id": 50}]
    assert result["aquatic_legends"] == [assassin]
    assert result["pets"] == {"terrestrial": ["Juvenile Jaguar", "Juvenile Wolf"], "aquatic": ["Juvenile Shark"]}


async def test_get_specializations_returns_traits_with_ids(ctx):
    respx.get(f"{BASE_URL}/specializations").respond(
        200,
        json=[
            {
                "id": 75,
                "name": "Amalgam",
                "profession": "Engineer",
                "elite": True,
                "minor_traits": [1],
                "major_traits": [2],
            }
        ],
    )
    respx.get(f"{BASE_URL}/traits").respond(
        200,
        json=[
            {"id": 1, "name": "Experimental Union", "tier": 1, "description": "Grants <c=@abilitytype>stances</c>."},
            {"id": 2, "name": "Stainless Steel", "tier": 1, "description": ""},
        ],
    )
    result = await get_specializations(ctx, [75, 9999])

    spec = result["specializations"][0]
    assert spec["minor_traits"] == [
        {"id": 1, "name": "Experimental Union", "tier": "Adept", "description": "Grants stances."}
    ]
    assert spec["major_traits"][0]["id"] == 2
    assert result["unknown_ids"] == [9999]


async def test_get_skills_returns_recharge(ctx):
    skill = {
        "id": 5503,
        "name": "Signet of Restoration",
        "description": "Signet Passive: Heal.",
        "slot": "Heal",
        "professions": ["Elementalist"],
        "facts": [{"type": "AttributeAdjust", "value": 3275}, {"type": "Recharge", "value": 20}],
    }
    respx.get(f"{BASE_URL}/skills").respond(200, json=[skill])
    result = await get_skills(ctx, [5503])

    assert result["skills"][0]["recharge"] == 20
    assert result["skills"][0]["weapon_type"] is None


class PageWiki:
    async def page(self, title, on_fetch=None):
        return {"title": title, "ids": [1], "text": ("a" * 2499 + "\n") * 5} if title == "Long" else None


async def test_wiki_page_reads_long_pages_in_parts_at_line_breaks():
    ctx: Any = SimpleNamespace(deps=SimpleNamespace(wiki=PageWiki()))
    first = await wiki_page(ctx, "Long")
    assert first["ids"] == [1]
    assert first["text"].endswith("a\n\n[5,000 more characters: call again with offset=7500]")
    last = await wiki_page(ctx, "Long", 7500)
    assert last["text"] == ("a" * 2499 + "\n") * 2
    assert "error" in await wiki_page(ctx, "Nope")


class FindWiki:
    def __init__(self):
        self.searched = []

    async def legendaries(self, on_fetch=None):
        return [
            {"name": "Aurene's Scale", "id": 96028, "type": "Shield"},
            {"name": "Legendary Relic", "id": 101582, "type": "Relic"},
            {"name": "The Bifrost", "id": 19672, "type": "Staff"},
            {"name": "The Bifrost Shield", "id": 1, "type": "Shield"},
        ]

    async def search(self, query, on_fetch=None):
        self.searched.append(query)
        return [{"title": "Mystic Coin", "snippet": ""}, {"title": "Mystic Forge", "snippet": ""}]

    async def item_ids(self, titles, on_fetch=None):
        return {"Mystic Coin": 19976} if "Mystic Coin" in titles else {}


def find_ctx(wiki) -> Any:
    session = SimpleNamespace(wiki_fetches=0)
    return SimpleNamespace(deps=SimpleNamespace(wiki=wiki, session=session, wiki_fetches=0))


async def test_find_item_matches_legendaries_by_name_and_type():
    wiki = FindWiki()
    ctx = find_ctx(wiki)
    assert await find_item(ctx, "aurene's shield") == {"items": [{"name": "Aurene's Scale", "id": 96028}]}
    assert await find_item(ctx, "legendary staff") == {"items": [{"name": "The Bifrost", "id": 19672}]}
    assert await find_item(ctx, "Legendary Relic") == {"items": [{"name": "Legendary Relic", "id": 101582}]}
    bifrost = await find_item(ctx, "the bifrost")
    assert bifrost["items"][0] == {"name": "The Bifrost", "id": 19672}  # exact name first
    assert wiki.searched == []


async def test_find_item_searches_the_wiki_for_other_items():
    wiki = FindWiki()
    assert await find_item(find_ctx(wiki), "mystic coin") == {"items": [{"name": "Mystic Coin", "id": 19976}]}
    assert wiki.searched == ["mystic coin"]

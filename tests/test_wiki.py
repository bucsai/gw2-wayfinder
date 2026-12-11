import asyncio
import time

import httpx
import pytest
import respx

from app.cache import Cache
from app.config import USER_AGENT
from app.wiki import (
    API_URL,
    CACHE_TTL,
    DEFAULT_PAUSE,
    IMAGES_URL,
    WikiClient,
    WikiUnavailable,
    _retry_after,
    html_to_text,
)

PAGE = {
    "parse": {
        "title": "Mystic Coin",
        "wikitext": "{{item infobox\n| rarity = rare\n| id = 19976\n}}\nText",
        "text": '<p>Used in the <a href="/x">Mystic Forge</a>.<span class="mw-editsection">[edit]</span></p>',
    }
}


@pytest.fixture
async def wiki(monkeypatch):
    monkeypatch.setattr("app.wiki.MIN_INTERVAL", 0)
    with Cache(":memory:") as cache:
        async with httpx.AsyncClient() as http:
            yield WikiClient(http, cache)


@respx.mock
async def test_page_is_parsed_and_cached(wiki):
    route = respx.get(API_URL).respond(200, json=PAGE)
    page = await wiki.page("mystic_Coin")
    assert page == {"title": "Mystic Coin", "ids": [19976], "text": "Used in the Mystic Forge."}
    assert await wiki.page("Mystic Coin") == page
    assert route.call_count == 1
    request = route.calls.last.request
    assert request.headers["User-Agent"] == USER_AGENT
    assert request.url.params["maxlag"] == "5"


@respx.mock
async def test_missing_page_is_cached(wiki):
    route = respx.get(API_URL).respond(200, json={"error": {"code": "missingtitle"}})
    assert await wiki.page("Nope") is None
    assert await wiki.page("Nope") is None
    assert route.call_count == 1


@respx.mock
async def test_cached_page_expires(wiki, monkeypatch):
    route = respx.get(API_URL).respond(200, json={"error": {"code": "missingtitle"}})
    await wiki.page("Nope")
    now = time.time()
    monkeypatch.setattr("app.cache.time.time", lambda: now + CACHE_TTL + 1)
    await wiki.page("Nope")
    assert route.call_count == 2


@respx.mock
async def test_identical_requests_are_merged(wiki):
    route = respx.get(API_URL).respond(200, json={"query": {"search": [{"title": "A", "snippet": "<b>a</b>"}]}})
    results = await asyncio.gather(wiki.search("a"), wiki.search("A "))
    assert results == [[{"title": "A", "snippet": "a"}]] * 2
    assert route.call_count == 1


@respx.mock
async def test_throttling_pauses_without_retry(wiki):
    route = respx.get(API_URL).respond(429, headers={"Retry-After": "30"})
    with pytest.raises(WikiUnavailable):
        await wiki.search("a")
    with pytest.raises(WikiUnavailable):
        await wiki.search("b")
    assert route.call_count == 1


@pytest.mark.parametrize("code", ["maxlag", "internal_api_error_DBConnectionError"])
@respx.mock
async def test_api_errors_pause_and_are_not_cached(wiki, code):
    route = respx.get(API_URL).respond(200, json={"error": {"code": code}})
    with pytest.raises(WikiUnavailable):
        await wiki.page("a")
    with pytest.raises(WikiUnavailable):
        await wiki.page("b")
    assert route.call_count == 1

    wiki._paused_until = 0
    route.respond(200, json=PAGE)
    assert (await wiki.page("a"))["ids"] == [19976]


@respx.mock
async def test_on_fetch_only_called_for_network_requests(wiki):
    respx.get(API_URL).respond(200, json=PAGE)
    calls = []
    await wiki.page("Mystic Coin", on_fetch=lambda: calls.append(1))
    await wiki.page("Mystic Coin", on_fetch=lambda: calls.append(1))
    assert calls == [1]


def test_html_to_text_skips_navboxes():
    html = '<h2>Title</h2><table><tr><td>a</td><td>b</td></tr></table><div class="navbox"><p>nav</p></div>'
    assert html_to_text(html) == "Title\n\n| a | b"


IMAGE_URL = IMAGES_URL + "d/db/Warrior_tango_icon_48px.png"


def image_info(url: str) -> dict:
    return {"query": {"pages": [{"title": "File:A.png", "imageinfo": [{"url": url}]}]}}


@respx.mock
async def test_image_is_fetched_once_and_cached(wiki):
    api = respx.get(API_URL).respond(200, json=image_info(IMAGE_URL))
    image = respx.get(IMAGE_URL).respond(200, content=b"png", headers={"Content-Type": "image/png"})
    for _ in range(2):
        assert await wiki.image("A.png") == {"type": "image/png", "data": "cG5n"}
    assert api.calls.last.request.url.params["titles"] == "File:A.png"
    assert api.call_count == image.call_count == 1
    assert image.calls.last.request.headers["User-Agent"] == USER_AGENT


@respx.mock
async def test_missing_image_is_cached(wiki):
    api = respx.get(API_URL).respond(200, json={"query": {"pages": [{"title": "File:A.png", "missing": True}]}})
    assert await wiki.image("A.png") is None
    assert await wiki.image("A.png") is None
    assert api.call_count == 1


@respx.mock
async def test_images_only_come_from_the_wiki(wiki):
    respx.get(API_URL).respond(200, json=image_info("https://example.com/images/a.png"))
    assert await wiki.image("A.png") is None


@respx.mock
async def test_image_errors_pause_and_are_not_cached(wiki):
    api = respx.get(API_URL).respond(200, json=image_info(IMAGE_URL))
    respx.get(IMAGE_URL).respond(503)
    with pytest.raises(WikiUnavailable):
        await wiki.image("A.png")
    with pytest.raises(WikiUnavailable):
        await wiki.image("A.png")
    assert api.call_count == 1


def num(value) -> dict:
    return {"item": [value] if value is not None else []}


def ask(results: dict, more: int | None = None) -> dict:
    data: dict = {"query": {"results": {k: {"fulltext": k, "printouts": p} for k, p in results.items()}}}
    if more:
        data["query-continue-offset"] = more
    return data


def recipe(output_id, output, ingredients, base=True) -> dict:
    return {
        "Has output game id": [output_id],
        "Has output quantity": [output],
        "Can be queried for base ingredients": ["t" if base else "f"],
        "Has ingredient with id": [
            {"Has ingredient id": num(id_), "Has ingredient quantity": num(count)} for id_, count in ingredients
        ],
    }


def offer(title, vendor, cost) -> dict:
    return {
        "Sells item": [{"fulltext": title}],
        "Has vendor": [{"fulltext": vendor}],
        "Has item quantity": [1],
        "Has item cost": [
            {"Has item value": {"item": [str(n)]}, "Has item currency": {"item": [currency]}} for n, currency in cost
        ],
    }


ITEMS = ask(
    {
        "Bloodstone Shard": {
            "Has game id": [20797],
            "Has collection hint": ["Purchased from a [[Mystic Forge]] vendor for [[Spirit Shard|shards]]."],
            "Has game description": ["A shard."],
        },
        "Gift of Exploration": {
            "Has game id": [19677],
            "Has collection hint": [],
            "Has game description": ["A gift.<br><br>Acquired from exploring all [[Central Tyria]]n maps."],
        },
    }
)


@respx.mock
async def test_items_are_cached_per_id_with_misses(wiki):
    route = respx.get(API_URL).respond(200, json=ITEMS)
    items = await wiki.items([20797, 19677, 1])
    assert items == {
        20797: {
            "title": "Bloodstone Shard",
            "hint": "Purchased from a Mystic Forge vendor for shards.",
            "description": "A shard.",
        },
        19677: {
            "title": "Gift of Exploration",
            "hint": "",
            "description": "A gift. Acquired from exploring all Central Tyrian maps.",
        },
    }
    assert "[[Has game id::20797||19677||1]]" in route.calls.last.request.url.params["query"]
    assert await wiki.items([1, 20797]) == {20797: items[20797]}
    assert route.call_count == 1


@respx.mock
async def test_cached_items_expire(wiki, monkeypatch):
    route = respx.get(API_URL).respond(200, json=ITEMS)
    await wiki.items([20797, 1])
    now = time.time()
    monkeypatch.setattr("app.cache.time.time", lambda: now + CACHE_TTL + 1)
    await wiki.items([20797, 1])
    assert route.call_count == 2


@respx.mock
async def test_item_ids_by_title(wiki):
    route = respx.get(API_URL).respond(
        200, json=ask({"Seer Runestone": {"Has game id": [109666]}, "Spirit Shard": {"Has game id": []}})
    )
    assert await wiki.item_ids(["Seer Runestone", "Spirit Shard"]) == {"Seer Runestone": 109666}
    assert route.calls.last.request.url.params["query"].startswith(
        "[[Seer Runestone||Spirit Shard]][[Has context::Item]]"
    )


@respx.mock
async def test_forge_recipes_prefer_average_recipes_and_skip_unknown_ingredients(wiki):
    route = respx.get(API_URL).respond(
        200,
        json=ask(
            {
                "Mystic Clover#recipe2": recipe(19675, 10, [(19976, 10), (19721, 10)], base=False),
                "Mystic Clover#recipe1": recipe(19675, 1, [(19976, 1), (19721, 1)], base=False),
                "Mystic Clover#recipe3": recipe(19675, 0.31, [(19976, 1), (19721, 1)]),
                "Ancient Bone#recipe1": recipe(24358, 5, [(24341, 50)], base=False),
                "Gift of Twilight#recipe1": recipe(19648, 1, [(19621, 1), (None, 100)]),
            }
        ),
    )
    recipes = await wiki.forge_recipes([19675, 24358, 19648])
    assert recipes == {
        19675: [{"output": 0.31, "ingredients": [{"id": 19976, "count": 1}, {"id": 19721, "count": 1}]}],
        24358: [{"output": 5, "ingredients": [{"id": 24341, "count": 50}]}],  # flagged, but the only one
    }
    assert "|?Can be queried for base ingredients" in route.calls.last.request.url.params["query"]


@respx.mock
async def test_recipe_sheets_by_recipe_id(wiki):
    route = respx.get(API_URL).respond(
        200,
        json=ask(
            {
                "Gift of Metal#recipe1": {"Has recipe id": [6074], "Has game id": [9615]},
                "Lump of Mithrillium#recipe1": {"Has recipe id": [7319], "Has game id": []},
            }
        ),
    )
    assert await wiki.recipe_sheets([6074, 7319]) == {6074: 9615}
    assert "|?Learned from recipe sheet.Has game id" in route.calls.last.request.url.params["query"]


@respx.mock
async def test_ask_follows_continue_offset(wiki):
    route = respx.get(API_URL)
    route.side_effect = [
        httpx.Response(200, json=ask({"A#recipe1": recipe(1, 1, [(2, 1)])}, more=500)),
        httpx.Response(200, json=ask({"B#recipe1": recipe(3, 1, [(4, 1)])})),
    ]
    calls = []
    assert set(await wiki.forge_recipes([1, 3], on_fetch=lambda: calls.append(1))) == {1, 3}
    assert route.calls.last.request.url.params["query"].endswith("|offset=500")
    assert len(calls) == 2


@respx.mock
async def test_vendor_offers_query_by_title_and_merge_vendors(wiki):
    route = respx.get(API_URL)
    route.side_effect = [
        httpx.Response(200, json=ITEMS),
        httpx.Response(
            200,
            json=ask(
                {
                    "Miyani#vendor7": offer("Bloodstone Shard", "Miyani", [(200, "Spirit Shard")]),
                    "Mystic Forge Attendant#vendor7": offer(
                        "Bloodstone Shard", "Mystic Forge Attendant", [(200, "Spirit Shard")]
                    ),
                    "Lyhr#vendor1": offer("Bloodstone Shard", "Lyhr", [(3, "Mystic Coin"), (3, "Obsidian Shard")]),
                    "Miyani#vendor16": offer("Bloodstone Shard", "Miyani", [(3, "Obsidian Shard"), (3, "Mystic Coin")]),
                }
            ),
        ),
    ]
    offers = await wiki.vendor_offers([20797, 19677])
    assert offers == {
        20797: [
            {
                "vendors": ["Lyhr", "Miyani"],
                "quantity": 1,
                "cost": [{"count": 3, "currency": "Mystic Coin"}, {"count": 3, "currency": "Obsidian Shard"}],
            },
            {
                "vendors": ["Miyani", "Mystic Forge Attendant"],
                "quantity": 1,
                "cost": [{"count": 200, "currency": "Spirit Shard"}],
            },
        ]
    }
    query = route.calls.last.request.url.params["query"]
    assert query.startswith("[[Sells item::Bloodstone Shard||Gift of Exploration]][[Is historical::f]]")
    assert await wiki.vendor_offers([20797, 19677]) == offers
    assert route.call_count == 2


@respx.mock
async def test_reward_tracks_by_title_with_modes(wiki):
    def entry(title):
        return {"Has reward track item": [{"fulltext": title}], "Has reward track item game mode": ["WvW"]}

    route = respx.get(API_URL)
    route.side_effect = [
        httpx.Response(200, json=ITEMS),
        httpx.Response(
            200,
            json=ask(
                {
                    "Shard Track#a": entry("Bloodstone Shard"),
                    "Shard Track#b": entry("Bloodstone Shard") | {"Has reward track item game mode": ["PvP"]},
                    "Other Track#a": entry("Other Item"),
                }
            ),
        ),
    ]
    assert await wiki.reward_tracks([20797, 19677]) == {20797: {"Shard Track": ["WvW", "PvP"]}}
    query = route.calls.last.request.url.params["query"]
    assert query.startswith("[[Has reward track item::Bloodstone Shard||Gift of Exploration]]")


@respx.mock
async def test_achievements_by_title_with_their_collection(wiki):
    def entry(title, id_, collection):
        return {
            "Gives item": [{"fulltext": title}],
            "Has game id": [id_],
            "Has canonical name": [f"Achievement {id_}"],
            "Has game description": ["Unlock all [[Shard]] skins."],
            "Has achievement collection": collection,
        }

    route = respx.get(API_URL)
    route.side_effect = [
        httpx.Response(200, json=ITEMS),
        httpx.Response(
            200,
            json=ask(
                {
                    "Shards#achievement2": entry("Bloodstone Shard", 2, []),
                    "Shards#achievement1": entry("Bloodstone Shard", 1, ["Shard Helmet (skin)~Shard Boots (skin)"]),
                    "Other#achievement3": entry("Other Item", 3, []) | {"Has game id": []},
                }
            ),
        ),
    ]
    assert await wiki.achievements([20797, 19677]) == {
        20797: {
            "id": 1,
            "name": "Achievement 1",
            "requirement": "Unlock all Shard skins.",
            "collection": ["Shard Helmet (skin)", "Shard Boots (skin)"],
        }
    }
    query = route.calls.last.request.url.params["query"]
    assert query.startswith("[[Has achievement category::+]][[Gives item::Bloodstone Shard||Gift of Exploration]]")


@pytest.mark.parametrize(
    "failed",
    [
        {"warnings": {"ask": {"warnings": "Query timed out"}}, "query": {"results": []}},
        {"query": {"results": [], "errors": ["Query timed out"]}},
        {"batchcomplete": True},
    ],
)
@respx.mock
async def test_failed_query_is_not_cached_and_pauses(wiki, failed):
    route = respx.get(API_URL).respond(200, json=failed)
    with pytest.raises(WikiUnavailable):
        await wiki.items([20797])
    with pytest.raises(WikiUnavailable):
        await wiki.items([20797])
    assert route.call_count == 1

    wiki._paused_until = 0
    route.respond(200, json=ITEMS)
    assert 20797 in await wiki.items([20797])


def search(titles, suggestion=None) -> dict:
    query: dict = {"search": [{"title": t, "snippet": ""} for t in titles]}
    if suggestion:
        query["searchinfo"] = {"suggestion": suggestion}
    return {"query": query}


@respx.mock
async def test_search_follows_the_suggested_spelling(wiki):
    route = respx.get(API_URL)
    route.side_effect = [
        httpx.Response(200, json=search(["Tyria (world)"], suggestion="wages of stars")),
        httpx.Response(200, json=search(["Wages of Stars"])),
    ]
    calls = []
    results = await wiki.search("Wage of Stars", on_fetch=lambda: calls.append(1))
    assert [r["title"] for r in results] == ["Wages of Stars"]
    assert route.calls.last.request.url.params["srsearch"] == "wages of stars"
    assert len(calls) == 2
    assert await wiki.search("wage of stars") == results
    assert route.call_count == 2


@respx.mock
async def test_search_keeps_an_exact_title_match(wiki):
    route = respx.get(API_URL).respond(200, json=search(["Zap", "Bolt"], suggestion="map"))
    assert [r["title"] for r in await wiki.search("zap")] == ["Zap", "Bolt"]
    assert route.call_count == 1


@respx.mock
async def test_legendaries_are_listed_once_and_cached(wiki):
    def item(id_, kind, type_):
        return {"Has game id": [id_], "Has equipment supertype": [{"fulltext": kind}], "Has item type": [type_]}

    route = respx.get(API_URL).respond(
        200,
        json=ask(
            {
                "Bolt": item(30699, "Weapon", "Sword"),
                "Aurene's Scale": item(96028, "Weapon", "Shield"),
                "No Id": {"Has game id": [], "Has equipment supertype": [{"fulltext": "Armor"}], "Has item type": []},
            }
        ),
    )
    found = await wiki.legendaries()
    assert found == [
        {"name": "Aurene's Scale", "id": 96028, "kind": "Weapon", "type": "Shield"},
        {"name": "Bolt", "id": 30699, "kind": "Weapon", "type": "Sword"},
    ]
    assert await wiki.legendaries() == found
    assert route.call_count == 1
    assert (
        "[[Has equipment supertype::Weapon||Armor||Trinket||Back item]]" in route.calls.last.request.url.params["query"]
    )


@respx.mock
async def test_network_errors_pause(wiki):
    route = respx.get(API_URL).mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(WikiUnavailable):
        await wiki.page("a")
    with pytest.raises(WikiUnavailable):
        await wiki.page("b")
    assert route.call_count == 1


@pytest.mark.parametrize(("header", "pause"), [("soon", DEFAULT_PAUSE), ("1", 5), ("9999", 600)])
async def test_retry_after_is_kept_within_bounds(header, pause):
    assert _retry_after(httpx.Response(503, headers={"Retry-After": header})) == pause


@pytest.mark.parametrize(
    "title",
    [
        "https://wiki.guildwars2.com/wiki/Mystic_Coin#Acquisition",
        "wiki.guildwars2.com/wiki/Mystic%20Coin",
        "https://wiki.guildwars2.com/index.php?title=Mystic_Coin&action=edit",
        "Mystic Coin#Acquisition",
    ],
)
@respx.mock
async def test_page_accepts_links_and_sections(wiki, title):
    route = respx.get(API_URL).respond(200, json=PAGE)
    await wiki.page(title)
    assert route.calls.last.request.url.params["page"] == "Mystic Coin"


@respx.mock
async def test_search_turns_a_link_into_its_title(wiki):
    route = respx.get(API_URL).respond(200, json={"query": {"search": []}})
    await wiki.search("https://wiki.guildwars2.com/wiki/Legendary_Relic#Acquisition")
    assert route.calls.last.request.url.params["srsearch"] == "Legendary Relic"

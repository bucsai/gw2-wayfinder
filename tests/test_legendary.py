import httpx
import pytest
import respx

from app.cache import Cache
from app.gw2 import BASE_URL, GW2Client
from app.tools.legendary import achievements_by_reward, build_rewards_index


@pytest.fixture
async def gw2():
    with Cache(":memory:") as cache:
        async with httpx.AsyncClient() as http:
            yield GW2Client(http, cache)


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

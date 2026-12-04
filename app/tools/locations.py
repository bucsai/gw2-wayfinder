"""Where vendors are: their area and map from the wiki, and the waypoint nearest the area from the GW2 API."""

import math

from app.gw2 import GW2Client, GW2Error
from app.tools import STATIC_TTL
from app.wiki import WikiClient


async def nearest_waypoint(gw2: GW2Client, map_id: int, sector_id: int) -> dict | None:
    """{name, chat_link} of the map's waypoint nearest the sector's center. A sector is on one floor of the map only,
    so the floors are tried in turn, the default one first."""
    found = (await gw2.get_many("/maps", [map_id], STATIC_TTL)).get(map_id)
    if not found:
        return None
    floors = [found["default_floor"], *(f for f in found["floors"] if f != found["default_floor"])]
    for floor in floors:
        path = f"/continents/{found['continent_id']}/floors/{floor}/regions/{found['region_id']}/maps/{map_id}"
        try:
            data = await gw2.get_cached(path, STATIC_TTL)
        except GW2Error:
            continue
        sector = data.get("sectors", {}).get(str(sector_id))
        if not sector:
            continue
        waypoints = [p for p in data.get("points_of_interest", {}).values() if p.get("type") == "waypoint"]
        if not waypoints:
            return None
        nearest = min(waypoints, key=lambda p: math.dist(p["coord"], sector["coord"]))
        return {"name": nearest["name"], "chat_link": nearest["chat_link"]}
    return None


async def vendor_locations(gw2: GW2Client, wiki: WikiClient, vendors, on_fetch) -> dict[str, dict]:
    """{vendor: {location, waypoint}} for vendors the wiki places. location is such as "Statics Union, Rata Sum",
    waypoint {name, chat_link} or None. Raises the wiki's errors."""
    found = await wiki.vendor_locations(vendors, on_fetch)
    maps = await gw2.get_many("/maps", {f["map"] for f in found.values() if f["map"]}, STATIC_TTL)
    result = {}
    for vendor, f in found.items():
        map_name = maps.get(f["map"], {}).get("name")
        waypoint = await nearest_waypoint(gw2, f["map"], f["sector"]) if f["map"] and f["sector"] else None
        location = f["area"] if not map_name or map_name == f["area"] else f"{f['area']}, {map_name}"
        result[vendor] = {"location": location, "waypoint": waypoint}
    return result

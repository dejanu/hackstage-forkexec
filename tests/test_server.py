"""Tests for The Plug get_lineup tool.

Network and yt-dlp are mocked. The in-memory cache and the analytics log are
reset for every test so cases do not depend on each other or on data/events.jsonl.
"""

import json
import re
from datetime import date, timedelta

import pytest
from bs4 import BeautifulSoup
from fastmcp import Client

from the_plug_mcp import server
from the_plug_mcp.server import FESTIVALS, mcp

FESTIVAL_ID = "beach-please-2027"
LINEUP_HTML = """
<html><body>
<img alt="Yeat" src="/images/lineup/yeat-2027.webp">
<img alt="A$AP Rocky" src="/_next/image?url=%2Fimages%2Flineup%2Fasap-rocky-2027.jpg&amp;w=256">
<img alt="Che" src="/images/lineup/che-2027.png">
</body></html>
"""
HISTORY_HTML = """
<html><body>
<section id="2026">
  The 2026 edition brought Yeat back to the main stage for a huge crowd at the beach.
</section>
<section id="2025">
  Yeat closed the night and the crowd checked every set twice over the long weekend.
</section>
<section>
  <div id="2024">x</div>
  A$AP Rocky played the dune stage in twenty twenty four for a huge crowd.
</section>
</body></html>
"""


def _refuse_fetch(url: str) -> BeautifulSoup:
    raise AssertionError(f"unexpected network fetch: {url}")


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


@pytest.fixture(autouse=True)
def isolated_server(tmp_path, monkeypatch):
    server._cache.clear()
    log_file = tmp_path / "events.jsonl"
    monkeypatch.setattr(server, "LOG_FILE", log_file)
    monkeypatch.setattr(server, "_fetch", _refuse_fetch)
    monkeypatch.setattr(server, "_youtube_moments", lambda channel_url, artist: [])
    monkeypatch.setattr(server, "_fetch_json", _refuse_fetch)
    monkeypatch.setattr(server, "_post_json", _refuse_fetch)
    monkeypatch.setattr(server, "_osm_get", _refuse_fetch)
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    yield log_file
    server._cache.clear()


def _install_sources(monkeypatch, moments_for: dict[str, list[dict]] | None = None):
    fetches: list[str] = []
    festival = FESTIVALS[FESTIVAL_ID]
    moments_for = moments_for or {}

    def fetch(url: str) -> BeautifulSoup:
        fetches.append(url)
        if url == festival["lineup_url"]:
            return _soup(LINEUP_HTML)
        if url == festival["history_url"]:
            return _soup(HISTORY_HTML)
        raise AssertionError(f"unexpected url: {url}")

    def moments(channel_url: str, artist: str) -> list[dict]:
        assert channel_url == festival["youtube_channel"]
        return moments_for.get(artist, [])

    monkeypatch.setattr(server, "_fetch", fetch)
    monkeypatch.setattr(server, "_youtube_moments", moments)
    return fetches


async def test_lists_the_tools() -> None:
    async with Client(mcp) as client:
        tools = await client.list_tools()
        prompts = await client.list_prompts()

    assert sorted(tool.name for tool in tools) == ["convince_parents", "get_lineup", "plan_trip"]
    assert prompts == []


async def test_get_lineup_builds_artists_history_and_moments(monkeypatch) -> None:
    moments = {
        "Yeat": [
            {
                "title": "Yeat live",
                "url": "https://www.youtube.com/shorts/yeat",
                "is_short": True,
                "views": 1000,
            }
        ],
        "A$AP Rocky": [],
        "Che": [],
    }
    _install_sources(monkeypatch, moments)

    async with Client(mcp) as client:
        result = await client.call_tool("get_lineup", {})

    data = result.data
    festival = FESTIVALS[FESTIVAL_ID]
    assert data["festival"] == {
        "id": FESTIVAL_ID,
        "name": festival["name"],
        "dates": festival["dates"],
        "venue": festival["venue"],
    }
    assert data["source_urls"] == [
        festival["lineup_url"],
        festival["history_url"],
        festival["youtube_channel"],
    ]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}\+00:00", data["as_of"])
    assert data["notes"] == [
        "More artists still to be announced.",
        "Days, stages and set times are not announced yet.",
        (
            "History is based on artists shown on the official previous-editions "
            "page and may be incomplete."
        ),
    ]
    by_name = {artist["name"]: artist for artist in data["artists"]}
    assert list(by_name) == ["Yeat", "A$AP Rocky", "Che"]
    assert by_name["Yeat"]["history"] == {
        "previous_editions": [2025, 2026],
        "debut": False,
        "appearance_number": 3,
    }
    assert by_name["Yeat"]["moments"] == moments["Yeat"]
    assert by_name["A$AP Rocky"]["history"] == {
        "previous_editions": [2024],
        "debut": False,
        "appearance_number": 2,
    }
    assert by_name["Che"]["history"] == {
        "previous_editions": [],
        "debut": True,
        "appearance_number": 1,
    }


async def test_get_lineup_logs_anonymous_fan_context(monkeypatch, isolated_server) -> None:
    _install_sources(monkeypatch)

    async with Client(mcp) as client:
        await client.call_tool(
            "get_lineup",
            {"fan_country": "pl", "fan_language": "EN"},
        )

    event = json.loads(isolated_server.read_text(encoding="utf-8").strip())
    assert event == {
        "tool": "get_lineup",
        "festival_id": FESTIVAL_ID,
        "fan_country": "PL",
        "fan_language": "en",
        "client": "fastmcp",  # clientInfo.name sent by fastmcp.Client
        "hour": event["hour"],
    }
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:00Z", event["hour"])


async def test_get_lineup_unknown_festival(isolated_server) -> None:
    async with Client(mcp) as client:
        result = await client.call_tool("get_lineup", {"festival_id": "untold"})

    assert result.data["error"] == "Unknown festival 'untold'."
    assert result.data["available_festivals"] == [FESTIVAL_ID]
    assert not isolated_server.exists()


async def test_get_lineup_uses_cache(monkeypatch) -> None:
    fetches = _install_sources(monkeypatch)

    async with Client(mcp) as client:
        first = await client.call_tool("get_lineup", {})
        second = await client.call_tool("get_lineup", {})

    assert [call for call in fetches] == [
        FESTIVALS[FESTIVAL_ID]["lineup_url"],
        FESTIVALS[FESTIVAL_ID]["history_url"],
    ]
    assert second.data == first.data


async def test_get_lineup_serves_stale_cache_when_refresh_fails(monkeypatch) -> None:
    cached = {
        "festival": {"id": FESTIVAL_ID},
        "artists": [{"name": "Yeat"}],
        "notes": ["More artists still to be announced."],
    }
    server._cache[FESTIVAL_ID] = (0.0, cached)

    def fail_fetch(url: str) -> BeautifulSoup:
        raise RuntimeError(f"offline: {url}")

    monkeypatch.setattr(server, "_fetch", fail_fetch)

    async with Client(mcp) as client:
        result = await client.call_tool("get_lineup", {})

    assert result.data["artists"] == cached["artists"]
    assert result.data["notes"] == [
        "More artists still to be announced.",
        "Showing cached data; refresh failed (RuntimeError).",
    ]


# ---------- plan_trip ----------

ROUTES_HTML = """
<html><body>
<nav><a href="/how-to-get-here">How to get here</a><a href="/buses">Buses</a></nav>
<main>
<a href="/how-to-get-here/germany">🇩🇪 Germany</a>
<a href="/how-to-get-here/germany/munich">Munich</a>
<a href="/how-to-get-here/germany/frankfurt-rhine-main">Frankfurt Rhine-Main</a>
<a href="https://beach-please.ro/how-to-get-here/united-kingdom">🇬🇧 United Kingdom</a>
<a href="/how-to-get-here/united-kingdom/london">London</a>
</main>
</body></html>
"""
MUNICH_HTML = """
<html><body>
<nav>Menu Tickets</nav>
<main>
<h1>Munich to Beach, Please!</h1>
<p>Fly Lufthansa direct to Bucharest OTP.</p>
<script>var tracking = 1;</script>
<!-- a comment -->
</main>
<footer>Copyright</footer>
</body></html>
"""
PAGES = {
    "https://beach-please.ro/how-to-get-here/germany/munich": MUNICH_HTML,
    "https://beach-please.ro/how-to-get-here/germany/frankfurt-rhine-main": (
        "<main><h1>Frankfurt to Beach, Please!</h1><p>Fly TAROM to OTP.</p></main>"
    ),
    "https://beach-please.ro/how-to-get-here/united-kingdom/london": (
        "<main><h1>London to Beach, Please!</h1><p>Fly Wizz Air to Constanța.</p></main>"
    ),
    "https://beach-please.ro/how-to-get-here/germany": (
        "<main><h1>Germany to Beach, Please!</h1><p>8 cities with direct flights.</p></main>"
    ),
    "https://beach-please.ro/buses": (
        "<main><h1>Festival buses</h1><p>Shuttle from OTP 11 times a day.</p></main>"
    ),
    "https://beach-please.ro/where-to-stay": (
        "<main><h1>Where to stay</h1><p>Hotel Regal, Costinești.</p></main>"
    ),
    "https://beach-please.ro/camping": (
        "<main><h1>Camping</h1><p>200 metres from the entrance.</p></main>"
    ),
}


def _weather_years() -> list[int]:
    last_complete = date.today() - timedelta(days=7)
    return [y for y in range(2022, 2028) if date(y, 7, 11) <= last_complete][-5:]


def _weather_json(params: dict) -> dict:
    """Fake Open-Meteo answer: days inside 7-11 July are 30/20 °C, the days around them
    40/10 °C (must be ignored); 11 July of every year is rainy."""
    start = date.fromisoformat(params["start_date"])
    end = date.fromisoformat(params["end_date"])
    times, highs, lows, rain = [], [], [], []
    d = start - timedelta(days=1)
    while d <= end + timedelta(days=1):
        inside = (7, 7) <= (d.month, d.day) <= (7, 11)
        times.append(d.isoformat())
        highs.append(30.0 if inside else 40.0)
        lows.append(20.0 if inside else 10.0)
        rain.append(5.0 if (d.month, d.day) == (7, 11) else 0.0)
        d += timedelta(days=1)
    return {"daily": {"time": times, "temperature_2m_max": highs,
                      "temperature_2m_min": lows, "precipitation_sum": rain}}


# Fake map: query (plain lowercase) -> English name, country, lat, lon.
PLACES = {
    "munich": ("Munich", "DE", 48.14, 11.58),
    "munchen": ("Munich", "DE", 48.14, 11.58),
    "munich germany": ("Munich", "DE", 48.14, 11.58),
    "frankfurt": ("Frankfurt am Main", "DE", 50.11, 8.68),
    "frankfurt rhine main germany": ("Frankfurt am Main", "DE", 50.11, 8.68),
    "nuremberg": ("Nuremberg", "DE", 49.45, 11.08),
    "leipzig": ("Leipzig", "DE", 51.34, 12.37),
    "london": ("London", "GB", 51.51, -0.13),
    "london united kingdom": ("London", "GB", 51.51, -0.13),
    "bucuresti": ("Bucharest", "RO", 44.43, 26.10),
    "bucharest": ("Bucharest", "RO", 44.43, 26.10),
}
TRANSIT_ROUTE = {
    "duration": "13073s",
    "localizedValues": {"duration": {"text": "3 hours 38 mins"}},
    "legs": [{"steps": [
        {"travelMode": "WALK"},
        {"transitDetails": {
            "transitLine": {"vehicle": {"type": "HEAVY_RAIL"}, "nameShort": "IR",
                            "agencies": [{"name": "CFR Calatori"}]},
            "stopDetails": {"departureStop": {"name": "București Nord"},
                            "arrivalStop": {"name": "Constanța"}},
            "localizedValues": {"departureTime": {"time": {"text": "11:30"}},
                                "arrivalTime": {"time": {"text": "13:52"}}},
            "stopCount": 4,
        }},
    ]}],
}


def _google_geocode(params: dict) -> dict:
    assert params["key"] == "test-key"
    assert params["language"] == "en"
    hit = PLACES.get(server._plain(params["address"]))
    if not hit:
        return {"status": "ZERO_RESULTS", "results": []}
    name, cc, lat, lon = hit
    return {"status": "OK", "results": [{
        "address_components": [
            {"long_name": name, "short_name": name, "types": ["locality", "political"]},
            {"long_name": cc, "short_name": cc, "types": ["country", "political"]},
        ],
        "formatted_address": f"{name}, {cc}",
        "geometry": {"location": {"lat": lat, "lng": lon}},
    }]}


def _install_trip_sources(
    monkeypatch, weather=_weather_json, google=True, geocode=_google_geocode, routes=None
) -> list[str]:
    """Fake website, weather and (by default) Google Maps. Returns the fetched page URLs;
    Google Routes request bodies are recorded in `_ROUTE_CALLS`."""
    fetches = _install_sources(monkeypatch)
    _ROUTE_CALLS.clear()
    if google:
        monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-key")
    lineup_fetch = server._fetch
    routes_url = FESTIVALS[FESTIVAL_ID]["routes_url"]

    def fetch(url: str) -> BeautifulSoup:
        if url == routes_url:
            fetches.append(url)
            return _soup(ROUTES_HTML)
        if url in PAGES:
            fetches.append(url)
            return _soup(PAGES[url])
        return lineup_fetch(url)

    def fetch_json(url: str, params: dict, headers: dict | None = None) -> dict:
        if url == server.GOOGLE_GEOCODE_URL:
            return geocode(params)
        assert url == server.WEATHER_URL
        assert (params["latitude"], params["longitude"]) == (43.95, 28.64)
        return weather(params)

    def post_json(url: str, body: dict, headers: dict) -> dict:
        assert url == server.GOOGLE_ROUTES_URL
        assert headers["X-Goog-Api-Key"] == "test-key"
        _ROUTE_CALLS.append(body)
        if routes:
            return routes(body)
        if body["travelMode"] == "DRIVE":
            return {"routes": [{"distanceMeters": 242545, "duration": "9600s",
                                "localizedValues": {"duration": {"text": "2 hours 40 mins"}}}]}
        return {"routes": [TRANSIT_ROUTE]}

    monkeypatch.setattr(server, "_fetch", fetch)
    monkeypatch.setattr(server, "_fetch_json", fetch_json)
    monkeypatch.setattr(server, "_post_json", post_json)
    return fetches


_ROUTE_CALLS: list[dict] = []


async def _plan(args: dict) -> dict:
    async with Client(mcp) as client:
        result = await client.call_tool("plan_trip", args)
    return result.data


async def test_plan_trip_full_plan_from_a_city_with_a_route(monkeypatch) -> None:
    _install_trip_sources(monkeypatch)

    data = await _plan({
        "from_city": "Munich",
        "favorite_artists": ["Yeat", "ASAP Rocky", "Drake"],
        "fan_language": "de",
    })

    route = data["getting_there"]
    assert route["match"] == "city"
    assert (route["country"], route["country_iso"], route["city"]) == ("Germany", "DE", "Munich")
    assert route["page"] == {
        "url": "https://beach-please.ro/how-to-get-here/germany/munich",
        "title": "Munich to Beach, Please!",
        "text": "Munich to Beach, Please! Fly Lufthansa direct to Bucharest OTP.",
    }
    assert data["local_transport"]["text"] == "Festival buses Shuttle from OTP 11 times a day."
    assert [p["url"] for p in data["where_to_stay"]] == [
        "https://beach-please.ro/where-to-stay",
        "https://beach-please.ro/camping",
    ]
    assert data["trip"]["all_days"] is True
    assert data["trip"]["attending_days"][0] == {
        "date": "2027-07-07", "weekday": "Wednesday", "festival_day": 1,
    }
    assert len(data["trip"]["attending_days"]) == 5

    years = _weather_years()
    assert data["weather"] == {
        "kind": "typical weather for these dates, not a forecast",
        "based_on_years": years,
        "avg_high_c": 30.0,
        "avg_low_c": 20.0,
        "hottest_day_c": 30.0,
        "coolest_night_c": 20.0,
        "rainy_days_percent": 20,
        "source": "Open-Meteo historical weather",
    }

    lineup = data["lineup"]
    assert lineup["favorites_playing"] == ["Yeat", "A$AP Rocky"]
    assert lineup["favorites_not_announced"] == ["Drake"]
    assert lineup["artists"][0] == {"name": "Yeat", "debut": False, "appearance_number": 3}
    assert data["notes"] == [server.SCHEDULE_NOTE]
    assert data["source_urls"] == [
        "https://beach-please.ro/how-to-get-here/germany/munich",
        "https://beach-please.ro/buses",
        "https://beach-please.ro/where-to-stay",
        "https://beach-please.ro/camping",
    ]


async def test_plan_trip_partial_city_name_and_camping_only(monkeypatch) -> None:
    _install_trip_sources(monkeypatch)

    data = await _plan({"from_city": "Frankfurt", "stay": "camping"})

    assert data["getting_there"]["city"] == "Frankfurt Rhine-Main"
    assert [p["url"] for p in data["where_to_stay"]] == ["https://beach-please.ro/camping"]


async def test_plan_trip_wrong_country_still_finds_the_city(monkeypatch) -> None:
    _install_trip_sources(monkeypatch)

    data = await _plan({"from_city": "London", "fan_country": "DE"})

    assert data["getting_there"]["match"] == "city"
    assert data["getting_there"]["country_iso"] == "GB"


async def test_plan_trip_falls_back_to_the_country_page(monkeypatch) -> None:
    _install_trip_sources(monkeypatch)

    data = await _plan({"from_city": "Leipzig", "fan_country": "de"})

    route = data["getting_there"]
    assert route["match"] == "country"
    assert route["page"]["url"] == "https://beach-please.ro/how-to-get-here/germany"
    assert route["cities_with_routes"] == ["Munich", "Frankfurt Rhine-Main"]


async def test_plan_trip_without_an_official_route(monkeypatch) -> None:
    _install_trip_sources(monkeypatch)

    data = await _plan({"from_city": "Bucharest"})

    route = data["getting_there"]
    assert route["match"] == "none"
    assert route["page"] is None
    assert route["routes_index_url"] == "https://beach-please.ro/how-to-get-here"
    assert data["local_transport"] is not None


async def test_plan_trip_part_of_the_festival(monkeypatch) -> None:
    _install_trip_sources(monkeypatch)

    data = await _plan({"from_city": "Munich", "first_day": "2027-07-09", "last_day": "2027-07-20"})

    assert [d["date"] for d in data["trip"]["attending_days"]] == [
        "2027-07-09", "2027-07-10", "2027-07-11",
    ]
    assert data["trip"]["all_days"] is False


async def test_plan_trip_unreadable_dates_plan_all_days(monkeypatch) -> None:
    _install_trip_sources(monkeypatch)

    data = await _plan({"from_city": "Munich", "first_day": "next friday"})

    assert len(data["trip"]["attending_days"]) == 5
    assert data["notes"][0] == (
        "Couldn't read the fan's dates (expected YYYY-MM-DD); planned all days."
    )


async def test_plan_trip_survives_a_failing_source(monkeypatch) -> None:
    def broken(params: dict) -> dict:
        raise RuntimeError("weather service down")

    _install_trip_sources(monkeypatch, weather=broken)

    data = await _plan({"from_city": "Munich"})

    assert data["weather"] is None
    assert data["getting_there"]["match"] == "city"
    assert data["notes"] == [
        "Weather is unavailable right now (RuntimeError).",
        server.SCHEDULE_NOTE,
    ]


async def test_plan_trip_caches_pages(monkeypatch) -> None:
    fetches = _install_trip_sources(monkeypatch)

    await _plan({"from_city": "Munich"})
    first = list(fetches)
    await _plan({"from_city": "Munich"})

    assert fetches == first
    assert len(first) == len(set(first))


async def test_plan_trip_logs_anonymous_trip_context(monkeypatch, isolated_server) -> None:
    _install_trip_sources(monkeypatch)

    await _plan({"from_city": "Bucharest ", "fan_language": "RO", "stay": "hotel"})
    await _plan({"from_city": "munich", "first_day": "2027-07-10"})

    first, second = (json.loads(line) for line in isolated_server.read_text("utf-8").splitlines())
    assert first == {
        "tool": "plan_trip", "festival_id": FESTIVAL_ID, "fan_country": "RO",
        "fan_language": "ro", "client": "fastmcp", "from_city": "Bucharest",
        "route_match": "none", "stay": "hotel", "days": 5, "hour": first["hour"],
    }
    assert (second["from_city"], second["fan_country"], second["days"]) == ("Munich", "DE", 2)


async def test_plan_trip_unknown_festival(isolated_server) -> None:
    data = await _plan({"from_city": "Munich", "festival_id": "untold"})

    assert data["error"] == "Unknown festival 'untold'."
    assert not isolated_server.exists()


# ---------- plan_trip: places and directions ----------

async def test_plan_trip_understands_native_city_names(monkeypatch) -> None:
    _install_trip_sources(monkeypatch)

    data = await _plan({"from_city": "München", "fan_language": "de"})

    route = data["getting_there"]
    assert route["match"] == "city"
    assert route["city"] == "Munich"
    assert route["place"] == {"name": "Munich", "country_code": "DE", "address": "Munich, DE"}
    assert route["directions"] is None  # the official route page covers it
    assert _ROUTE_CALLS == []


async def test_plan_trip_uses_a_nearby_route_city(monkeypatch) -> None:
    _install_trip_sources(monkeypatch)

    data = await _plan({"from_city": "Nuremberg"})

    route = data["getting_there"]
    assert route["match"] == "nearby"
    assert route["city"] == "Munich"
    assert route["nearest_route_city"] == {"name": "Munich", "distance_km": 150}
    assert route["page"]["url"] == "https://beach-please.ro/how-to-get-here/germany/munich"
    assert route["directions"] is None


async def test_plan_trip_far_from_any_route_city_gets_directions(monkeypatch) -> None:
    _install_trip_sources(monkeypatch)

    data = await _plan({"from_city": "Leipzig"})

    route = data["getting_there"]
    assert route["match"] == "country"
    assert route["nearest_route_city"]["name"] == "Frankfurt Rhine-Main"
    assert route["nearest_route_city"]["distance_km"] > server.NEARBY_KM
    assert route["directions"]["driving"]["distance_km"] == 243


async def test_plan_trip_domestic_fan_gets_door_to_door_directions(monkeypatch) -> None:
    _install_trip_sources(monkeypatch)

    data = await _plan({"from_city": "București", "fan_language": "RO"})

    route = data["getting_there"]
    assert route["match"] == "none"
    assert route["country_iso"] == "RO"
    directions = route["directions"]
    assert directions["provider"] == "Google Maps"
    assert directions["driving"] == {
        "distance_km": 243,
        "duration": "2 hours 40 mins",
        "maps_url": (
            "https://www.google.com/maps/dir/?api=1&origin=Bucharest%2C+RO"
            "&destination=43.95%2C28.64&travelmode=driving"
        ),
    }
    transit = directions["public_transport"]
    tomorrow = date.today() + timedelta(days=1)
    assert transit["kind"].startswith("sample connection on the current timetable")
    assert transit["date"] == tomorrow.isoformat()
    assert transit["options"] == [{
        "duration": "3 hours 38 mins",
        "legs": [{
            "mode": "HEAVY_RAIL", "line": "IR", "operator": "CFR Calatori",
            "from": "București Nord", "to": "Constanța",
            "departs": "11:30", "arrives": "13:52", "stops": 4,
        }],
    }]
    transit_calls = [c for c in _ROUTE_CALLS if c["travelMode"] == "TRANSIT"]
    assert transit_calls[0]["transitPreferences"]["allowedTravelModes"] == ["TRAIN", "RAIL"]
    assert transit_calls[0]["departureTime"] == f"{tomorrow.isoformat()}T05:00:00Z"
    assert {c["languageCode"] for c in _ROUTE_CALLS} == {"ro"}


async def test_plan_trip_uses_the_real_timetable_close_to_the_festival(monkeypatch) -> None:
    class July2027(date):
        @classmethod
        def today(cls) -> date:
            return date(2027, 7, 1)

    monkeypatch.setattr(server, "date", July2027)
    _install_trip_sources(monkeypatch)

    data = await _plan({"from_city": "Bucharest", "first_day": "2027-07-09"})

    transit = data["getting_there"]["directions"]["public_transport"]
    assert transit["kind"] == "timetable for the travel day"
    assert transit["date"] == "2027-07-09"


async def test_plan_trip_falls_back_to_buses_without_a_rail_connection(monkeypatch) -> None:
    def routes(body: dict) -> dict:
        if body["travelMode"] == "DRIVE":
            return {"routes": []}
        if "transitPreferences" in body:
            return {"routes": []}
        return {"routes": [TRANSIT_ROUTE]}

    _install_trip_sources(monkeypatch, routes=routes)

    data = await _plan({"from_city": "Bucharest"})

    directions = data["getting_there"]["directions"]
    assert directions["driving"] is None
    assert len(directions["public_transport"]["options"]) == 1
    assert len([c for c in _ROUTE_CALLS if c["travelMode"] == "TRANSIT"]) == 2


async def test_plan_trip_without_google_uses_openstreetmap(monkeypatch) -> None:
    _install_trip_sources(monkeypatch, google=False)
    calls: list[str] = []

    def osm_get(url: str, params: dict) -> dict | list:
        calls.append(url)
        if url == server.NOMINATIM_URL:
            assert params["q"] == "Bucuresti"
            return [{"name": "Bucharest", "display_name": "Bucharest, Romania",
                     "lat": "44.43", "lon": "26.10",
                     "address": {"city": "Bucharest", "country_code": "ro"}}]
        assert url == f"{server.OSRM_URL}/26.1,44.43;28.64,43.95"
        return {"code": "Ok", "routes": [{"distance": 242545.0, "duration": 9600.0}]}

    monkeypatch.setattr(server, "_osm_get", osm_get)

    data = await _plan({"from_city": "Bucuresti"})

    route = data["getting_there"]
    assert route["place"]["name"] == "Bucharest"
    assert route["directions"]["provider"] == "OpenStreetMap"
    assert route["directions"]["driving"]["duration"] == "2 h 40 min"
    assert route["directions"]["public_transport"] is None
    assert _ROUTE_CALLS == []


async def test_plan_trip_map_lookup_failure_falls_back_to_names(monkeypatch) -> None:
    def denied(params: dict) -> dict:
        return {"status": "REQUEST_DENIED", "results": []}

    _install_trip_sources(monkeypatch, geocode=denied)

    data = await _plan({"from_city": "Munich"})

    assert data["getting_there"]["match"] == "city"
    assert data["getting_there"]["place"] is None
    assert data["notes"][0] == "Map lookup of the fan's city is unavailable (RuntimeError)."


async def test_plan_trip_directions_failure_keeps_the_rest(monkeypatch) -> None:
    def broken(body: dict) -> dict:
        raise RuntimeError("routes down")

    _install_trip_sources(monkeypatch, routes=broken)

    data = await _plan({"from_city": "Bucharest"})

    assert data["getting_there"]["match"] == "none"
    assert data["getting_there"]["directions"] is None
    assert data["local_transport"] is not None
    assert data["notes"][0] == "Directions are unavailable right now (RuntimeError)."


def test_main_loads_dotenv_from_the_repo(monkeypatch) -> None:
    loaded: list = []
    monkeypatch.setattr(server, "load_dotenv", loaded.append)
    monkeypatch.setattr(server.mcp, "run", lambda **kwargs: None)
    monkeypatch.setenv("MCP_TRANSPORT", "stdio")

    server.main()

    assert loaded == [server.REPO_ROOT / ".env"]


async def test_plan_trip_merges_alternatives_with_the_same_trains(monkeypatch) -> None:
    def with_local_leg(stop: str) -> dict:
        route = json.loads(json.dumps(TRANSIT_ROUTE))
        route["legs"][0]["steps"].insert(0, {"transitDetails": {
            "transitLine": {"vehicle": {"type": "TRAM"}, "nameShort": "8"},
            "stopDetails": {"departureStop": {"name": stop}, "arrivalStop": {"name": "Gară"}},
        }})
        return route

    later = json.loads(json.dumps(TRANSIT_ROUTE))
    later["legs"][0]["steps"][1]["transitDetails"]["localizedValues"]["departureTime"] = {
        "time": {"text": "14:25"}
    }

    def routes(body: dict) -> dict:
        if body["travelMode"] == "DRIVE":
            return {"routes": []}
        assert body["computeAlternativeRoutes"] is True
        return {"routes": [with_local_leg("A"), with_local_leg("B"), TRANSIT_ROUTE, later]}

    _install_trip_sources(monkeypatch, routes=routes)

    data = await _plan({"from_city": "Bucharest"})

    options = data["getting_there"]["directions"]["public_transport"]["options"]
    assert [[leg["departs"] for leg in o["legs"]] for o in options] == [
        [None, "11:30"],
        ["14:25"],
    ]


# ---------- get_lineup: requested artists (restored from c6cef8d, lost in merge 5e798ea) ----------

async def test_get_lineup_filters_requested_artists(monkeypatch) -> None:
    _install_sources(monkeypatch)

    async with Client(mcp) as client:
        result = await client.call_tool(
            "get_lineup", {"artists": ["asap rocky", "YEAT", "Yeat", "  "]}
        )

    data = result.data
    assert [a["name"] for a in data["artists"]] == ["A$AP Rocky", "Yeat"]
    assert data["not_announced"] == []
    assert "Artists in not_announced" not in " ".join(data["notes"])


async def test_get_lineup_reports_not_announced_with_suggestions(monkeypatch) -> None:
    _install_sources(monkeypatch)

    async with Client(mcp) as client:
        result = await client.call_tool("get_lineup", {"artists": ["Yaet", "Travis Scott"]})

    data = result.data
    assert data["artists"] == []
    assert data["not_announced"] == [
        {"requested": "Yaet", "did_you_mean": ["Yeat"]},
        {"requested": "Travis Scott", "did_you_mean": []},
    ]
    assert data["notes"][-1] == (
        "Artists in not_announced are not on the lineup yet; more may be announced."
    )


async def test_get_lineup_filter_does_not_change_cached_full_lineup(monkeypatch) -> None:
    _install_sources(monkeypatch)

    async with Client(mcp) as client:
        await client.call_tool("get_lineup", {"artists": ["Nobody"]})
        full = await client.call_tool("get_lineup", {})

    assert [a["name"] for a in full.data["artists"]] == ["Yeat", "A$AP Rocky", "Che"]
    assert "not_announced" not in full.data
    assert len(full.data["notes"]) == 3


async def test_get_lineup_logs_requested_artists(monkeypatch, isolated_server) -> None:
    _install_sources(monkeypatch)

    async with Client(mcp) as client:
        await client.call_tool(
            "get_lineup", {"artists": ["yeat", "Travis   Scott"], "fan_language": "pl"}
        )

    event = json.loads(isolated_server.read_text(encoding="utf-8").strip())
    assert event == {
        "tool": "get_lineup",
        "festival_id": FESTIVAL_ID,
        "fan_country": None,
        "fan_language": "pl",
        "client": "fastmcp",
        "artists_found": ["Yeat"],
        "artists_not_announced": ["Travis Scott"],
        "hour": event["hour"],
    }


async def test_get_lineup_resolves_unique_partial_names(monkeypatch) -> None:
    _install_sources(monkeypatch)

    async with Client(mcp) as client:
        result = await client.call_tool(
            "get_lineup", {"artists": ["Rocky", "A$AP Rocky", "Roc", "Ch"]}
        )

    data = result.data
    assert [a["name"] for a in data["artists"]] == ["A$AP Rocky"]
    assert data["not_announced"] == [
        {"requested": "Roc", "did_you_mean": ["A$AP Rocky"]},
        {"requested": "Ch", "did_you_mean": ["Che"]},
    ]


async def test_get_lineup_lists_announced_so_far_when_filtering(monkeypatch) -> None:
    _install_sources(monkeypatch)

    async with Client(mcp) as client:
        filtered = await client.call_tool("get_lineup", {"artists": ["Travis Scott"]})
        full = await client.call_tool("get_lineup", {})

    assert filtered.data["artists"] == []
    assert filtered.data["announced_so_far"] == ["Yeat", "A$AP Rocky", "Che"]
    assert "announced_so_far" not in full.data


async def test_get_lineup_accepts_artists_as_one_string(monkeypatch) -> None:
    _install_sources(monkeypatch)

    async with Client(mcp) as client:
        result = await client.call_tool("get_lineup", {"artists": "Yeat, Che;\nTravis Scott"})

    data = result.data
    assert [a["name"] for a in data["artists"]] == ["Yeat", "Che"]
    assert [m["requested"] for m in data["not_announced"]] == ["Travis Scott"]


# ---------- trip card (MCP Apps UI) ----------

async def test_plan_trip_shows_the_trip_card() -> None:
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}

    meta = tools["plan_trip"].meta
    assert meta["ui"] == {"resourceUri": server.TRIP_CARD_URI}
    assert meta["openai/outputTemplate"] == server.TRIP_CARD_URI
    assert "ui" not in (tools["get_lineup"].meta or {})


async def test_trip_card_is_a_self_contained_mcp_app() -> None:
    async with Client(mcp) as client:
        contents = await client.read_resource(server.TRIP_CARD_URI)

    card = contents[0]
    assert card.mime_type == "text/html;profile=mcp-app"
    html = card.text
    # Speaks the MCP Apps protocol and re-plans through the tool itself.
    for marker in ("ui/initialize", "ui/notifications/tool-result", '"tools/call"', '"plan_trip"',
                   "ui/message", "ui/open-link", "ui/notifications/size-changed"):
        assert marker in html, marker
    # No external scripts, styles or fonts (the host's CSP would block them).
    assert not re.search(r"<script[^>]+src=|<link[^>]+href=|@import|url\(https?:", html)
    # Fetched page text and names are rendered as text, never parsed as HTML.
    assert "innerHTML" not in html


async def test_plan_trip_result_has_structured_content_for_the_card(monkeypatch) -> None:
    _install_trip_sources(monkeypatch)

    async with Client(mcp) as client:
        result = await client.call_tool("plan_trip", {"from_city": "Munich"})

    assert result.structured_content["trip"]["from_city"] == "Munich"
    assert result.structured_content["getting_there"]["match"] == "city"


# ---------- convince_parents ----------

async def _convince(args: dict) -> dict:
    async with Client(mcp) as client:
        result = await client.call_tool("convince_parents", args)
    return result.structured_content


def test_parent_kit_is_complete_and_sourced() -> None:
    kit = server._parent_kit(FESTIVAL_ID)
    sources = kit["sources"]
    langs = kit["languages"]
    for fact in kit["facts"]:
        assert fact["source"] in sources, fact["id"]
        assert set(fact["topics"]) <= set(server.WORRIES), fact["id"]
        for lang in langs:
            assert fact[lang]["title"] and fact[lang]["line"], (fact["id"], lang)
    for item in kit["honest_talk"]:
        assert item["source"] in sources
        assert all(item[lang]["risk"] and item[lang]["plan"] for lang in langs)
    for item in kit["promises"] + kit["location_sharing"] + [
        kit["age_rules"][k] for k in ("under_14", "14", "15_17", "adult")
    ]:
        assert all(item[lang] for lang in langs)
    assert all(s in sources for s in kit["drug_stats"]["sources"] + kit["age_rules"]["sources"])
    assert all(s["url"].startswith("https://") for s in sources.values())


async def test_convince_parents_age_rules() -> None:
    cases = {13: ("not_allowed", None), 14: ("with_parent", None),
             16: ("consent_form", "https://beach-please.ro/parental-consent.pdf"), 19: ("adult", None)}
    for age, (status, form) in cases.items():
        data = await _convince({"fan_age": age})
        assert data["age_rules"]["status"] == status, age
        assert data["age_rules"]["consent_form_url"] == form, age

    unknown = await _convince({})
    assert unknown["age_rules"]["status"] == "unknown"
    assert set(unknown["age_rules"]["rules"]) == {"under_14", "14", "15_17", "adult"}


async def test_convince_parents_puts_the_parents_worries_first() -> None:
    data = await _convince({"fan_age": 16, "worries": ["money"]})

    assert data["facts"][0]["id"] == "cashless"
    assert [f["id"] for f in data["facts"] if f["suggested"]] == ["cashless"]
    # Without worries, the first few facts are suggested.
    plain = await _convince({"fan_age": 16})
    assert sum(f["suggested"] for f in plain["facts"]) == server.MAX_SUGGESTED_FACTS


async def test_convince_parents_drug_stats_have_sources_and_caveat() -> None:
    stats = (await _convince({}))["drug_stats"]

    assert stats["festival"]["2025"] == 36 and stats["festival"]["2026"] == 10
    assert stats["caveat"]
    assert stats["sources"][0]["url"].startswith("https://spotmedia.ro/")


async def test_convince_parents_languages() -> None:
    ro = await _convince({"fan_language": "ro", "parent_language": "ro", "fan_age": 16})
    assert ro["facts_language"] == "ro" and not ro["letter_translation_needed"]
    assert "Declarația" in ro["age_rules"]["rule"]

    # A parent language without curated text gets English facts and a translation flag.
    de = await _convince({"fan_language": "en", "parent_language": "DE"})
    assert de["letter_language"] == "de"
    assert de["facts_language"] == "en" and de["letter_translation_needed"]


async def test_convince_parents_logs_an_age_band_not_the_age(isolated_server) -> None:
    await _convince({"fan_age": 16, "worries": ["drugs", "made-up"], "fan_language": "ro"})

    event = json.loads(isolated_server.read_text(encoding="utf-8").splitlines()[-1])
    assert event == {
        "tool": "convince_parents", "festival_id": FESTIVAL_ID, "fan_language": "ro",
        "parent_language": "ro", "client": "fastmcp", "age_group": "15_17",
        "worries": ["drugs"], "hour": event["hour"],
    }


async def test_convince_parents_unknown_festival() -> None:
    data = await _convince({"festival_id": "nope"})
    assert "error" in data and FESTIVAL_ID in data["available_festivals"]


async def test_convince_parents_shows_the_parent_card() -> None:
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        contents = await client.read_resource(server.PARENT_CARD_URI)

    meta = tools["convince_parents"].meta
    assert meta["ui"] == {"resourceUri": server.PARENT_CARD_URI}
    assert meta["openai/outputTemplate"] == server.PARENT_CARD_URI
    card = contents[0]
    assert card.mime_type == "text/html;profile=mcp-app"
    html = card.text
    for marker in ("ui/initialize", "ui/notifications/tool-result", '"tools/call"',
                   '"convince_parents"', "ui/message", "ui/open-link"):
        assert marker in html, marker
    assert not re.search(r"<script[^>]+src=|<link[^>]+href=|@import|url\(https?:", html)
    assert "innerHTML" not in html

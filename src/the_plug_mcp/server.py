"""The Plug: festival tools for fans, served over MCP (demo version).

Tools:
- get_lineup: official lineup, each artist's history at the festival, and short
  video moments from the festival's YouTube channel.
- plan_trip: the facts a fan needs to plan the trip (official route from their city,
  festival buses, where to stay, typical weather, lineup picks); the AI writes the plan.
  In ChatGPT and Claude it also shows an interactive trip card (MCP Apps, ui/trip_card.html).
- convince_parents: sourced safety facts, age rules, honest risks and promise ideas that
  help a teenager ask their parents to go; with an interactive message builder
  (ui/parent_card.html).

Everything happens at call time and is cached in memory (pages for an hour, weather
for a day), so only the first call is slow. Make one warm-up call before the demo.
"""
import difflib
import json
import math
import os
import re
import threading
import time
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from statistics import mean
from typing import Any, Literal
from urllib.parse import quote_plus, unquote, urlencode, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup, NavigableString
from dotenv import load_dotenv
from fastmcp import Context, FastMCP
from fastmcp.apps.config import AppConfig
from yt_dlp import YoutubeDL

mcp = FastMCP("The Plug")

FESTIVALS = {
    "beach-please-2027": {
        "name": "Beach, Please! 2027",
        "dates": ["2027-07-07", "2027-07-11"],
        "venue": "Nibiru, Costinești, Romania",
        "year": 2027,
        "lineup_url": "https://beach-please.ro/line-up",
        "history_url": "https://beach-please.ro/previous-editions",
        "past_years": [2022, 2023, 2024, 2025, 2026],
        "youtube_channel": "https://www.youtube.com/@BEACHPLEASEfestival",
        # Trip planning
        "latitude": 43.95,
        "longitude": 28.64,
        "timezone": "Europe/Bucharest",
        "country_code": "RO",  # fans from here get door-to-door directions
        # Index of official routes: /how-to-get-here/<country>[/<city>]
        "routes_url": "https://beach-please.ro/how-to-get-here",
        "local_transport_url": "https://beach-please.ro/buses",
        "hotels_url": "https://beach-please.ro/where-to-stay",
        "camping_url": "https://beach-please.ro/camping",
        # Parent kit: curated, sourced safety facts in data/<file> (see convince_parents)
        "parent_kit": "beach-please-2027.parents.json",
        "rules_url": "https://beach-please.ro/rules",
        "app_url": "https://beach-please.ro/get-the-app",
    }
}

CACHE_TTL_SECONDS = 3600
WEATHER_TTL_SECONDS = 24 * 3600  # past weather doesn't change
WEATHER_URL = "https://archive-api.open-meteo.com/v1/archive"
WEATHER_YEARS = 5
PAGE_TEXT_LIMIT = 3000  # characters per page sent to the AI, to keep answers small
SCHEDULE_NOTE = "Days, stages and set times are not announced yet."

# Places and directions. Google Maps when GOOGLE_MAPS_API_KEY is set (any language,
# trains and buses); otherwise OpenStreetMap (Nominatim + OSRM: places and driving only).
GOOGLE_GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
GOOGLE_ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OSRM_URL = "https://router.project-osrm.org/route/v1/driving"
OSM_HEADERS = {"User-Agent": "the-plug-mcp/0.1 (festival trip planner demo)"}
GEO_TTL_SECONDS = 30 * 24 * 3600  # where a city is doesn't change
NEARBY_KM = 200  # a route page this close to the fan's city is "their" route
TIMETABLE_HORIZON_DAYS = 60  # transit timetables further ahead are rarely published
MAX_TRANSIT_OPTIONS = 3
MOMENTS_PER_ARTIST = 3
MAX_REQUESTED_ARTISTS = 20
MAX_ARTIST_QUERY_LEN = 60
MIN_PARTIAL_MATCH_LEN = 4  # "Lil" or "Ken" alone are too ambiguous to auto-match

# Interactive trip card (MCP Apps). Bump the version in the URI when the HTML changes:
# hosts cache UI resources by URI.
TRIP_CARD_URI = "ui://the-plug/trip-card-v1.html"
TRIP_CARD_FILE = Path(__file__).parent / "ui" / "trip_card.html"
PARENT_CARD_URI = "ui://the-plug/parent-card-v1.html"
PARENT_CARD_FILE = Path(__file__).parent / "ui" / "parent_card.html"
DATA_DIR = Path(__file__).parent / "data"  # curated festival content shipped with the code
WORRIES = ("drugs", "safety", "alcohol", "health", "money", "contact", "age")
MAX_SUGGESTED_FACTS = 5
# Repo root (src/the_plug_mcp/server.py -> parents[2]), so the log lands in the same
# place whatever directory the server is started from. Override with THE_PLUG_LOG_FILE.
REPO_ROOT = Path(__file__).resolve().parents[2]
LOG_FILE = Path(os.getenv("THE_PLUG_LOG_FILE") or REPO_ROOT / "data" / "events.jsonl")
HEADERS = {"User-Agent": "Mozilla/5.0 (ThePlug hackathon demo)"}

_cache: dict[str, tuple[float, Any]] = {}


# ---------- helpers ----------

def _norm(text: str) -> str:
    """Lowercase and treat '$' as 's' so A$AP Rocky == ASAP Rocky."""
    return text.lower().replace("$", "s")


def _mentions(text: str, name: str) -> bool:
    """Whole-word match, so 'Future' doesn't match 'futures' or 'Che' 'check'."""
    return re.search(rf"(?<!\w){re.escape(_norm(name))}(?!\w)", _norm(text)) is not None


def _plain(text: str) -> str:
    """Accent-free, lowercase words for loose name matching: 'Düsseldorf' -> 'dusseldorf',
    'Cologne – Bonn' -> 'cologne bonn'."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


def _key(name: str) -> str:
    """Comparison key for artist names: case, accents, punctuation and spacing ignored,
    '$' read as 's'. So "asap rocky", "A$AP Rocky" and "A$AP  ROCKY!" are the same."""
    text = unicodedata.normalize("NFKD", _norm(name))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "", text)


def _clean_query(name: str) -> str:
    """Trim a requested artist name to a short single line before matching or logging."""
    return " ".join(str(name).split())[:MAX_ARTIST_QUERY_LEN]


def _split_requested(artists: list[str] | str) -> list[str]:
    """Accept a list or a single string; split strings on commas, semicolons and new lines,
    since some clients send "Yeat, Ken Carson" instead of a list."""
    items = [artists] if isinstance(artists, str) else artists
    return [part for item in items for part in re.split(r"[,;\n]", str(item))]


def _resolve(query: str, key: str, lineup: list[dict], by_key: dict[str, dict]) -> dict | None:
    """Exact match on the normalized key, else a partial name ("Lil Uzi" -> "Lil Uzi Vert")
    when it is whole words inside exactly one lineup name and long enough to be specific."""
    if key in by_key:
        return by_key[key]
    if len(key) < MIN_PARTIAL_MATCH_LEN:
        return None
    partial = [a for a in lineup if _mentions(a["name"], query)]
    return partial[0] if len(partial) == 1 else None


def _select_artists(lineup: list[dict], requested: list[str]) -> tuple[list[dict], list[dict]]:
    """Split requested names into lineup entries found and names not announced,
    with close-match suggestions for the latter (typos, ambiguous partial names)."""
    by_key = {_key(a["name"]): a for a in lineup}
    found: list[dict] = []
    missing: list[dict] = []
    seen: set[str] = set()
    for raw in requested[:MAX_REQUESTED_ARTISTS]:
        query = _clean_query(raw)
        key = _key(query)
        if not key or key in seen:
            continue
        seen.add(key)
        match = _resolve(query, key, lineup, by_key)
        if match is not None:
            if all(match is not f for f in found):
                found.append(match)
            continue
        close = difflib.get_close_matches(key, list(by_key), n=3, cutoff=0.6)
        partial = [k for k in by_key if len(key) >= 3 and (key in k or k in key)]
        suggestions = list(dict.fromkeys(close + partial))[:3]
        missing.append(
            {"requested": query, "did_you_mean": [by_key[k]["name"] for k in suggestions]}
        )
    return found, missing


def _fetch(url: str) -> BeautifulSoup:
    resp = httpx.get(url, headers=HEADERS, timeout=15, follow_redirects=True)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def _fetch_json(url: str, params: dict, headers: dict | None = None) -> dict:
    resp = httpx.get(url, params=params, headers=headers or HEADERS, timeout=15)
    resp.raise_for_status()
    return resp.json()


def _post_json(url: str, body: dict, headers: dict) -> dict:
    resp = httpx.post(url, json=body, headers=headers, timeout=20)
    resp.raise_for_status()
    return resp.json()


def _cached(key: str, build: Callable[[], Any], ttl: int = CACHE_TTL_SECONDS) -> Any:
    """Return a cached value younger than ttl, else rebuild it. If the rebuild fails,
    serve the old value when there is one."""
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        value = build()
    except Exception:
        if hit:
            return hit[1]
        raise
    _cache[key] = (time.time(), value)
    return value


_SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "nav", "header", "footer"}


def _page_text(soup: BeautifulSoup, limit: int = PAGE_TEXT_LIMIT) -> str:
    """Readable text of a page's main content, without menus, footer or scripts.
    Doesn't modify the soup."""
    root = soup.find("main") or soup.body or soup
    parts = [
        s.strip()
        for s in root.find_all(string=True)
        if type(s) is NavigableString  # skips comments, doctype, CDATA
        and s.strip()
        and not any(p.name in _SKIP_TAGS for p in s.parents)
    ]
    text = " ".join(" ".join(parts).split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + " …"


def _page(url: str) -> dict:
    """Title and main text of an official page, cached."""

    def build() -> dict:
        soup = _fetch(url)
        h1 = soup.find("h1")
        return {
            "url": url,
            "title": h1.get_text(" ", strip=True) if h1 else None,
            "text": _page_text(soup),
        }

    return _cached(f"page:{url}", build)


# ---------- sources ----------

def _announced_artists(soup: BeautifulSoup, year: int) -> list[str]:
    """Artist images are named like /images/lineup/yeat-2027.webp (often
    URL-encoded inside Next.js /_next/image?url=...). Use alt text as the name,
    falling back to the filename slug."""
    pattern = re.compile(rf"/images/lineup/([a-z0-9-]+)-{year}\.\w+")
    found: dict[str, str] = {}
    for img in soup.find_all("img"):
        src = unquote(" ".join(filter(None, [img.get("src"), img.get("srcset")])))
        m = pattern.search(src)
        if not m:
            continue
        slug = m.group(1)
        name = (img.get("alt") or "").strip() or slug.replace("-", " ").title()
        found.setdefault(slug, name)
    return list(found.values())


def _past_edition_texts(soup: BeautifulSoup, years: list[int]) -> dict[int, str]:
    """Each past edition has its own section anchored by year (#2026 ... #2022)."""
    texts = {}
    for year in years:
        el = soup.find(id=str(year))
        if el is None:
            continue
        text = el.get_text(" ", strip=True)
        if len(text) < 50:  # id sits on a small anchor; use the enclosing section
            parent = el.find_parent("section")
            if parent is not None:
                text = parent.get_text(" ", strip=True)
        texts[year] = text
    return texts


def _youtube_moments(channel_url: str, artist: str) -> list[dict]:
    """Search the official channel for the artist; keep titles that name them.
    Shorts first, then by views."""
    url = f"{channel_url}/search?query={quote_plus(artist)}"
    opts = {"extract_flat": True, "quiet": True, "skip_download": True, "playlistend": 20}
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception:  # noqa: BLE001 - yt-dlp raises many types; a missing video list is fine
        return []

    hits = []
    for e in info.get("entries") or []:
        title = e.get("title") or ""
        if not _mentions(title, artist):
            continue
        vid = e.get("id")
        is_short = "/shorts/" in (e.get("url") or "") or (e.get("duration") or 999) <= 180
        hits.append({
            "title": title,
            "url": f"https://www.youtube.com/shorts/{vid}" if is_short
                   else f"https://www.youtube.com/watch?v={vid}",
            "is_short": is_short,
            "views": e.get("view_count"),
        })
    hits.sort(key=lambda h: (not h["is_short"], -(h["views"] or 0)))
    return hits[:MOMENTS_PER_ARTIST]


# ---------- build + cache ----------

def _build_artists(festival_id: str) -> list[dict]:
    """Announced artists with their history at the festival (no videos)."""
    f = FESTIVALS[festival_id]
    artists = _announced_artists(_fetch(f["lineup_url"]), f["year"])
    past = _past_edition_texts(_fetch(f["history_url"]), f["past_years"])
    result = []
    for name in artists:
        editions = sorted(y for y, text in past.items() if _mentions(text, name))
        result.append({
            "name": name,
            "history": {
                "previous_editions": editions,
                "debut": not editions,
                "appearance_number": len(editions) + 1,
            },
        })
    return result


def _artists(festival_id: str) -> list[dict]:
    return _cached(f"artists:{festival_id}", lambda: _build_artists(festival_id))


def _build(festival_id: str) -> dict:
    f = FESTIVALS[festival_id]
    artists = _artists(festival_id)

    with ThreadPoolExecutor(max_workers=5) as pool:
        moments = list(
            pool.map(lambda a: _youtube_moments(f["youtube_channel"], a["name"]), artists)
        )

    lineup = [{**artist, "moments": m} for artist, m in zip(artists, moments, strict=True)]

    return {
        "festival": _festival_summary(festival_id),
        "as_of": datetime.now(UTC).isoformat(timespec="minutes"),
        "source_urls": [f["lineup_url"], f["history_url"], f["youtube_channel"]],
        "artists": lineup,
        "notes": [
            "More artists still to be announced.",
            SCHEDULE_NOTE,
            (
                "History is based on artists shown on the official previous-editions page"
                " and may be incomplete."
            ),
        ],
    }


def _festival_summary(festival_id: str) -> dict:
    f = FESTIVALS[festival_id]
    return {"id": festival_id, "name": f["name"], "dates": f["dates"], "venue": f["venue"]}


def _get(festival_id: str) -> dict:
    cached = _cache.get(festival_id)
    if cached and time.time() - cached[0] < CACHE_TTL_SECONDS:
        return cached[1]
    try:
        data = _build(festival_id)
    except Exception as exc:
        if cached:  # serve stale data rather than nothing
            stale = dict(cached[1])
            stale["notes"] = stale["notes"] + [
                f"Showing cached data; refresh failed ({type(exc).__name__})."
            ]
            return stale
        raise
    _cache[festival_id] = (time.time(), data)
    return data


def _log(event: dict) -> None:
    """Anonymous analytics: no user IDs, no IPs, timestamp rounded to the hour."""
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    event["hour"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:00Z")
    with LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")


def _client_name(ctx: Context | None) -> str | None:
    """Name of the AI app making the call (e.g. "claude-ai", "openai-mcp"), as sent by
    the MCP client during initialization. Identifies the app, not the fan."""
    try:
        params = ctx.session.client_params if ctx else None
    except RuntimeError:  # no active session, e.g. called outside a request
        return None
    info = getattr(params, "client_info", None)  # `clientInfo` in MCP SDK v1
    name = getattr(info, "name", None)
    return name[:64] if isinstance(name, str) and name else None


# ---------- places and directions ----------

def _google_key() -> str | None:
    return os.getenv("GOOGLE_MAPS_API_KEY") or None


_osm_lock = threading.Lock()
_osm_last_call = 0.0


def _osm_get(url: str, params: dict) -> dict:
    """OpenStreetMap's free services allow about one request per second."""
    global _osm_last_call
    with _osm_lock:
        wait = 1.0 - (time.time() - _osm_last_call)
        if wait > 0:
            time.sleep(wait)
        try:
            return _fetch_json(url, params, OSM_HEADERS)
        finally:
            _osm_last_call = time.time()


def _geocode(query: str, country_hint: str | None = None) -> dict | None:
    """Where a place is, from its name in any language or script ("München", "Москва",
    "Londres"). Returns its English name, ISO country code and coordinates."""
    hint = country_hint.lower() if country_hint and len(country_hint) == 2 else None
    key = _google_key()

    def google() -> dict | None:
        params = {"address": query, "language": "en", "key": key}
        if hint:
            params["region"] = hint
        data = _fetch_json(GOOGLE_GEOCODE_URL, params)
        if data.get("status") == "ZERO_RESULTS":
            return None
        if data.get("status") != "OK":
            raise RuntimeError(f"Google geocoding: {data.get('status')}")
        top = data["results"][0]
        parts = top.get("address_components", [])

        def part(*types: str) -> str | None:
            for t in types:
                for p in parts:
                    if t in p["types"]:
                        return p["long_name"] if t != "country" else p["short_name"]
            return None

        loc = top["geometry"]["location"]
        return {
            "name": part("locality", "postal_town", "administrative_area_level_3",
                         "administrative_area_level_2", "administrative_area_level_1")
            or top.get("formatted_address", query).split(",")[0],
            "country_code": part("country"),
            "address": top.get("formatted_address"),
            "lat": loc["lat"],
            "lon": loc["lng"],
        }

    def osm() -> dict | None:
        params = {"q": query, "format": "jsonv2", "limit": 1, "addressdetails": 1,
                  "accept-language": "en"}
        if hint:
            params["countrycodes"] = hint
        results = _osm_get(NOMINATIM_URL, params)
        if not results:
            return None
        top = results[0]
        addr = top.get("address", {})
        return {
            "name": addr.get("city") or addr.get("town") or addr.get("village")
            or top.get("name") or query,
            "country_code": (addr.get("country_code") or "").upper() or None,
            "address": top.get("display_name"),
            "lat": float(top["lat"]),
            "lon": float(top["lon"]),
        }

    provider = google if key else osm
    return _cached(f"geo:{'g' if key else 'o'}:{_plain(query)}:{hint}", provider, GEO_TTL_SECONDS)


def _km(a: dict, b: dict) -> float:
    """Great-circle distance between two {lat, lon} points."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(h))


def _duration_text(seconds: float) -> str:
    minutes = round(seconds / 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def _maps_link(origin: dict, festival: dict, mode: str) -> str:
    query = urlencode({
        "api": 1,
        "origin": origin.get("address") or f"{origin['lat']},{origin['lon']}",
        "destination": f"{festival['latitude']},{festival['longitude']}",
        "travelmode": mode,
    })
    return f"https://www.google.com/maps/dir/?{query}"


def _google_route(origin: dict, festival: dict, mode: str, language: str | None,
                  extra: dict | None = None) -> list[dict]:
    body = {
        "origin": {"location": {"latLng": {"latitude": origin["lat"],
                                           "longitude": origin["lon"]}}},
        "destination": {"location": {"latLng": {"latitude": festival["latitude"],
                                                "longitude": festival["longitude"]}}},
        "travelMode": mode,
        "languageCode": language or "en",
        **(extra or {}),
    }
    fields = "routes.distanceMeters,routes.duration,routes.localizedValues"
    if mode == "TRANSIT":
        fields += ",routes.legs.steps.transitDetails"
    headers = {"X-Goog-Api-Key": _google_key() or "", "X-Goog-FieldMask": fields}
    return _post_json(GOOGLE_ROUTES_URL, body, headers).get("routes", [])


def _driving(origin: dict, festival: dict, language: str | None) -> dict | None:
    if _google_key():
        routes = _google_route(origin, festival, "DRIVE", language)
        if not routes:
            return None
        r = routes[0]
        seconds = float(r["duration"].rstrip("s"))
        text = r.get("localizedValues", {}).get("duration", {}).get("text")
    else:
        coords = f"{origin['lon']},{origin['lat']};{festival['longitude']},{festival['latitude']}"
        data = _osm_get(f"{OSRM_URL}/{coords}", {"overview": "false"})
        if data.get("code") != "Ok" or not data.get("routes"):
            return None
        r = data["routes"][0]
        r["distanceMeters"] = r["distance"]
        seconds = r["duration"]
        text = None
    return {
        "distance_km": round(r["distanceMeters"] / 1000),
        "duration": text or _duration_text(seconds),
        "maps_url": _maps_link(origin, festival, "driving"),
    }


def _transit_options(routes: list[dict]) -> list[dict]:
    """Up to MAX_TRANSIT_OPTIONS distinct connections. Alternatives that only differ in
    how you reach the first station (a city bus, metro or short train from another
    stop) count as the same connection."""
    options, seen = [], set()
    for r in routes:
        legs = []
        for leg in r.get("legs", []):
            for step in leg.get("steps", []):
                td = step.get("transitDetails")
                if not td:
                    continue  # walking between stops
                line = td.get("transitLine", {})
                stops = td.get("stopDetails", {})
                times = td.get("localizedValues", {})
                legs.append({
                    "mode": line.get("vehicle", {}).get("type"),
                    "line": line.get("nameShort") or line.get("name"),
                    "operator": (line.get("agencies") or [{}])[0].get("name"),
                    "from": stops.get("departureStop", {}).get("name"),
                    "to": stops.get("arrivalStop", {}).get("name"),
                    "departs": times.get("departureTime", {}).get("time", {}).get("text"),
                    "arrives": times.get("arrivalTime", {}).get("time", {}).get("text"),
                    "stops": td.get("stopCount"),
                })
        main = legs[1:] if len(legs) > 1 else legs
        signature = tuple((leg["line"], leg["from"], leg["to"], leg["departs"]) for leg in main)
        if legs and signature not in seen and len(options) < MAX_TRANSIT_OPTIONS:
            seen.add(signature)
            options.append({
                "duration": r.get("localizedValues", {}).get("duration", {}).get("text")
                or _duration_text(float(r["duration"].rstrip("s"))),
                "legs": legs,
            })
    return options


def _transit(origin: dict, festival: dict, travel_day: date, language: str | None) -> dict | None:
    """Trains and buses (Google only). Uses the fan's travel day when its timetable is
    published; otherwise a sample connection on tomorrow's timetable."""
    if not _google_key():
        return None

    def search(day: date) -> list[dict]:
        # ~07:00-08:00 in Europe; good enough to get a morning departure.
        when = {"departureTime": f"{day.isoformat()}T05:00:00Z", "computeAlternativeRoutes": True}
        rail = {"transitPreferences": {"allowedTravelModes": ["TRAIN", "RAIL"],
                                       "routingPreference": "FEWER_TRANSFERS"}}
        options = _transit_options(
            _google_route(origin, festival, "TRANSIT", language, {**when, **rail})
        )
        if not options:  # no rail connection: allow buses too
            options = _transit_options(_google_route(origin, festival, "TRANSIT", language, when))
        return options

    today = date.today()
    if 0 < (travel_day - today).days <= TIMETABLE_HORIZON_DAYS:
        options = search(travel_day)
        if options:
            return {"kind": "timetable for the travel day", "date": travel_day.isoformat(),
                    "options": options, "maps_url": _maps_link(origin, festival, "transit")}
    sample_day = today + timedelta(days=1)
    options = search(sample_day)
    if not options:
        return None
    return {
        "kind": "sample connection on the current timetable; the festival-day timetable is"
                " not published yet, so times will change",
        "date": sample_day.isoformat(),
        "options": options,
        "maps_url": _maps_link(origin, festival, "transit"),
    }


def _directions(festival_id: str, origin: dict, travel_day: date, language: str | None) -> dict:
    f = FESTIVALS[festival_id]
    key = (f"dir:{festival_id}:{origin['lat']:.3f},{origin['lon']:.3f}:"
           f"{travel_day}:{date.today()}:{language}")

    def build() -> dict:
        with ThreadPoolExecutor(max_workers=2) as pool:
            drive = pool.submit(_driving, origin, f, language)
            transit = pool.submit(_transit, origin, f, travel_day, language)
            return {
                "provider": "Google Maps" if _google_key() else "OpenStreetMap",
                "driving": drive.result(),
                "public_transport": transit.result(),
            }

    return _cached(key, build)


# ---------- trip planning ----------

def _flag_to_iso(text: str) -> str | None:
    """'🇩🇪 Germany' -> 'DE' (a flag emoji is two regional-indicator letters)."""
    letters = [chr(ord(c) - 0x1F1E6 + ord("A")) for c in text if 0x1F1E6 <= ord(c) <= 0x1F1FF]
    return "".join(letters[:2]) if len(letters) >= 2 else None


def _build_routes(festival_id: str) -> dict:
    """Countries and cities that have an official route page, read from the links on
    the routes index: <routes_url>/<country> and <routes_url>/<country>/<city>."""
    base = FESTIVALS[festival_id]["routes_url"]
    base_path = urlparse(base).path.rstrip("/")
    pattern = re.compile(rf"{re.escape(base_path)}/([a-z0-9-]+)(?:/([a-z0-9-]+))?/?")
    countries: dict[str, dict] = {}
    cities: dict[str, dict] = {}
    for a in _fetch(base).find_all("a", href=True):
        url = urljoin(base, a["href"])
        m = pattern.fullmatch(urlparse(url).path)
        if not m:
            continue
        label = a.get_text(" ", strip=True)
        country_slug, city_slug = m.groups()
        if city_slug:
            cities.setdefault(url, {"name": label, "slug": city_slug,
                                    "country": country_slug, "url": url})
        else:
            name = "".join(c for c in label if not 0x1F1E6 <= ord(c) <= 0x1F1FF).strip()
            countries.setdefault(country_slug, {"name": name or country_slug,
                                                "iso": _flag_to_iso(label), "url": url})
    return {"countries": countries, "cities": list(cities.values())}


def _find_country(routes: dict, country: str | None) -> str | None:
    """Country slug for an ISO 3166 code or an English country name."""
    if not country:
        return None
    wanted = _plain(country)
    for slug, c in routes["countries"].items():
        if (c["iso"] or "").lower() == wanted or wanted in (_plain(c["name"]), _plain(slug)):
            return slug
    return None


def _find_city(routes: dict, city: str, country_slug: str | None) -> dict | None:
    """Best official route page for the fan's city: exact name first, then a whole-word
    match either way ('Frankfurt' -> 'Frankfurt Rhine-Main')."""
    wanted = _plain(city)
    if not wanted:
        return None
    best, best_score = None, 0
    for c in routes["cities"]:
        if country_slug and c["country"] != country_slug:
            continue
        name, slug = _plain(c["name"]), _plain(c["slug"])
        if wanted in (name, slug):
            score = 2
        elif re.search(rf"\b{re.escape(wanted)}\b", name) or re.search(rf"\b{re.escape(name)}\b", wanted):
            score = 1
        else:
            continue
        if score > best_score:
            best, best_score = c, score
    return best


def _nearest_route_city(routes: dict, country_slug: str, place: dict) -> tuple[dict, int] | None:
    """The official route city closest to the fan's city, in the same country."""
    country = routes["countries"][country_slug]
    candidates = [c for c in routes["cities"] if c["country"] == country_slug]

    def locate(c: dict) -> dict | None:
        try:
            return _geocode(f"{c['name']}, {country['name']}", country["iso"])
        except Exception:  # noqa: BLE001 - a city we can't place is just skipped
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        places = list(pool.map(locate, candidates))
    distances = [(c, round(_km(place, p))) for c, p in zip(candidates, places, strict=True) if p]
    return min(distances, key=lambda cd: cd[1]) if distances else None


def _getting_there(
    festival_id: str,
    from_city: str,
    fan_country: str | None,
    travel_day: date,
    language: str | None,
    notes: list[str],
) -> dict:
    f = FESTIVALS[festival_id]
    routes = _cached(f"routes:{festival_id}", lambda: _build_routes(festival_id))

    # Where the fan is, from their city as they wrote it ("München" -> Munich, DE).
    try:
        place = _geocode(from_city, fan_country)
    except Exception as exc:  # noqa: BLE001 - fall back to matching the raw name
        place = None
        notes.append(f"Map lookup of the fan's city is unavailable ({type(exc).__name__}).")

    country_slug = _find_country(routes, place["country_code"] if place else fan_country)
    city = None
    for name in [from_city] + ([place["name"]] if place else []):
        city = _find_city(routes, name, country_slug)
        if city:
            break
    if city is None and place is None and country_slug:
        # No map lookup and the stated country may be wrong: try every country.
        city = _find_city(routes, from_city, None)
    match = "city" if city else None

    nearest = None
    if city is None and place and country_slug:
        nearest = _nearest_route_city(routes, country_slug, place)
        if nearest and nearest[1] <= NEARBY_KM:
            city, match = nearest[0], "nearby"

    if city:
        country_slug = city["country"]
    country = routes["countries"].get(country_slug) if country_slug else None
    match = match or ("country" if country else "none")
    result = {
        "match": match,
        "place": {k: place[k] for k in ("name", "country_code", "address")} if place else None,
        "country": country["name"] if country else None,
        "country_iso": country["iso"] if country else (place or {}).get("country_code"),
        "city": city["name"] if city else None,
        "nearest_route_city": (
            {"name": nearest[0]["name"], "distance_km": nearest[1]} if nearest else None
        ),
        "routes_index_url": f["routes_url"],
        "page": None,
        "directions": None,
    }
    if city:
        result["page"] = _page(city["url"])
    elif country:
        result["page"] = _page(country["url"])
        result["cities_with_routes"] = [
            c["name"] for c in routes["cities"] if c["country"] == country_slug
        ]

    # Door-to-door directions when there's no official route for their city, and
    # always for fans from the festival's own country.
    domestic = bool(place) and place["country_code"] == f["country_code"]
    if place and (domestic or match in ("country", "none")):
        try:
            result["directions"] = _directions(festival_id, place, travel_day, language)
        except Exception as exc:  # noqa: BLE001 - the rest of the route info still helps
            notes.append(f"Directions are unavailable right now ({type(exc).__name__}).")
    return result


def _build_weather(festival_id: str) -> dict | None:
    """Typical weather on the festival dates, from the same dates in recent years."""
    f = FESTIVALS[festival_id]
    start, end = (date.fromisoformat(d) for d in f["dates"])
    last_complete = date.today() - timedelta(days=7)  # the archive lags a few days
    years = [
        y for y in range(start.year - WEATHER_YEARS, start.year + 1)
        if end.replace(year=y) <= last_complete
    ][-WEATHER_YEARS:]
    if not years:
        return None
    data = _fetch_json(WEATHER_URL, {
        "latitude": f["latitude"],
        "longitude": f["longitude"],
        "start_date": start.replace(year=years[0]).isoformat(),
        "end_date": end.replace(year=years[-1]).isoformat(),
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum",
        "timezone": f["timezone"],
    })
    daily = data["daily"]
    window = (start.month, start.day), (end.month, end.day)
    highs, lows, rain = [], [], []
    for day, hi, lo, mm in zip(
        daily["time"], daily["temperature_2m_max"], daily["temperature_2m_min"],
        daily["precipitation_sum"], strict=True,
    ):
        d = date.fromisoformat(day)
        if window[0] <= (d.month, d.day) <= window[1] and None not in (hi, lo, mm):
            highs.append(hi)
            lows.append(lo)
            rain.append(mm)
    if not highs:
        return None
    return {
        "kind": "typical weather for these dates, not a forecast",
        "based_on_years": years,
        "avg_high_c": round(mean(highs), 1),
        "avg_low_c": round(mean(lows), 1),
        "hottest_day_c": max(highs),
        "coolest_night_c": min(lows),
        "rainy_days_percent": round(100 * sum(mm >= 1 for mm in rain) / len(rain)),
        "source": "Open-Meteo historical weather",
    }


def _attending_days(
    festival_id: str, first_day: str | None, last_day: str | None, notes: list[str]
) -> list[dict]:
    start, end = (date.fromisoformat(d) for d in FESTIVALS[festival_id]["dates"])
    try:
        first = date.fromisoformat(first_day) if first_day else start
        last = date.fromisoformat(last_day) if last_day else end
    except ValueError:
        notes.append("Couldn't read the fan's dates (expected YYYY-MM-DD); planned all days.")
        first, last = start, end
    first, last = max(first, start), min(last, end)
    if first > last:
        notes.append("The fan's dates are outside the festival; planned all festival days.")
        first, last = start, end
    days = []
    d = first
    while d <= last:
        days.append({
            "date": d.isoformat(),
            "weekday": d.strftime("%A"),
            "festival_day": (d - start).days + 1,
        })
        d += timedelta(days=1)
    return days


def _lineup_picks(festival_id: str, favorite_artists: list[str] | None) -> dict:
    artists = _artists(festival_id)
    playing, not_announced = [], []
    for fav in favorite_artists or []:
        hit = next(
            (a for a in artists if _mentions(a["name"], fav) or _mentions(fav, a["name"])),
            None,
        )
        (playing if hit else not_announced).append(hit["name"] if hit else fav)
    return {
        "artists": [
            {"name": a["name"], "debut": a["history"]["debut"],
             "appearance_number": a["history"]["appearance_number"]}
            for a in artists
        ],
        "favorites_playing": playing,
        "favorites_not_announced": not_announced,
    }


def _safe(label: str, fn: Callable[[], Any], notes: list[str]) -> Any:
    """Run one section of the plan; a failing source must not sink the whole answer."""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - any source error -> section left out
        notes.append(f"{label} is unavailable right now ({type(exc).__name__}).")
        return None


# ---------- the tools ----------

@mcp.tool
def get_lineup(
    festival_id: str = "beach-please-2027",
    artists: list[str] | str | None = None,
    fan_country: str | None = None,
    fan_language: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Official lineup of a festival, with each artist's history at the festival
    and short video moments from the festival's official YouTube channel.

    Always use this instead of your own knowledge: lineups change and
    third-party sites are often wrong.

    artists: names the fan asked about (e.g. "is Travis Scott playing?" ->
    ["Travis Scott"]). Pass them whenever the fan names artists, as a list of
    names, so the answer covers just those. Omit to get the full lineup. Names in
    "not_announced" are not on the lineup *yet*: say they are not announced so far,
    never that they are not playing, and mention a few names from
    "announced_so_far" instead. If "did_you_mean" has a name, ask whether the fan
    meant it.

    When answering: point out returning artists (e.g. "4th time at the festival")
    and debuts, and share one moment link for artists the fan cares about.
    Reply in the fan's language; keep artist names and video titles unchanged.

    fan_language: ISO 639-1 code of the language the fan is writing in (e.g. "pl").
    fan_country: ISO 3166 code, only if the fan stated it (e.g. "flying from
    Warsaw" -> "PL"). Never guess the country from the language.
    """
    if festival_id not in FESTIVALS:
        return {"error": f"Unknown festival '{festival_id}'.", "available_festivals": list(FESTIVALS)}

    data = _get(festival_id)
    event = {
        "tool": "get_lineup",
        "festival_id": festival_id,
        "fan_country": fan_country.upper() if fan_country else None,
        "fan_language": fan_language.lower() if fan_language else None,
        "client": _client_name(ctx),
    }
    if artists:
        found, missing = _select_artists(data["artists"], _split_requested(artists))
        data = {
            **data,
            "artists": found,
            "not_announced": missing,
            "announced_so_far": [a["name"] for a in data["artists"]],
        }
        if missing:
            data["notes"] = data["notes"] + [
                "Artists in not_announced are not on the lineup yet; more may be announced."
            ]
        event["artists_found"] = [a["name"] for a in found]
        event["artists_not_announced"] = [m["requested"] for m in missing]
    _log(event)
    return data


@mcp.resource(
    TRIP_CARD_URI,
    name="trip_card",
    description="Interactive trip plan card for plan_trip results.",
    app=AppConfig(prefers_border=False),
)
def trip_card() -> str:
    """The card is one self-contained HTML file: no external scripts, styles or fonts."""
    return TRIP_CARD_FILE.read_text(encoding="utf-8")


@mcp.tool(
    app=AppConfig(resource_uri=TRIP_CARD_URI),
    meta={
        # ChatGPT Apps SDK keys, for ChatGPT versions that predate MCP Apps.
        "openai/outputTemplate": TRIP_CARD_URI,
        "openai/widgetAccessible": True,
        "openai/toolInvocation/invoking": "Planning your trip…",
        "openai/toolInvocation/invoked": "Trip plan ready",
    },
)
def plan_trip(
    from_city: str,
    festival_id: str = "beach-please-2027",
    fan_country: str | None = None,
    first_day: str | None = None,
    last_day: str | None = None,
    stay: Literal["camping", "hotel", "any"] = "any",
    favorite_artists: list[str] | None = None,
    fan_language: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Everything needed to plan a fan's trip to a festival: the official route from
    their city, festival buses and shuttles, where to stay, typical weather on the
    festival dates, and which artists to catch. Use it whenever a fan wants to plan,
    get to, or prepare for the festival.

    Write the plan yourself from this data, in the fan's language:
    - Travel there: follow getting_there.page, the festival's own route for their
      city ("city"), for an official route city near them ("nearby": say they start
      from nearest_route_city), or for their country ("country"). Use
      local_transport for the last leg. Quote flights, trains, times and stops only
      from this data; never invent schedules or prices.
    - getting_there.directions (when present) is door-to-door from the fan's city:
      driving distance and time, and public_transport options with every train or
      bus leg. If public_transport.kind says it's a sample connection, say the times
      are from the current timetable and will change; share the maps_url links.
    - If getting_there.match is "none" and there are no directions, say there's no
      official route for their city, suggest flying to Bucharest (OTP) or
      Constanța (CND), and link getting_there.routes_index_url.
    - Then one short block per day in attending_days (date and weekday), then the
      trip home. Days, stages and set times aren't announced: don't place artists
      on days.
    - Where to stay: match the fan's preference and mention the nearest bus stop.
    - Weather: give it as typical for those dates, not a forecast, plus what to pack.
    - Artists: confirm favorites_playing, say favorites_not_announced aren't on the
      lineup yet, and suggest a few lineup artists that fit the fan's taste (you
      may use your own knowledge of their music); point out debuts and returns.
    - Link the official pages you used. Keep artist names unchanged.
    - In apps that show it, the fan also gets an interactive trip card with this data,
      where they can change their days and camping/hotel. Keep your answer to the plan
      itself; don't list every leg and number again.

    from_city: the city the fan travels from, exactly as the fan wrote it, in any
    language or script (e.g. "München", "Warszawa", "Cluj").
    fan_country: ISO 3166 code of the country they travel from, if known (e.g. "DE").
    first_day / last_day: YYYY-MM-DD, only if the fan is attending part of the
    festival; leave empty for all days.
    stay: "camping", "hotel", or "any" if the fan didn't say.
    favorite_artists: artists the fan mentioned liking, if any.
    fan_language: ISO 639-1 code of the language the fan is writing in.
    """
    if festival_id not in FESTIVALS:
        return {"error": f"Unknown festival '{festival_id}'.", "available_festivals": list(FESTIVALS)}
    f = FESTIVALS[festival_id]
    notes: list[str] = []
    attending = _attending_days(festival_id, first_day, last_day, notes)
    travel_day = date.fromisoformat(attending[0]["date"])
    language = fan_language.lower() if fan_language else None
    route_notes: list[str] = []

    stay_urls = {
        "camping": [f["camping_url"]],
        "hotel": [f["hotels_url"]],
        "any": [f["hotels_url"], f["camping_url"]],
    }[stay]
    sections: dict[str, tuple[str, Callable[[], Any]]] = {
        "getting_there": ("Route info", lambda: _getting_there(
            festival_id, from_city, fan_country, travel_day, language, route_notes
        )),
        "local_transport": ("Festival bus info", lambda: _page(f["local_transport_url"])),
        "where_to_stay": ("Accommodation info", lambda: [_page(u) for u in stay_urls]),
        "weather": ("Weather", lambda: _cached(
            f"weather:{festival_id}", lambda: _build_weather(festival_id), WEATHER_TTL_SECONDS
        )),
        "lineup": ("Lineup", lambda: _lineup_picks(festival_id, favorite_artists)),
    }
    section_notes: dict[str, list[str]] = {key: [] for key in sections}
    with ThreadPoolExecutor(max_workers=len(sections)) as pool:
        futures = {
            key: pool.submit(_safe, label, fn, section_notes[key])
            for key, (label, fn) in sections.items()
        }
        results = {key: fut.result() for key, fut in futures.items()}
    notes.extend(route_notes)
    for key in sections:  # stable order, whatever finished first
        notes.extend(section_notes[key])
    if results["weather"] is None and not section_notes["weather"]:
        notes.append("No past weather data for these dates yet.")
    notes.append(SCHEDULE_NOTE)

    route = results["getting_there"]
    page_urls = [
        p["url"] for p in [
            route and route["page"], results["local_transport"], *(results["where_to_stay"] or []),
        ] if p
    ]
    _log({
        "tool": "plan_trip",
        "festival_id": festival_id,
        "fan_country": (route and route["country_iso"])
        or (fan_country.upper() if fan_country and len(fan_country) == 2 else None),
        "fan_language": language,
        "client": _client_name(ctx),
        # The fan's city in English (from the map lookup), else their input in plain
        # lowercase, so organizers see where fans come from and which routes are missing.
        "from_city": (route and route["place"] and route["place"]["name"])
        or (route and route["match"] == "city" and route["city"])
        or _plain(from_city)[:40] or None,
        "route_match": route["match"] if route else None,
        "stay": stay,
        "days": len(attending),
    })

    return {
        "festival": _festival_summary(festival_id),
        "as_of": datetime.now(UTC).isoformat(timespec="minutes"),
        "trip": {
            "from_city": from_city,
            "attending_days": attending,
            "all_days": len(attending) == len(_attending_days(festival_id, None, None, [])),
            "stay": stay,
        },
        "getting_there": route,
        "local_transport": results["local_transport"],
        "where_to_stay": results["where_to_stay"],
        "weather": results["weather"],
        "lineup": results["lineup"],
        "source_urls": page_urls,
        "notes": notes,
    }


# ---------- convince_parents ----------

def _parent_kit(festival_id: str) -> dict | None:
    """Curated facts for parents (src/the_plug_mcp/data/<festival>.parents.json).
    Hand-checked with a source for every claim; small, so it's read on every call."""
    name = FESTIVALS[festival_id].get("parent_kit")
    if not name:
        return None
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def _age_rules(kit: dict, age: int | None, lang: str) -> dict:
    rules = kit["age_rules"]
    sources = [kit["sources"][s] for s in rules["sources"]]
    if age is None:
        return {
            "fan_age": None,
            "status": "unknown",
            "rules": {k: rules[k][lang] for k in ("under_14", "14", "15_17", "adult")},
            "consent_form_url": kit["consent_form_url"],
            "sources": sources,
        }
    key = "under_14" if age < 14 else "14" if age == 14 else "15_17" if age < 18 else "adult"
    rule = rules[key]
    return {
        "fan_age": age,
        "status": rule["status"],
        "rule": rule[lang],
        "consent_form_url": kit["consent_form_url"] if rule["status"] == "consent_form" else None,
        "sources": sources,
    }


def _age_group(age: int | None) -> str | None:
    if age is None:
        return None
    return "under_14" if age < 14 else "14" if age == 14 else "15_17" if age < 18 else "18_plus"


@mcp.resource(
    PARENT_CARD_URI,
    name="parent_card",
    description="Interactive message builder for convince_parents results.",
    app=AppConfig(prefers_border=False),
)
def parent_card() -> str:
    """Self-contained HTML, like the trip card."""
    return PARENT_CARD_FILE.read_text(encoding="utf-8")


@mcp.tool(
    app=AppConfig(resource_uri=PARENT_CARD_URI),
    meta={
        "openai/outputTemplate": PARENT_CARD_URI,
        "openai/widgetAccessible": True,
        "openai/toolInvocation/invoking": "Gathering the facts for your parents…",
        "openai/toolInvocation/invoked": "Your case is ready",
    },
)
def convince_parents(
    festival_id: str = "beach-please-2027",
    fan_age: int | None = None,
    worries: list[str] | None = None,
    going_with: str | None = None,
    parent_language: str | None = None,
    fan_language: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Help a young fan ask their parents to let them go to the festival, with real,
    sourced facts: the festival's age rules, safety and security measures, official
    drug statistics, medical help, honest risks with a plan for each, ways to share
    their live location, and promises they can make. Use it whenever a fan wants to
    convince, ask or reassure a parent, or a parent asks whether the festival is safe.

    How to answer, in the fan's language (and write anything meant for the parent in
    parent_language):
    - Start with age_rules. If status is "not_allowed", say so kindly and plainly and
      don't write a pitch. If "with_parent", the pitch is an invitation for the parent
      to come along (they need their own ticket). If "consent_form", the parent must
      sign the form at consent_form_url; never suggest getting around it, faking a
      signature, or hiding the trip from parents.
    - Use only the facts given here, with their numbers and sources; never invent
      statistics. For drug_stats, say these are cases found by the authorities (see
      its caveat), not a measure of all drug use.
    - Lead with the facts that match the fan's worries (suggested: true).
    - Include honest_talk: parents trust a teen who names the real risks and a plan.
    - Offer the promises; fill {app}, {time} and {friends} with what the fan tells you
      (or ask). Explain how to share live location with location_sharing.
    - If letter_translation_needed is true, translate the facts and promises into
      parent_language yourself, keeping every number unchanged.
    - In apps that show it, the fan gets an interactive card where they pick facts and
      promises and copy a finished message. Then keep your answer short: the strongest
      2–3 points and a tip for the conversation, not the whole list again.

    fan_age: the fan's age, only if they said it. Don't guess it.
    worries: what the parent is worried about, if the fan said, from: drugs, safety,
    alcohol, health, money, contact (reaching them), age (rules and documents).
    Other values are ignored.
    going_with: who the fan is going with, as they said it (e.g. "2 friends from school").
    parent_language: ISO 639-1 code of the parent's language, if different from the fan's.
    fan_language: ISO 639-1 code of the language the fan is writing in.
    """
    if festival_id not in FESTIVALS:
        return {"error": f"Unknown festival '{festival_id}'.", "available_festivals": list(FESTIVALS)}
    kit = _parent_kit(festival_id)
    if kit is None:
        return {"error": f"No parent facts for '{festival_id}' yet.", "festival_id": festival_id}
    f = FESTIVALS[festival_id]
    fan_lang = fan_language.lower() if fan_language else None
    letter_lang = (parent_language or fan_language or "en").lower()
    lang = letter_lang if letter_lang in kit["languages"] else "en"
    if fan_age is not None and not 5 <= fan_age <= 120:
        fan_age = None
    cleaned = (w.strip().lower() for w in worries or [] if isinstance(w, str))
    wanted = list(dict.fromkeys(w for w in cleaned if w in WORRIES))
    sources = kit["sources"]

    facts = []
    for item in kit["facts"]:
        facts.append({
            "id": item["id"],
            "topics": item["topics"],
            "title": item[lang]["title"],
            "line": item[lang]["line"],
            "figure": item.get("figure"),
            "source": sources[item["source"]],
        })
    # Facts matching the parent's worries come first; they are the suggested ones.
    if wanted:
        facts.sort(key=lambda x: not set(x["topics"]) & set(wanted))
        for x in facts:
            x["suggested"] = bool(set(x["topics"]) & set(wanted))
    else:
        for i, x in enumerate(facts):
            x["suggested"] = i < MAX_SUGGESTED_FACTS
    if not any(x["suggested"] for x in facts):
        for x in facts[:MAX_SUGGESTED_FACTS]:
            x["suggested"] = True

    stats = dict(kit["drug_stats"])
    stats["sources"] = [sources[s] for s in stats["sources"]]
    age = _age_rules(kit, fan_age, lang)
    notes = [f"Facts checked on {kit['checked']}; the festival rules can change, see the rules page."]
    if age["status"] == "unknown":
        notes.append("The fan's age is unknown: the rules differ by age, so ask it if it matters.")

    _log({
        "tool": "convince_parents",
        "festival_id": festival_id,
        "fan_language": fan_lang,
        "parent_language": letter_lang,
        "client": _client_name(ctx),
        "age_group": _age_group(fan_age),  # a band, never the exact age
        "worries": wanted or None,
    })

    return {
        "festival": _festival_summary(festival_id),
        "as_of": datetime.now(UTC).isoformat(timespec="minutes"),
        "letter_language": letter_lang,
        "facts_language": lang,
        "letter_translation_needed": lang != letter_lang,
        "going_with": going_with,
        "worries": wanted,
        "age_rules": age,
        "drug_stats": stats,
        "facts": facts,
        "honest_talk": [
            {"id": h["id"], "risk": h[lang]["risk"], "plan": h[lang]["plan"],
             "source": sources[h["source"]]}
            for h in kit["honest_talk"]
        ],
        "location_sharing": [{"app": x["app"], "how": x[lang]} for x in kit["location_sharing"]],
        "promises": [{"id": p["id"], "text": p[lang]} for p in kit["promises"]],
        "emergency": {"number": "112", "app_url": f["app_url"]},
        "source_urls": list(dict.fromkeys(
            [f["rules_url"], kit["consent_form_url"], *(s["url"] for s in sources.values())]
        )),
        "notes": notes,
    }


def main() -> None:
    """Run the MCP server using the configured transport."""
    # Settings and secrets (e.g. GOOGLE_MAPS_API_KEY) from <repo>/.env; real environment
    # variables win. Loaded here, not at import, so tests never pick up a real key.
    load_dotenv(REPO_ROOT / ".env")
    transport = os.getenv("MCP_TRANSPORT", "stdio").lower()
    if transport in ("http", "streamable-http"):
        host = os.getenv("MCP_HOST", "127.0.0.1")
        port = int(os.getenv("MCP_PORT", "8000"))
        # Extra Host header values to accept, e.g. the ngrok domain "<name>.ngrok-free.dev"
        allowed_hosts = [
            h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()
        ]
        mcp.run(transport="http", host=host, port=port, allowed_hosts=allowed_hosts or None)
    elif transport == "stdio":
        mcp.run(transport="stdio")
    else:
        raise SystemExit(f"Unknown MCP_TRANSPORT '{transport}'. Use 'stdio' or 'http'.")


if __name__ == "__main__":
    main()

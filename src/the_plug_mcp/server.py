"""The Plug: get_lineup tool (demo version).

Everything happens at call time: scrape the official lineup, check previous
editions, search the festival's YouTube channel per artist. Results are cached
for an hour so only the first call is slow. Make one warm-up call before the demo.

pip install fastmcp httpx beautifulsoup4 yt-dlp
"""
import os
import difflib
import json
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus, unquote

import httpx
from bs4 import BeautifulSoup
from fastmcp import FastMCP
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
    }
}

CACHE_TTL_SECONDS = 3600
MOMENTS_PER_ARTIST = 3
MAX_REQUESTED_ARTISTS = 20
MAX_ARTIST_QUERY_LEN = 60
MIN_PARTIAL_MATCH_LEN = 4  # "Lil" or "Ken" alone are too ambiguous to auto-match
LOG_FILE = Path("data/events.jsonl")
HEADERS = {"User-Agent": "Mozilla/5.0 (ThePlug hackathon demo)"}

_cache: dict[str, tuple[float, dict]] = {}


# ---------- helpers ----------

def _norm(text: str) -> str:
    """Lowercase and treat '$' as 's' so A$AP Rocky == ASAP Rocky."""
    return text.lower().replace("$", "s")


def _mentions(text: str, name: str) -> bool:
    """Whole-word match, so 'Future' doesn't match 'futures' or 'Che' 'check'."""
    return re.search(rf"(?<!\w){re.escape(_norm(name))}(?!\w)", _norm(text)) is not None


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
    except Exception:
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

def _build(festival_id: str) -> dict:
    f = FESTIVALS[festival_id]
    artists = _announced_artists(_fetch(f["lineup_url"]), f["year"])
    past = _past_edition_texts(_fetch(f["history_url"]), f["past_years"])

    with ThreadPoolExecutor(max_workers=5) as pool:
        moments = list(pool.map(lambda a: _youtube_moments(f["youtube_channel"], a), artists))

    lineup = []
    for name, artist_moments in zip(artists, moments):
        editions = [y for y, text in past.items() if _mentions(text, name)]
        lineup.append({
            "name": name,
            "history": {
                "previous_editions": sorted(editions),
                "debut": not editions,
                "appearance_number": len(editions) + 1,
            },
            "moments": artist_moments,
        })

    return {
        "festival": {"id": festival_id, "name": f["name"], "dates": f["dates"], "venue": f["venue"]},
        "as_of": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "source_urls": [f["lineup_url"], f["history_url"], f["youtube_channel"]],
        "artists": lineup,
        "notes": [
            "More artists still to be announced.",
            "Days, stages and set times are not announced yet.",
            "History is based on artists shown on the official previous-editions page and may be incomplete.",
        ],
    }


def _get(festival_id: str) -> dict:
    cached = _cache.get(festival_id)
    if cached and time.time() - cached[0] < CACHE_TTL_SECONDS:
        return cached[1]
    try:
        data = _build(festival_id)
    except Exception as exc:
        if cached:  # serve stale data rather than nothing
            stale = dict(cached[1])
            stale["notes"] = stale["notes"] + [f"Showing cached data; refresh failed ({type(exc).__name__})."]
            return stale
        raise
    _cache[festival_id] = (time.time(), data)
    return data


def _log(event: dict) -> None:
    """Anonymous analytics: no user IDs, no IPs, timestamp rounded to the hour."""
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    event["hour"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:00Z")
    with LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")


# ---------- the tool ----------

@mcp.tool
def get_lineup(
    festival_id: str = "beach-please-2027",
    artists: list[str] | str | None = None,
    fan_country: str | None = None,
    fan_language: str | None = None,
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


def main() -> None:
    """Run the MCP server using the configured transport."""
    transport = os.getenv("MCP_TRANSPORT", "stdio").lower()
    if transport == "http":
        host = os.getenv("MCP_HOST", "127.0.0.1")
        port = int(os.getenv("MCP_PORT", "8000"))
        # Extra Host header values to accept, e.g. the ngrok domain: "registry-irritate-unhook.ngrok-free.dev"
        allowed_hosts = [h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
        mcp.run(transport="http", host=host, port=port, allowed_hosts=allowed_hosts or None)
    else:
         mcp.run(
        transport="http",
        host="0.0.0.0",
        port=8885,
        path="/mcp",
        )


if __name__ == "__main__":
    main()

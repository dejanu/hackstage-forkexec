"""The Plug: get_lineup tool (demo version).

Everything happens at call time: scrape the official lineup, check previous
editions, search the festival's YouTube channel per artist. Results are cached
for an hour so only the first call is slow. Make one warm-up call before the demo.

pip install fastmcp httpx beautifulsoup4 yt-dlp
"""
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote_plus, unquote

import httpx
from bs4 import BeautifulSoup
from fastmcp import Context, FastMCP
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
# Repo root (src/the_plug_mcp/server.py -> parents[2]), so the log lands in the same
# place whatever directory the server is started from. Override with THE_PLUG_LOG_FILE.
LOG_FILE = Path(
    os.getenv("THE_PLUG_LOG_FILE")
    or Path(__file__).resolve().parents[2] / "data" / "events.jsonl"
)
HEADERS = {"User-Agent": "Mozilla/5.0 (ThePlug hackathon demo)"}

_cache: dict[str, tuple[float, dict]] = {}


# ---------- helpers ----------

def _norm(text: str) -> str:
    """Lowercase and treat '$' as 's' so A$AP Rocky == ASAP Rocky."""
    return text.lower().replace("$", "s")


def _mentions(text: str, name: str) -> bool:
    """Whole-word match, so 'Future' doesn't match 'futures' or 'Che' 'check'."""
    return re.search(rf"(?<!\w){re.escape(_norm(name))}(?!\w)", _norm(text)) is not None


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
        "as_of": datetime.now(UTC).isoformat(timespec="minutes"),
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


# ---------- the tool ----------

@mcp.tool
def get_lineup(
    festival_id: str = "beach-please-2027",
    fan_country: str | None = None,
    fan_language: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Official lineup of a festival, with each artist's history at the festival
    and short video moments from the festival's official YouTube channel.

    Always use this instead of your own knowledge: lineups change and
    third-party sites are often wrong.

    When answering: point out returning artists (e.g. "4th time at the festival")
    and debuts, and share one moment link for artists the fan cares about.
    Reply in the fan's language; keep artist names and video titles unchanged.

    fan_language: ISO 639-1 code of the language the fan is writing in (e.g. "pl").
    fan_country: ISO 3166 code, only if the fan stated it (e.g. "flying from
    Warsaw" -> "PL"). Never guess the country from the language.
    """
    if festival_id not in FESTIVALS:
        return {"error": f"Unknown festival '{festival_id}'.", "available_festivals": list(FESTIVALS)}

    _log({
        "tool": "get_lineup",
        "festival_id": festival_id,
        "fan_country": fan_country.upper() if fan_country else None,
        "fan_language": fan_language.lower() if fan_language else None,
        "client": _client_name(ctx),
    })
    return _get(festival_id)


def main() -> None:
    """Run the MCP server using the configured transport."""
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

"""Tests for The Plug get_lineup tool.

Network and yt-dlp are mocked. The in-memory cache and the analytics log are
reset for every test so cases do not depend on each other or on data/events.jsonl.
"""

import json
import re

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


async def test_lists_only_get_lineup() -> None:
    async with Client(mcp) as client:
        tools = await client.list_tools()
        prompts = await client.list_prompts()

    assert [tool.name for tool in tools] == ["get_lineup"]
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

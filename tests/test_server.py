"""Tests for The Plug FastMCP server scaffold."""

from fastmcp import Client

from the_plug_mcp.server import mcp


async def test_health_check_tool() -> None:
    async with Client(mcp) as client:
        result = await client.call_tool("health_check", {})
        assert result.data == {"status": "ok", "server": "the-plug"}


async def test_lineup_information_resource() -> None:
    async with Client(mcp) as client:
        contents = await client.read_resource("lineup://information")
        assert contents
        assert "running" in contents[0].text.lower()


async def test_plan_festival_trip_prompt() -> None:
    async with Client(mcp) as client:
        result = await client.get_prompt(
            "plan_festival_trip",
            {"festival_name": "Untold", "language": "Romanian"},
        )
        assert result.messages
        text = result.messages[0].content.text
        assert "Untold" in text
        assert "Romanian" in text

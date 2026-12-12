"""FastMCP server scaffold for The Plug."""

from __future__ import annotations

import os

from fastmcp import FastMCP

mcp = FastMCP(
    name="the-plug",
    instructions=(
        "The Plug MCP server: provides festival data, live organizer updates, "
        "and trip-planning tools for fans and organizers."
    ),
)


@mcp.tool
def health_check() -> dict[str, str]:
    """Return server health status."""
    return {"status": "ok", "server": "the-plug"}


@mcp.tool
def lineup_information() -> str:
    """Return lineup information for the festival."""
    return "The Plug MCP server is running."


@mcp.prompt
def plan_festival_trip(festival_name: str, language: str = "English") -> str:
    """Prompt template for planning a festival trip in a fan's preferred language."""
    return (
        f"Help the fan plan their trip to {festival_name} from city to stage. "
        f"Respond in {language} and adapt recommendations to live schedule and weather updates."
    )


def main() -> None:
    """Run the MCP server using the configured transport."""
    transport = os.getenv("MCP_TRANSPORT", "stdio").lower()
    if transport == "http":
        host = os.getenv("MCP_HOST", "127.0.0.1")
        port = int(os.getenv("MCP_PORT", "8000"))
        mcp.run(transport="http", host=host, port=port)
    else:
         mcp.run(
        transport="http",
        host="0.0.0.0",
        port=8885,
        path="/mcp",
        )


if __name__ == "__main__":
    main()

# The Plug: hackstage-forkexec

One festival agent, everywhere fans are

**The Plug** is a single AI agent backend for festivals. It connects official festival data, live organizer updates, and local weather once, then serves fans everywhere: ChatGPT, Claude, Gemini, the festival's own channels, and messaging apps.
For fans, especially international ones: plan the whole trip from city to stage, in their own language, with a plan that adapts in real time.
For organizers with multiple festivals: one platform, separate data per festival, the same answers on every channel, and new insight into what fans want.

# FastMCP: start server

```bash
uv sync 
uv run pytest

## STDIO
uv run the-plug-mcp

# Streamable HTTP
MCP_TRANSPORT=http MCP_PORT=8885 uv run the-plug-mcp

# Inspector
npx @modelcontextprotocol/inspector --transport http --server-url http://127.0.0.1:8885/mcp
```

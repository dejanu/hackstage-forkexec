# AGENTS.md

Guidance for AI coding agents working in this repo.

## Project overview

**The Plug** (`the-plug-mcp`) is a Python [FastMCP](https://github.com/jlowin/fastmcp) server: one festival AI agent backend that serves fans through MCP clients (ChatGPT, Claude, Gemini, etc.). It is currently a hackathon demo for **Beach, Please! 2027**.

The whole application lives in `src/the_plug_mcp/server.py`. It exposes one tool, `get_lineup`, which at call time:

1. Scrapes the official lineup page for announced artists (`_announced_artists`).
2. Scrapes the previous-editions page for each artist's history (`_past_edition_texts`, `_build`).
3. Searches the festival's YouTube channel per artist with `yt-dlp` for short video "moments" (`_youtube_moments`).
4. Caches the result in memory for 1 hour (`CACHE_TTL_SECONDS`), serving stale data if a refresh fails (`_get`).
5. Logs an anonymous analytics event to `data/events.jsonl` (`_log`).

## Setup and commands

Requires Python `>=3.11`. Uses `uv`.

```bash
uv sync                 # install deps (including dev group)
uv run pytest           # run tests (see "Known issues" below)
uv run ruff check .     # lint
uv run ruff format .    # format (line length 100)
```

Run the server:

```bash
# Default (see "Known issues": this currently starts HTTP, not stdio)
uv run the-plug-mcp

# Streamable HTTP on a chosen port
MCP_TRANSPORT=http MCP_PORT=8885 uv run the-plug-mcp

# Expose via ngrok (requires MCP_ALLOWED_HOSTS to include the ngrok host)
MCP_TRANSPORT=http MCP_PORT=8885 MCP_ALLOWED_HOSTS=<host>.ngrok-free.dev uv run the-plug-mcp

# Inspect the HTTP server
npx @modelcontextprotocol/inspector --transport http --server-url http://127.0.0.1:8885/mcp
```

### Environment variables

Read directly with `os.getenv` in `main()`. Nothing loads `.env` automatically (there is no `python-dotenv` dependency), so export these in your shell.

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `MCP_TRANSPORT` | `stdio` | `http` to serve Streamable HTTP; anything else falls through to the HTTP branch (see below). |
| `MCP_HOST` | `127.0.0.1` | Bind host when `MCP_TRANSPORT=http`. |
| `MCP_PORT` | `8000` | Port when `MCP_TRANSPORT=http`. |
| `MCP_ALLOWED_HOSTS` | empty | Comma-separated extra `Host` headers to accept (e.g. an ngrok domain). |

`.env.example` documents these. `.env` and `.env.local` are git-ignored.

## Repository layout

```
src/the_plug_mcp/
  __init__.py        # re-exports `mcp`
  server.py          # all app logic, tool definition, and main()
tests/
  test_server.py     # fastmcp.Client-based async tests
data/
  events.jsonl       # anonymous analytics log, appended at runtime
functionalities.md   # product roadmap / planned tools (not implemented)
pyproject.toml       # deps, entry point, pytest and ruff config
README.md            # run and inspect instructions
```

Entry point: `the-plug-mcp` -> `the_plug_mcp.server:main`.

## Conventions and constraints

- **Adding a festival:** add an entry to `FESTIVALS` in `server.py`. Note that the scrapers are written for `beach-please.ro` HTML (the `/images/lineup/<slug>-<year>.*` image naming and `id="<year>"` anchors). A new festival will likely need its own selectors or a generalized parser.
- **The tool docstring is part of the prompt.** The `get_lineup` docstring tells the LLM how to answer (point out returning artists, reply in the fan's language, keep names unchanged, don't guess country from language). Treat edits to it as behavior changes, not just docs.
- **Analytics stay anonymous.** `_log` must not record user IDs, IPs, or precise timestamps. It rounds to the hour. Don't add fields that identify a fan.
- **Fan-supplied parameters:** `fan_country` should only be set when the fan stated it. Never infer it from language.
- **Don't hit live services in tests.** `_fetch`, `_youtube_moments`, and `_build` make real HTTP and `yt-dlp` calls. Mock them (for example `httpx`, `YoutubeDL`, or the `_build` / `_get` functions) and clear `_cache` between tests.
- **Mind the cache.** `_cache` is a module-level dict. It persists across calls within a process, so tests that touch `get_lineup` need to reset it.
- **Path to the log is relative.** `LOG_FILE = Path("data/events.jsonl")` resolves against the current working directory. Run the server from the repo root or the log lands elsewhere.
- Ruff: `line-length = 100`, `target-version = "py311"`.
- Keep the server in a single module until there is a clear reason to split it. The current design is intentionally small.

## Known issues (check before relying on them)

1. **Transport default mismatch.** `main()` defaults `MCP_TRANSPORT` to `stdio`, but the `else` branch ignores that and runs HTTP on `0.0.0.0:8885` at `/mcp`. The README's "STDIO" section (`uv run the-plug-mcp`) therefore does not start stdio. Fix `main()` or the docs before relying on stdio clients.

## Working agreements

- Read `README.md` and `server.py` before making changes. The whole app is in one file.
- Keep changes small and scoped. Don't add dependencies without a clear need.
- Don't commit `.env`, secrets, or runtime analytics data.
- When changing `get_lineup`'s output shape or docstring, update `tests/test_server.py` in the same change.
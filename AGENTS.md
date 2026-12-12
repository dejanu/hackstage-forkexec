# AGENTS.md

Guidance for AI coding agents working in this repo.

## Project overview

**The Plug** (`the-plug-mcp`) is a Python [FastMCP](https://github.com/jlowin/fastmcp) server: one festival AI agent backend that serves fans through MCP clients (ChatGPT, Claude, Gemini, etc.).

**Multi-festival vision:** For now, only **Beach, Please! 2027** is onboarded as a hackathon demo, but the goal is to support **any festival** and make onboarding a new festival take only a couple of minutes (config-driven, separate data per festival, same tools across every channel). Keep this in mind when designing new features, data models, or scrapers—avoid hardcoding Beach, Please!-specific assumptions where a festival-agnostic pattern is just as simple.

The whole application lives in `src/the_plug_mcp/server.py`. It exposes one tool, `get_lineup`, which at call time:

1. Scrapes the official lineup page for announced artists (`_announced_artists`).
2. Scrapes the previous-editions page for each artist's history (`_past_edition_texts`, `_build`).
3. Searches the festival's YouTube channel per artist with `yt-dlp` for short video "moments" (`_youtube_moments`).
4. Caches the result in memory for 1 hour (`CACHE_TTL_SECONDS`), serving stale data if a refresh fails (`_get`).
5. Logs an anonymous analytics event to `data/events.jsonl` (`_log`).

The full `get_lineup` contract is in the "The `get_lineup` tool" section below. Read it before changing the tool.

## Setup and commands

Requires Python `>=3.11`. Uses `uv`.

```bash
uv sync                 # install deps (including dev group)
uv run pytest           # run tests (network and yt-dlp are mocked)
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
  test_server.py     # fastmcp.Client-based async tests, network and yt-dlp mocked
data/
  events.jsonl       # anonymous analytics log, appended at runtime (git-ignored)
functionalities.md   # product roadmap / planned tools (not implemented)
pyproject.toml       # deps, entry point, pytest and ruff config
README.md            # run and inspect instructions
```

Entry point: `the-plug-mcp` -> `the_plug_mcp.server:main`.

## The `get_lineup` tool

### Purpose and status

Returns the official festival lineup, plus each artist's history at the festival and short video moments from the official YouTube channel. It gives fans more than a plain LLM answer, and gives organizers anonymous demand data.

This is a demo. All work happens at call time. A separate ingestion pipeline comes later.

### Signature

```python
get_lineup(
    festival_id: str = "beach-please-2027",
    artists: list[str] | str | None = None, # names the fan asked about; omit for the full lineup
    fan_country: str | None = None,   # ISO 3166, only if the fan stated it; never inferred from language
    fan_language: str | None = None,  # ISO 639-1, the language the fan writes in
) -> dict
```

### Data sources

| Source | Used for |
|---|---|
| `https://beach-please.ro/line-up` | Announced 2027 artists, from image filenames like `/images/lineup/<slug>-2027.webp`. Name is taken from `alt`, falling back to the slug. |
| `https://beach-please.ro/previous-editions` | Past appearances: a whole-word name match inside each year's section (`id="2022"` … `id="2026"`). |
| `https://www.youtube.com/@BEACHPLEASEfestival/search?query=<artist>` | Video moments, fetched with `yt-dlp` (`extract_flat`). |

Festival config (name, dates, venue, URLs, past years) lives in the `FESTIVALS` dict, keyed by `festival_id`.

### Flow

1. Unknown `festival_id`: return an error and the list of available festivals.
2. Return cached data if it is under 1 hour old. Otherwise rebuild:
   - Scrape the lineup and the previous-editions page (httpx + BeautifulSoup).
   - Search YouTube per artist in parallel (5 threads).
   - Keep only videos whose title names the artist (whole word).
   - Rank Shorts first, then by views. Keep the top 3.
3. If a rebuild fails and cached data exists, return the cached data with a note.
4. If `artists` is given, keep only those lineup entries (`_select_artists`). A single string is split on commas, semicolons and new lines (`_split_requested`). Names not on the lineup go to `not_announced` with up to 3 `did_you_mean` suggestions (difflib close matches plus substring matches), and a note is added. `announced_so_far` lists every lineup name so the LLM can offer alternatives. At most 20 names are processed, each trimmed to 60 characters. The cached full lineup is never modified.
5. Log an anonymous analytics event (after the data is ready, so a failed build logs nothing).

### Matching rules

- Whole-word, case-insensitive, so "Che" doesn't match "check".
- `$` is treated as `s`, so A$AP Rocky = ASAP Rocky.
- Requested artist names are compared with `_key`: case, accents, punctuation and spaces are ignored and `$` is read as `s`, so "asap rocky" finds "A$AP Rocky". A partial name counts as found when it is whole words inside exactly one lineup name and at least 4 characters long (`_resolve`, `MIN_PARTIAL_MATCH_LEN`): "Lil Uzi" finds "Lil Uzi Vert", but "Lil" or "Ken" alone only get suggestions. Fuzzy (typo) matches are only suggested, never auto-selected.
- A video counts as a Short if its URL contains `/shorts/` or it is 3 minutes or less.

### Response shape

```json
{
  "festival": {"id": "...", "name": "...", "dates": ["..."], "venue": "..."},
  "as_of": "ISO timestamp",
  "source_urls": ["..."],
  "artists": [{
    "name": "Yeat",
    "history": {"previous_editions": [2024, 2025, 2026], "debut": false, "appearance_number": 4},
    "moments": [{"title": "...", "url": "...", "is_short": true, "views": 0}]
  }],
  "notes": [
    "More artists still to be announced.",
    "Days, stages and set times are not announced yet.",
    "History is based on artists shown on the official previous-editions page and may be incomplete."
  ]
}
```

When `artists` is passed, `artists` holds only the matches and these are added:

```json
"not_announced": [{"requested": "Yaet", "did_you_mean": ["Yeat"]}],
"announced_so_far": ["Lil Uzi Vert", "Yeat", "Swae Lee", "Ken Carson"],
"notes": ["...", "Artists in not_announced are not on the lineup yet; more may be announced."]
```

### Instructions to the LLM (in the docstring)

- Always use this tool instead of your own knowledge.
- Pass `artists` whenever the fan names artists. For `not_announced` names, say "not announced so far", never "not playing", and mention a few names from `announced_so_far`. Ask about `did_you_mean` suggestions.
- Point out returning artists and debuts. Share one moment link for artists the fan cares about.
- Reply in the fan's language. Keep artist names and video titles unchanged.

### Analytics (GDPR-safe)

- One line per call in `data/events.jsonl`: `{tool, festival_id, fan_country, fan_language, hour}`, plus `artists_found` and `artists_not_announced` when `artists` was passed.
- `artists_not_announced` is the demand signal for artists not booked yet (e.g. which artists Polish fans keep asking for).
- No user IDs, no IPs, no conversation text. Timestamps are rounded to the hour.
- Purpose: organizer insights on where fans come from, which languages to support, and demand over time.

### Known limitations and TODO

- The first call is slow (scraping plus 5 YouTube searches). Make a warm-up call before demos.
- Scraping depends on the site's HTML (image filenames, year ids). Verify on the first run.
- History only covers artists *pictured* on the previous-editions page.
- No `day` or `headliner` data. The site doesn't publish it yet.
- Not yet logged: which client the call came from (Claude, ChatGPT, etc.), available via MCP `clientInfo`.
- Planned: move scraping and YouTube search into the ingestion pipeline, so the tool reads from local data.

## Conventions and constraints

- **Adding a festival:** add an entry to `FESTIVALS` in `server.py`. Note that the scrapers are written for `beach-please.ro` HTML (the `/images/lineup/<slug>-<year>.*` image naming and `id="<year>"` anchors). A new festival will likely need its own selectors or a generalized parser.
- **The tool docstring is part of the prompt.** The `get_lineup` docstring tells the LLM how to answer (point out returning artists, reply in the fan's language, keep names unchanged, don't guess country from language). Treat edits to it as behavior changes, not just docs. Keep the "Instructions to the LLM" list above in sync with the docstring.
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

- Read `README.md`, this file, and `server.py` before making changes. The whole app is in one file.
- Keep changes small and scoped. Don't add dependencies without a clear need.
- Don't commit `.env`, secrets, or runtime analytics data.
- When changing `get_lineup`'s output shape, docstring, or behavior, update `tests/test_server.py` and the `get_lineup` section of this file in the same change.

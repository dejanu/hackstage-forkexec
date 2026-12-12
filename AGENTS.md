# AGENTS.md

Guidance for AI coding agents working in this repo.

## Project overview

**The Plug** (`the-plug-mcp`) is a Python [FastMCP](https://github.com/jlowin/fastmcp) server: one festival AI agent backend that serves fans through MCP clients (ChatGPT, Claude, Gemini, etc.).

**Multi-festival vision:** For now, only **Beach, Please! 2027** is onboarded as a hackathon demo, but the goal is to support **any festival** and make onboarding a new festival take only a couple of minutes (config-driven, separate data per festival, same tools across every channel). Keep this in mind when designing new features, data models, or scrapers—avoid hardcoding Beach, Please!-specific assumptions where a festival-agnostic pattern is just as simple.

The whole application lives in `src/the_plug_mcp/server.py`. It exposes three tools:

- **`get_lineup`**, which at call time:
  1. Scrapes the official lineup page for announced artists (`_announced_artists`).
  2. Scrapes the previous-editions page for each artist's history (`_past_edition_texts`, `_build_artists`).
  3. Searches the festival's YouTube channel per artist with `yt-dlp` for short video "moments" (`_youtube_moments`).
  4. Caches the result in memory for 1 hour (`CACHE_TTL_SECONDS`), serving stale data if a refresh fails (`_get`).
  5. Logs an anonymous analytics event to `data/events.jsonl` (`_log`).
- **`plan_trip`**, which gathers the facts for a fan's trip (official route from their city, festival buses, where to stay, typical weather, lineup picks) and lets the AI write the plan.
- **`convince_parents`**, which gives a teenager sourced facts (age rules, safety, official drug statistics, honest risks, promises) to ask their parents, from a curated data file.

Both tools share one in-memory cache (`_cache`, via `_cached`). Read each tool's section below before changing it.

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
# Default: stdio (for local MCP clients such as Claude Desktop)
uv run the-plug-mcp

# Streamable HTTP on a chosen port
MCP_TRANSPORT=http MCP_PORT=8885 uv run the-plug-mcp

# Expose via ngrok (requires MCP_ALLOWED_HOSTS to include the ngrok host)
MCP_TRANSPORT=http MCP_PORT=8885 MCP_ALLOWED_HOSTS=<host>.ngrok-free.dev uv run the-plug-mcp

# Inspect the HTTP server
npx @modelcontextprotocol/inspector --transport http --server-url http://127.0.0.1:8885/mcp
```

### Environment variables

`main()` loads `<repo>/.env` with `python-dotenv` (real environment variables win). It is loaded in `main()`, not at import, so tests never see a real key. `.env` is git-ignored.

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `MCP_TRANSPORT` | `stdio` | `stdio`, or `http` to serve Streamable HTTP at `/mcp`. Any other value exits with an error. |
| `MCP_HOST` | `127.0.0.1` | Bind host when `MCP_TRANSPORT=http`. |
| `MCP_PORT` | `8000` | Port when `MCP_TRANSPORT=http`. |
| `MCP_ALLOWED_HOSTS` | empty | Comma-separated extra `Host` headers to accept (e.g. an ngrok domain). |
| `THE_PLUG_LOG_FILE` | `<repo>/data/events.jsonl` | Where analytics events are appended. |
| `GOOGLE_MAPS_API_KEY` | empty | Google Maps key (Geocoding API + Routes API) for `plan_trip`. Without it, OpenStreetMap is used: places and driving only. Never commit it. |

`.env.example` documents these. `.env` and `.env.local` are git-ignored.

## Repository layout

```
src/the_plug_mcp/
  __init__.py        # re-exports `mcp`
  server.py          # all app logic, tool definition, and main()
  ui/trip_card.html  # interactive trip card shown with plan_trip (MCP Apps)
  ui/parent_card.html  # message builder shown with convince_parents (MCP Apps)
  data/<festival>.parents.json  # curated, sourced facts for convince_parents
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

- One line per call in `data/events.jsonl`: `{tool, festival_id, fan_country, fan_language, client, hour}`, plus `artists_found` and `artists_not_announced` when `artists` was passed.
- `artists_not_announced` is the demand signal for artists not booked yet (e.g. which artists Polish fans keep asking for).
- `client` is the AI app's name from MCP `clientInfo` (e.g. `claude-ai`, `openai-mcp`). It names the app, not the fan.
- No user IDs, no IPs, no conversation text. Timestamps are rounded to the hour.
- Purpose: organizer insights on where fans come from, which languages to support, and demand over time.

### Known limitations and TODO

- The first call is slow (scraping plus 5 YouTube searches). Make a warm-up call before demos.
- Scraping depends on the site's HTML (image filenames, year ids). Verify on the first run.
- History only covers artists *pictured* on the previous-editions page.
- No `day` or `headliner` data. The site doesn't publish it yet.
- Planned: move scraping and YouTube search into the ingestion pipeline, so the tool reads from local data.

## The `plan_trip` tool

### Purpose

Gives the AI everything it needs to write a day-by-day trip plan for a fan: how to get there from their city, the last leg by festival bus, where to stay, what the weather is usually like, and which artists to catch. The tool returns facts; the AI writes the plan. The docstring tells it how (see below).

### Signature

```python
plan_trip(
    from_city: str,                      # as the fan wrote it, any language: "München", "Cluj"
    festival_id: str = "beach-please-2027",
    fan_country: str | None = None,      # ISO 3166 code (an English name also works)
    first_day: str | None = None,        # YYYY-MM-DD, only for partial attendance
    last_day: str | None = None,
    stay: Literal["camping", "hotel", "any"] = "any",
    favorite_artists: list[str] | None = None,
    fan_language: str | None = None,     # ISO 639-1
) -> dict
```

### Data sources (URLs in `FESTIVALS`)

| Config key | Page | Used for |
|---|---|---|
| `routes_url` | `/how-to-get-here` | Index of official route pages: `/how-to-get-here/<country>` and `/<country>/<city>` (about 140 cities). The country link text starts with a flag emoji, which gives its ISO code. |
| (from the index) | `/how-to-get-here/<country>/<city>` | The route from the fan's city: flights, airports, transfer. |
| `local_transport_url` | `/buses` | Festival shuttle from Bucharest airport, coastal buses, stops. |
| `hotels_url`, `camping_url` | `/where-to-stay`, `/camping` | Accommodation, picked by `stay`. |
| `latitude`, `longitude`, `timezone` | Open-Meteo archive API (`WEATHER_URL`) | Typical weather: the festival dates in the last 5 complete years. No API key. |
| (shared with `get_lineup`) | lineup + previous editions | Artists and debut/returning status, without YouTube. |
| `GOOGLE_MAPS_API_KEY` set | Google Geocoding API (`GOOGLE_GEOCODE_URL`) | The fan's city in any language or script -> English name, country, coordinates (`_geocode`). |
| `GOOGLE_MAPS_API_KEY` set | Google Routes API (`GOOGLE_ROUTES_URL`) | Door-to-door directions: driving, and trains/buses with every leg (`_driving`, `_transit`). Instructions come back in `fan_language`. |
| no key | OpenStreetMap Nominatim + OSRM demo server | Fallback: places and driving only, throttled to 1 request per second (`_osm_get`). |
| `country_code` | — | Fans from the festival's own country always get directions (there are no domestic route pages). |

Pages are reduced to the readable text of `<main>` (`_page_text`: no nav, header, footer or scripts), capped at `PAGE_TEXT_LIMIT` characters, and cached per URL for 1 hour (`_page`). Weather is cached for 24 hours, places for 30 days, directions for 1 hour.

### Flow

1. Unknown `festival_id`: return an error.
2. Work out `attending_days` from `first_day`/`last_day`, clamped to the festival. Missing dates mean all days; unreadable or out-of-range dates fall back to all days with a note.
3. Fetch five sections in parallel: `getting_there`, `local_transport`, `where_to_stay`, `weather`, `lineup`. Each one runs through `_safe`: if a section fails, it is `null` and a note says so, and the other sections still come back.
4. Log an anonymous analytics event and return.

### Route matching (`_getting_there`)

1. Look the fan's city up on the map (`_geocode`): "München" -> Munich, DE; "Москва" -> Moscow, RU. If the lookup fails, a note says so and matching uses the raw name.
2. Match the raw name, then the English name, against the route pages of the fan's country (`_find_city`). Names are compared with `_plain`: no accents, lowercase, punctuation as spaces. An exact name or slug wins, then a whole-word match either way ("Frankfurt" -> "Frankfurt Rhine-Main").
3. No match: find the closest route city in the same country (`_nearest_route_city`, by straight-line distance). Within `NEARBY_KM` (200 km) it becomes the fan's route ("Leipzig" -> Berlin, "Dortmund" -> Ruhr).
4. `getting_there.match` is `"city"`, `"nearby"`, `"country"` (the country page plus `cities_with_routes`), or `"none"` (no page; only `routes_index_url`).
5. `getting_there.directions` is filled for `"country"` and `"none"`, and always for fans from the festival's country (`country_code`).

### Directions (`_directions`)

- `driving`: distance, duration (localized), Google Maps link.
- `public_transport` (Google only): up to `MAX_TRANSIT_OPTIONS` connections with every train/bus leg (line, operator, stops, times). Rail first (`FEWER_TRANSFERS`); if there's none, any transit. Alternatives that only differ in how you reach the first station are merged.
- Timetables for festival dates are only published weeks ahead. If the travel day (first attending day) is within `TIMETABLE_HORIZON_DAYS` and Google has it, `kind` is `"timetable for the travel day"`. Otherwise it's a sample connection on tomorrow's timetable, and `kind` says the times will change.
- Departure is ~07:00 in Europe (05:00 UTC), to get morning connections.

### Response shape

```json
{
  "festival": {"id": "...", "name": "...", "dates": ["..."], "venue": "..."},
  "as_of": "ISO timestamp",
  "trip": {"from_city": "Munich", "attending_days": [{"date": "2027-07-07", "weekday": "Wednesday", "festival_day": 1}], "all_days": true, "stay": "any"},
  "getting_there": {
    "match": "none", "place": {"name": "Cluj-Napoca", "country_code": "RO", "address": "Cluj-Napoca, Romania"},
    "country": null, "country_iso": "RO", "city": null, "nearest_route_city": null,
    "routes_index_url": "...", "page": null,
    "directions": {
      "provider": "Google Maps",
      "driving": {"distance_km": 717, "duration": "8 ore 3 min", "maps_url": "https://www.google.com/maps/dir/?api=1&..."},
      "public_transport": {
        "kind": "sample connection on the current timetable; ...", "date": "2026-12-13", "maps_url": "...",
        "options": [{"duration": "14 ore 47 min", "legs": [{"mode": "HEAVY_RAIL", "line": "IC", "operator": "CFR Calatori", "from": "Cluj Napoca", "to": "București Nord", "departs": "08:48", "arrives": "...", "stops": 12}]}]
      }
    }
  },
  "local_transport": {"url": "...", "title": "...", "text": "..."},
  "where_to_stay": [{"url": "...", "title": "...", "text": "..."}],
  "weather": {"kind": "typical weather for these dates, not a forecast", "based_on_years": [2022], "avg_high_c": 29.2, "avg_low_c": 20.0, "hottest_day_c": 32.2, "coolest_night_c": 15.5, "rainy_days_percent": 16, "source": "Open-Meteo historical weather"},
  "lineup": {"artists": [{"name": "Yeat", "debut": false, "appearance_number": 4}], "favorites_playing": ["Yeat"], "favorites_not_announced": ["Drake"]},
  "source_urls": ["..."],
  "notes": ["Days, stages and set times are not announced yet."]
}
```

### Instructions to the LLM (in the docstring)

- Write the plan from this data in the fan's language: travel there, one block per attending day, the trip home.
- Quote flights, times and stops only from the data. Never invent schedules or prices.
- `"nearby"`: say the fan starts from `nearest_route_city`. Directions: give driving and public transport, say sample timetables will change, share the Maps links.
- With no route page and no directions, suggest flying to Bucharest (OTP) or Constanța (CND) and link the routes index.
- Don't place artists on days (not announced). Present weather as typical, not a forecast, plus what to pack.
- Confirm favorites that are playing, say which aren't announced, suggest lineup artists that fit the fan's taste, point out debuts and returns.
- Link the official pages used. Keep artist names unchanged.

### Analytics

One line per call: `{tool, festival_id, fan_country, fan_language, client, from_city, route_match, stay, days, hour}`.
- `fan_country` is the matched route's country, else the stated ISO code.
- `fan_country` comes from the map lookup when there is one.
- `from_city` is the fan's city in English from the map lookup ("München" -> Munich), else the matched route city, else the input in plain lowercase (max 40 characters). Cities with `route_match` `nearby`/`country`/`none` tell organizers which route pages to add.
- Only the city name is sent to Google/OpenStreetMap, nothing about the fan.

### Known limitations

- The first call is a few seconds slower (routes index, several pages, weather). Repeat calls are cached.
- Page text is plain text without links; the "Open in Maps" links on the bus page are lost.
- Domestic routes (from Romanian cities) have no route pages; they rely on `directions`.
- Directions start from the city centre the map returns, so the first leg (city bus/metro to the station) is approximate.
- Without `GOOGLE_MAPS_API_KEY` there's no public transport, and the OpenStreetMap demo servers are rate-limited: fine for a demo, not for production.
- `where_to_stay` only has what the page renders without JavaScript (the Costinești tab of the hotel list).

## The `convince_parents` tool

### Purpose

Helps a young fan ask their parents to let them go, with real facts instead of "everyone's going". The parent side of the pitch: a teen who brings sources, names the risks and makes promises is more convincing, and the festival looks responsible.

### Signature

```python
convince_parents(
    festival_id: str = "beach-please-2027",
    fan_age: int | None = None,          # only if the fan said it
    worries: list[str] | None = None,    # drugs, safety, alcohol, health, money, contact, age; others ignored
    going_with: str | None = None,       # "2 friends from school"
    parent_language: str | None = None,  # ISO 639-1, if different from the fan's
    fan_language: str | None = None,
) -> dict
```

### Data: a curated file, not scraping

`FESTIVALS[...]["parent_kit"]` names `src/the_plug_mcp/data/<festival>.parents.json`. Every claim in it has a source (`sources`), and `checked` is the date it was verified. It holds, in `en` and `ro` (`languages`):

- `age_rules`: under 14 not allowed; 14 only with a parent who has a ticket; 15–17 alone with the signed Parental Consent Declaration (`consent_form_url`); 18+ ID and ticket. From `/rules` and `/faq`.
- `drug_stats`: DIICOT's April–October 2026 report: drug detections at Beach, Please! fell from 36 (2025) to 10 (2026), −72.2%; Untold 108 → 81, Electric Castle 65 → 60; all three 209 → 151 (−27.8%). With a `caveat`: cases found by the authorities, not a measure of use.
- `facts`: one-line arguments with `topics` (the worries they answer) and a `figure` for the card.
- `honest_talk`: real risks (crowds and busy medics, drugs still turn up, late nights), each with a plan.
- `location_sharing`: how to share live location with Google Maps, Find My, Life360 and WhatsApp.
- `promises`: templates with `{app}`, `{time}`, `{friends}` placeholders.

Onboarding a festival means writing this file and adding `parent_kit`, `rules_url` and `app_url` to `FESTIVALS`. Re-check the numbers and rules before each edition, and update `checked`.

### Behavior

- Facts come back in `parent_language` if the file has it, else `fan_language`, else English. If the parent's language isn't in the file, `letter_translation_needed` is true and the AI translates.
- Facts matching `worries` come first and get `suggested: true`; without worries, the first 5 are suggested.
- `age_rules.status` is `not_allowed`, `with_parent`, `consent_form`, `adult`, or `unknown` (then all four rules are returned).

### Instructions to the LLM (in the docstring)

- Start with the age rules. Too young: say so kindly, no pitch. 14: invite the parent along. 15–17: the parent signs the consent form; never suggest faking it or hiding the trip.
- Use only the given facts and numbers; say the drug statistics are cases found, not all use.
- Lead with the parent's worries, include the honest risks, offer the promises and explain location sharing.
- With the card shown, keep the answer short: the strongest 2–3 points and a tip for the talk.

### The parent card (`ui/parent_card.html`, `PARENT_CARD_URI`)

Same wiring and protocol as the trip card (see below). The fan fills in their name, the parent's name, friends, check-in time and location app, picks facts, promises and honest risks, and gets a message in the parent's language that updates as they go. Buttons: copy, "make it more convincing" and "write it in my parent's language" (`ui/message`), consent form (`ui/open-link`), plan the trip. Changing the age calls `convince_parents` again (`tools/call`). The message templates (`LETTER`) and labels (`STRINGS`) exist in `en` and `ro`; other languages fall back to English labels. Under 14, the card shows only the rule and a button to ask the AI for alternatives.

### Analytics

One line per call: `{tool, festival_id, fan_language, parent_language, client, age_group, worries, hour}`. `age_group` is a band (`under_14`, `14`, `15_17`, `18_plus`), never the exact age. Organizers see which worries parents have and which languages they speak.

### Known limitations

- The facts are hand-curated: they don't update themselves. DIICOT figures are for 2025–2026.
- Copying uses the clipboard API, with a select-and-copy fallback; some hosts' sandboxes may block both, so the "copy" button may need a manual copy there.

## The trip card (MCP Apps UI)

`plan_trip` comes with an interactive card that ChatGPT and Claude show under the AI's answer. It uses the MCP Apps extension (`io.modelcontextprotocol/ui`, protocol `2026-01-26`). Other apps ignore it and get the same data.

### Wiring (`server.py`)

- `trip_card()` serves `ui/trip_card.html` as the resource `TRIP_CARD_URI` (`ui://the-plug/trip-card-v1.html`, MIME `text/html;profile=mcp-app`).
- `plan_trip` points to it: `app=AppConfig(resource_uri=TRIP_CARD_URI)` sets `_meta.ui.resourceUri`. The `openai/*` meta keys are for ChatGPT versions that predate MCP Apps.
- **Bump the version in `TRIP_CARD_URI` whenever the HTML changes**: hosts cache UI resources by URI.

### How the card works (`ui/trip_card.html`)

- One self-contained file: no external scripts, styles, fonts or images, because the host's iframe sandbox and CSP would block them. Keep it that way, or declare the domains in `AppConfig(csp=...)` on the resource.
- Protocol (JSON-RPC over `postMessage` to `window.parent`):
  - Sends `ui/initialize`, then `ui/notifications/initialized`. Gets theme, locale and style variables from `hostContext`.
  - Receives `ui/notifications/tool-input` (arguments) and `ui/notifications/tool-result` (renders `structuredContent`).
  - Changing days or camping/hotel calls `tools/call` → `plan_trip` with new arguments, re-renders, and tells the AI with `ui/update-model-context` (always in English).
  - Quick-reply buttons send `ui/message`. Links use `ui/open-link`. Height changes send `ui/notifications/size-changed`. "Expand" sends `ui/request-display-mode`.
  - Falls back to ChatGPT's `window.openai` (`toolOutput`, `callTool`, `sendFollowUpMessage`, `openExternal`) when present.
- Labels are translated for en, ro, de, pl, ru, es (`STRINGS`), picked from `fan_language`, then the host locale. Dates use the browser's `Intl` formatting, so they work in any language. Page text from the festival site stays in English.
- All fetched text is rendered with `textContent` (the `el()` helper), never `innerHTML`. A test checks this.

### Previewing without ChatGPT

Serve a host page that iframes the card (`sandbox="allow-scripts"`) and answers the protocol messages above, with `tools/call` going to `fastmcp.Client(mcp).call_tool`. FastMCP also has `fastmcp dev apps`, but it needs `fastmcp[apps]`.

### Known limitations

- Not yet tested inside ChatGPT and Claude themselves, only in a local host that follows the spec. Check card height, links and fullscreen there.
- Packing-list ticks are kept only for the card's lifetime (ChatGPT: `widgetState`).

## Conventions and constraints

- **Adding a festival:** add an entry to `FESTIVALS` in `server.py`. Note that the scrapers are written for `beach-please.ro` HTML (the `/images/lineup/<slug>-<year>.*` image naming and `id="<year>"` anchors). A new festival will likely need its own selectors or a generalized parser.
- **Tool docstrings are part of the prompt.** The `get_lineup` docstring tells the LLM how to answer (point out returning artists, reply in the fan's language, keep names unchanged, don't guess country from language). Treat edits to it as behavior changes, not just docs. Keep the "Instructions to the LLM" list above in sync with the docstring.
- **Analytics stay anonymous.** `_log` must not record user IDs, IPs, or precise timestamps. It rounds to the hour. Don't add fields that identify a fan.
- **Fan-supplied parameters:** `fan_country` should only be set when the fan stated it. Never infer it from language.
- **Don't hit live services in tests.** `_fetch`, `_fetch_json`, `_post_json`, `_osm_get`, `_youtube_moments`, and `_build` make real HTTP and `yt-dlp` calls. The test fixture refuses them all and removes `GOOGLE_MAPS_API_KEY`. Mock them (for example `httpx`, `YoutubeDL`, or the `_build` / `_get` functions) and clear `_cache` between tests.
- **Mind the cache.** `_cache` is a module-level dict shared by both tools (keys: `<festival_id>`, `artists:`, `page:`, `routes:`, `weather:`, `geo:`, `dir:`). It persists across calls within a process, so tests reset it.
- **Log path.** `LOG_FILE` defaults to `<repo>/data/events.jsonl`, resolved from `server.py`'s location, so the working directory doesn't matter. Override with `THE_PLUG_LOG_FILE`.
- Ruff: `line-length = 100`, `target-version = "py311"`.
- Keep the server in a single module until there is a clear reason to split it. The current design is intentionally small.

## Working agreements

- Read `README.md`, this file, and `server.py` before making changes. The whole app is in one file.
- Keep changes small and scoped. Don't add dependencies without a clear need.
- Don't commit `.env`, secrets, or runtime analytics data.
- When changing a tool's output shape, docstring, or behavior, update `tests/test_server.py` and that tool's section of this file in the same change.

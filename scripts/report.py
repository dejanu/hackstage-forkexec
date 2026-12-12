"""Summarize the analytics log for festival planning, from a local file.

Shows which artists fans ask for (booked and not yet announced), which languages
they write in, and how many calls come in as the festival gets closer.
Standard library only; it never touches the network.

Usage:
    uv run python scripts/report.py                  # data/events.jsonl in the repo
    uv run python scripts/report.py copy.jsonl --top 20
"""

import argparse
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

DEFAULT_LOG = Path(__file__).resolve().parents[1] / "data" / "events.jsonl"
WEEK = 7
NAME_CAP = 40


def load_events(path: Path) -> list[dict]:
    events = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # one damaged line should not break the whole report
    return events


def name_key(name: str) -> str:
    """Same idea as the server's log form: letters and digits only, lowercase, capped.
    Applied here too so older log lines with raw names count together with new ones."""
    text = unicodedata.normalize("NFKD", str(name).lower().replace("$", "s"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "", text)[:NAME_CAP]


def week_bucket(days_to_festival: int | None) -> tuple[int, str]:
    """Sort key and label for a days-to-festival value, in weekly buckets."""
    if days_to_festival is None:
        return (10**6, "unknown (older log line)")
    if days_to_festival < 0:
        return (-1, "festival started")
    low = (days_to_festival // WEEK) * WEEK
    return (low, f"{low}-{low + WEEK - 1} days before")


def summarize(events: list[dict], top: int = 10) -> str:
    tools: Counter[str] = Counter()
    found: Counter[str] = Counter()
    wanted: Counter[str] = Counter()
    languages: Counter[str] = Counter()
    weeks: Counter[tuple[int, str]] = Counter()

    for event in events:
        tools[event.get("tool", "unknown")] += 1
        found.update(event.get("artists_found") or [])
        wanted.update(name_key(n) for n in event.get("artists_not_announced") or [] if n)
        if event.get("fan_language"):
            languages[event["fan_language"]] += 1
        weeks[week_bucket(event.get("days_to_festival"))] += 1

    lines = [f"Events: {len(events)}"]
    lines.append(
        "Calls per tool: " + (", ".join(f"{t} {n}" for t, n in tools.most_common()) or "none")
    )

    lines.append("\nArtists fans asked for (on the lineup):")
    lines += [f"  {n:4}  {name}" for name, n in found.most_common(top)] or ["  none"]

    lines.append("\nArtists fans asked for (not announced yet):")
    lines += [f"  {n:4}  {name}" for name, n in wanted.most_common(top)] or ["  none"]

    lines.append("\nFan languages:")
    lines += [f"  {n:4}  {lang}" for lang, n in languages.most_common()] or ["  none"]

    lines.append("\nCalls by time before the festival:")
    for (_, label), n in sorted(weeks.items()):
        lines.append(f"  {n:4}  {label}")
    if not weeks:
        lines.append("  none")

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("path", nargs="?", type=Path, default=DEFAULT_LOG)
    parser.add_argument("--top", type=int, default=10, help="rows per ranked list")
    args = parser.parse_args()
    print(summarize(load_events(args.path), top=args.top))


if __name__ == "__main__":
    main()

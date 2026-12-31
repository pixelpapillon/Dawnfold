"""Create a fresh, synthetic Dawnfold edition for Windows desktop QA."""

import argparse
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from patchcue.sidebar import DEFAULTS, Newsroom


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="new directory for the isolated database")
    root = parser.parse_args().folder
    root.mkdir()
    (root / "Sample project").mkdir()
    now = int(time.time())
    day = date.today().isoformat()
    headlines = [
        ("world", "Storm barriers open beside the harbor"),
        ("culture", "Glasshouse opens free evening talks"),
        ("science", "An astronomy lab measures a cooling planet"),
        ("society", "Cycle trail follows the city river"),
        ("culture", "The smallest library gets a new reading room"),
        ("science", "An observatory renews its night sky survey"),
    ]
    stories = [
        {
            "id": f"{index:024x}", "title": title,
            "summary": "This synthetic story is provided for layout and local testing only.",
            "url": f"https://example.invalid/news/{index}", "source": "bbc",
            "at": now - index, "topics": [topic], "kind": "article",
            "topic": topic, "reason": "world" if topic == "world" else "edition",
        }
        for index, (topic, title) in enumerate(headlines, 1)
    ]
    room = Newsroom(root / "news.sqlite3")
    room.write(
        articles=stories, prefs=dict(DEFAULTS, sources=["bbc"]), updated=now,
        checked=day, checked_sources=["bbc"],
        cache={"bbc": {"status": "ok", "at": now, "stories": stories}},
        daily_editions=room._edition_update({}, stories, day, now),
    )
    print("Synthetic edition seeded.")


if __name__ == "__main__":
    main()

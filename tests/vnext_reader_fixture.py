"""Run the bundled Dawnfold service with six synthetic stories."""
import json
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from patchcue import model_gateway, reading
from patchcue.sidebar import DEFAULTS, Newsroom, create_server

published = date.today()
day = published.isoformat()
previous_day = (published - timedelta(days=1)).isoformat()
now = int(time.time())
fixtures = [
    ("quanta", "science", "The night sky, mapped in sound",
     "A telescope turns the pulses of distant stars into music.", "follow"),
    ("bbc", "world", "A railway returns to the coast",
     "The morning train links six towns again after the coast reopened. Six trains run daily.", "world"),
    ("global-voices", "society", "The library that lends seeds",
     "Borrow seeds in spring and bring back a handful from your harvest.", "explore"),
    ("dw", "world", "Two cities share a river",
     "A flood warning system gives people on both banks more time.", "world"),
    ("ars", "technology", "A pocket-sized printing press",
     "The new design uses a hand crank to print a page at a time.", "edition"),
    ("smithsonian", "culture", "Inside a floating bookshop",
     "A bookseller takes a canal boat from village to village.", "edition"),
]
stories = [
    {"id": f"{index+1:024x}", "source": source, "topic": topic, "topics": [topic],
         "title": title, "summary": summary, "url": f"https://example.invalid/dawnfold/{index+1}",
         "at": now-300*index, "kind": "article", "reason": reason, "summaryTruncated": False}
    for index, (source, topic, title, summary, reason) in enumerate(fixtures)
]
stories[2]["discovery"] = "outside"
rail = stories[1]
previous = dict(rail, title="Coastal railway remained closed", url="https://example.invalid/dawnfold/rail-earlier",
                summary="The coastal train was suspended between all six towns. No trains ran on weekdays.",
                at=now-86400)
def snapshot(rows, key, observed):
    edition = reading.edition_record(rows, key, observed)
    for story in edition["stories"]:
        story["summaryTruncated"] = False
    return edition


with TemporaryDirectory(prefix="dawnfold-native-") as directory:
    path = Path(directory) / "edition.sqlite3"
    room = Newsroom(path)
    room.write(articles=[previous], observed_at=now-86400)
    sources = [story["source"] for story in stories]
    room.write(
        prefs=dict(DEFAULTS, sources=sources, topics=["science"]),
        checked=day, checked_sources=sources, updated=now,
        articles=stories, observed_at=now,
        cache={story["source"]: {"status":"ok", "at":now, "stories":[story]}
               for story in stories},
        daily_editions={day: snapshot(stories, day, now),
                        previous_day: snapshot([previous], previous_day, now-86400)},
    )

    if len(sys.argv) > 1 and sys.argv[1] == "model":
        def mock_review(request, key):
            assert request.provider == "ollama"
            payload = json.loads(request.data)
            user_data = json.loads(payload["messages"][-1]["content"])
            old, new = user_data["before"], user_data["after"]
            assert " ".join(span["text"] for span in old["spans"]) == previous["summary"]
            assert " ".join(span["text"] for span in new["spans"]) == rail["summary"]
            assert "url" not in old and "url" not in new
            print("PASS mock adapter received only frozen source spans", flush=True)
            return json.dumps({"before": [old["spans"][0]["id"]],
                               "after": [new["spans"][0]["id"]],
                               "hint": "updated"})
        model_gateway.send = mock_review
    with create_server(path, 0, collector=lambda keys: {}, adapters={}) as server:
        print(server.server_port, flush=True)
        server.serve_forever()

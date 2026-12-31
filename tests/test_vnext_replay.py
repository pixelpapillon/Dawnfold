import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from patchcue import library, replay
from patchcue.core import DAY
from patchcue.sidebar import DEFAULTS, NEWS_DB_ID, NEWS_SCHEMA_VERSION

NOW = 1_800_000_000


def article(identifier, title, *, source="quanta", at=NOW - DAY):
    return {
        "id": f"{identifier:024x}",
        "title": title,
        "summary": f"An account from {source} about {title}.",
        "at": at,
        "url": f"https://example.invalid/story/{identifier}",
        "source": source,
        "topics": ["science"],
        "kind": "article",
    }


class VersionReplayTests(unittest.TestCase):
    def test_cutoffs_use_the_latest_version_per_feed_with_publication_gate(self):
        original = article(1, "Bridge closed")
        early = dict(original, observedAt=NOW - 100)
        alternate = dict(original, source="ars", observedAt=NOW - 50)
        replacement = dict(original, title="Bridge opens", observedAt=NOW + 30)
        restored = dict(original, observedAt=NOW + 50)
        publication = dict(article(2, "Moon station", at=NOW + 60), observedAt=NOW)
        checkpoints = [NOW - 101, NOW, NOW + 30, NOW + 50, NOW + 60]

        windows, _latest = replay._version_windows(
            [early, alternate, replacement, restored, publication], checkpoints
        )
        self.assertEqual(windows[NOW - 101], [])
        self.assertEqual([(item["source"], item["title"]) for item in windows[NOW]],
                         [("quanta", "Bridge closed"), ("ars", "Bridge closed")])
        self.assertEqual([item["title"] for item in windows[NOW + 30]],
                         ["Bridge opens", "Bridge closed"])
        self.assertEqual([item["title"] for item in windows[NOW + 50]],
                         ["Bridge closed", "Bridge closed"])
        self.assertEqual([item["title"] for item in windows[NOW + 60]],
                         ["Bridge closed", "Bridge closed", "Moon station"])

    def test_replay_before_an_edit_uses_frozen_article_and_counts_every_seat(self):
        rows = [
            article(index, title, source=source)
            for index, (title, source) in enumerate([
                ("Telescope asteroid survey", "quanta"),
                ("Thermal sensor battery research", "ars"),
                ("Gulls show social learning", "guardian-environment"),
                ("Icelandic volcano field data", "bbc"),
                ("Protein folding benchmark", "ieee"),
                ("Jellyfish ocean migration", "global-voices"),
            ], 1)
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "news.sqlite3"
            with closing(sqlite3.connect(path)) as conn, conn:
                library.initialize(conn)
                conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
                conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
                conn.execute(f"PRAGMA user_version = {NEWS_SCHEMA_VERSION}")
                library.put(conn, rows, observed_at=NOW - 1)

            before = replay.replay(path, now=NOW, observed_only=True)
            with closing(sqlite3.connect(path)) as conn, conn:
                library.put(conn, [
                    dict(rows[0], title="New headline without a matching word"),
                ], observed_at=NOW + 60)
            after = replay.replay(path, now=NOW, observed_only=True)

        self.assertEqual(before, after)
        self.assertEqual(after["observation"]["mode"], "version_observed")
        self.assertEqual(after["profiles"]["science-0"]["keyword_matches"], 1)
        for profile, count in after["exploration"]["edition_roles"].items():
            self.assertEqual(set(count), set(replay.EDITION_ROLES))
            self.assertEqual(sum(count.values()), after["profiles"][profile]["articles"])

    def test_replay_read_article_can_return_as_an_update_and_reprints_stay_out(self):
        initial = dict(
            article(1, "North Quay bridge closed"),
            summary="The North Quay bridge is closed. Councillors expect an inspection next month.",
            summaryTruncated=False,
            observedAt=NOW,
            observationId=1,
        )
        update = dict(
            initial, title="North Quay bridge reopens",
            summary="The North Quay bridge has reopened. Inspectors completed the safety review.",
            observedAt=NOW + DAY,
            observationId=2,
        )
        reprint = dict(
            article(2, "Bridge closing confirmed elsewhere", source="bbc"),
            summary=initial["summary"], observedAt=NOW + DAY, observationId=3,
        )
        checkpoints = [NOW, NOW + DAY]
        windows, _ = replay._version_windows([initial, update, reprint], checkpoints)
        prefs = dict(DEFAULTS, topics=["science"], muted=[], explore=0)
        metrics, _ = replay._simulate_core([], checkpoints, prefs, version_windows=windows)
        self.assertEqual(metrics["articles"], 2)
        self.assertEqual(metrics["first_seen"], 2)
        self.assertEqual(metrics["repeated_unread"], 0)
        self.assertEqual(metrics["selectable_supply"]["window_articles"], 2)

    def test_legacy_archive_keeps_first_observed_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.sqlite3"
            story = article(1, "Telescope crew plans repairs", at=NOW - DAY)
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute(library.ARCHIVE_SQL)
                conn.execute(library.OBSERVATION_SQL)
                conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
                conn.execute("PRAGMA user_version = 2")
                conn.execute("""
                    INSERT INTO news_library(id,title,summary,at,url,source,topics,kind)
                    VALUES(?,?,?,?,?,?,?,?)
                """, (story["id"], story["title"], story["summary"], story["at"], story["url"],
                      story["source"], '["science"]', story["kind"]))
                conn.execute("INSERT INTO news_observation VALUES (?,?)", (story["id"], NOW))
            result = replay.replay(path, now=NOW, observed_only=True)
        self.assertEqual(result["observation"]["mode"], "first_observed")
        self.assertEqual(result["profiles"]["science-0"]["articles"], 1)
        self.assertNotIn("edition_roles", result["exploration"])

    def test_distinguishes_world_role_from_world_topic_filling_a_regular_slot(self):
        rows = [
            {"id": "world", "role": "world", "reason": "follow"},
            {"id": "focus", "role": "focus", "reason": "follow"},
            {"id": "adjacent", "role": "explore", "reason": "explore", "discovery": "adjacent"},
            {"id": "outside", "role": "explore", "reason": "explore", "discovery": "outside"},
            {"id": "general", "role": "regular", "reason": "edition", "topic": "world"},
            {"id": "project", "role": "regular", "reason": "project"},
        ]
        counts = replay._new_exploration()
        replay._record_exploration(counts, rows, set())
        self.assertEqual(
            [counts[name] for name in ("world", "follow", "near", "outside", "general")],
            [1, 1, 1, 1, 2],
        )
        self.assertEqual(counts["roles"], {"world": 1, "focus": 1, "explore": 2, "regular": 2})


if __name__ == "__main__":
    unittest.main()

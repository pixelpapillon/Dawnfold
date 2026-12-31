"""Synthetic tests for conservative local event matching."""

import unittest

from patchcue.event_links import earlier


def item(ident, title, day, at, **extra):
    return {"id": ident, "title": title, "topics": ["world"], "at": at, **extra}


class EventLinks(unittest.TestCase):
    def test_exact_followup_wins_and_returns_full_story(self):
        old = item("old", "Ceasefire talks begin in Oslo", "2026-12-20", 100,
                   summary="Delegates meet", version=1, source="wire")
        current = item("new", "Ceasefire talks reach a new stage in Oslo", "2026-12-22", 200,
                       followup={"id": "old"}, version=2)
        self.assertEqual(earlier(current, [{"day": "2026-12-20", "stories": [old]}],
                                  "2026-12-22"), {**old, "day": "2026-12-20"})

    def test_duplicates_and_copies_are_ignored(self):
        old = item("old", "NASA Artemis launch delayed", "2026-12-20", 100,
                   summary="NASA Artemis mission")
        current = item("new", "NASA Artemis launch delayed", "2026-12-21", 200,
                       summary="NASA Artemis mission")
        self.assertIsNone(earlier(current, {"2026-12-20": [old]}, "2026-12-21"))

    def test_false_positive_needs_specific_anchors(self):
        old = item("old", "Leaders discuss the economy", "2026-12-20", 100)
        current = item("new", "Leaders announce a new plan", "2026-12-21", 200)
        self.assertIsNone(earlier(current, [old], "2026-12-21"))

    def test_conflicting_named_datelines_do_not_link_same_named_bridges(self):
        old = item("old", "Oak River Bridge remains closed | Lakewood", "2026-12-20", 100)
        current = item("new", "Oak River Bridge scheduled to reopen | Fairview", "2026-12-21", 200)
        editions = {"2026-12-20": [old]}
        self.assertIsNone(earlier(current, editions, "2026-12-21"))
        current["title"] = "Oak River Bridge scheduled to reopen | Lakewood"
        self.assertEqual(earlier(current, editions, "2026-12-21")["id"], "old")

    def test_chronology_window_and_versions(self):
        old = item("old", "Mars rover Perseverance finds a crater", "2026-12-01", 100,
                   version=1)
        current = item("new", "Mars rover Perseverance sends crater images", "2026-12-20", 200,
                       version=2)
        self.assertIsNone(earlier(current, [old], "2026-12-20"))
        old["day"] = "2026-12-10"
        self.assertEqual(earlier(current, [old], "2026-12-20")["id"], "old")

    def test_malformed_rows_degrade_and_cjk_matches(self):
        old = item("旧", "台风海燕登陆广州", "2026-12-10", 100,
                   summary="台风海燕带来强风", version=1)
        current = item("新", "台风海燕造成广州停电", "2026-12-11", 200,
                       summary="台风海燕影响广州", version=2)
        editions = [None, {"day": "bad", "stories": [old]}, {"day": "2026-12-10",
                    "stories": ["bad", old]}]
        self.assertEqual(earlier(current, editions, "2026-12-11")["id"], "旧")
        self.assertIsNone(earlier({}, editions, "2026-12-11"))


if __name__ == "__main__":
    unittest.main()

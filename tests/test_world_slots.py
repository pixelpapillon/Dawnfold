"""Focused checks for keyword-only, optional world seats in select_issue()."""

import hashlib
import inspect
import unittest

from patchcue.core import DAY
from patchcue.news import publisher, select_issue

NOW = 1_800_000_000


def story(ident, topic=None, *, at=None, source="bbc", topics=None, title=None, summary=""):
    tags = list(topics) if topics is not None else [topic]
    if title is None:
        token = hashlib.sha256(f"world-slot-{ident}".encode()).hexdigest()[:12]
        title = f"Brief {token}"
    return {
        "id": f"{ident:024x}",
        "title": title,
        "summary": summary,
        "url": f"https://example.com/{ident}",
        "source": source,
        "topics": tags,
        "kind": "article",
        "at": NOW - ident if at is None else at,
    }


def prefs(**changes):
    return {"topics": [], "muted": [], "explore": 0, **changes}


def reasons(issue):
    return [item["reason"] for item in issue]


class WorldSlots(unittest.TestCase):
    def test_signature_is_keyword_only_and_default_matches_world_slots_zero(self):
        parameter = inspect.signature(select_issue).parameters["world_slots"]
        self.assertIs(parameter.kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertEqual(parameter.default, 0)

        stories = [story(n, "science", at=NOW - n * 60, source="quanta") for n in range(1, 6)]
        stories += [
            story(10, "world", at=NOW - 30, source="bbc"),
            story(11, "technology", at=NOW - 40, source="ars"),
            story(12, "culture", at=NOW - 50, source="smithsonian"),
        ]
        settings = prefs(topics=["science"], explore=2)
        legacy = select_issue(stories, settings, set(), NOW)
        explicit = select_issue(stories, settings, set(), NOW, world_slots=0)
        self.assertEqual(legacy, explicit)
        self.assertEqual(sum(item["reason"] == "explore" for item in legacy), 2)
        self.assertNotIn("world", {item["reason"] for item in legacy})
        with self.assertRaises(TypeError):
            select_issue(stories, settings, set(), NOW, None, (), (), 2)

    def test_initial_edition_reserves_discovery_without_any_interest_history(self):
        candidates = [
            story(1, "world", source="bbc"), story(2, "world", source="dw"),
            story(3, "science"), story(4, "technology"),
            story(5, "culture"), story(6, "climate"), story(7, "society"),
        ]
        for level in (0, 1, 2, 3):
            issue = select_issue(candidates, prefs(explore=level), set(), NOW, world_slots=2)
            self.assertEqual(len(issue), 6)
            self.assertEqual(reasons(issue).count("world"), 2)
            self.assertEqual(reasons(issue).count("explore"), level)
            self.assertEqual(len({s["id"] for s in issue}), 6)

    def test_two_world_seats_prefer_recent_distinct_publishers(self):
        stories = [story(n, "science", at=NOW - n, source="quanta") for n in range(1, 9)]
        stories += [
            story(101, "world", at=NOW - 100, source="bbc"),
            story(102, "world", at=NOW - 110, source="bbc-business"),
            story(103, "world", at=NOW - 120, source="dw"),
            story(104, "world", at=NOW - 130, source="global-voices"),
        ]
        issue = select_issue(
            stories, prefs(topics=["science"]), set(), NOW, world_slots=2,
        )
        worlds = [item for item in issue if item["reason"] == "world"]
        self.assertEqual(len(issue), 6)
        self.assertEqual(len({item["id"] for item in issue}), 6)
        self.assertEqual([item["id"] for item in worlds], [story(101)["id"], story(103)["id"]])
        self.assertEqual({publisher(item) for item in worlds}, {"BBC News", "DW"})
        self.assertTrue(all(item["topic"] == "world" for item in worlds))
        self.assertTrue(all(
            "discovery" not in item and "via" not in item for item in worlds
        ))
        self.assertEqual(reasons(issue).count("follow"), 4)

    def test_artificial_all_tech_signals_keep_an_explicit_follow(self):
        stories = [
            story(n, "technology", at=NOW - n, source="ars" if n % 2 else "ieee")
            for n in range(1, 12)
        ]
        stories += [
            story(100 + n, "world", at=NOW - 50 - n * 10,
                  source=("bbc", "dw", "global-voices")[n % 3])
            for n in range(1, 7)
        ]
        for level in range(4):
            with self.subTest(explore=level):
                issue = select_issue(
                    stories, prefs(topics=["technology"], explore=level), set(), NOW,
                    world_slots=2,
                )
                self.assertEqual(len(issue), 6)
                self.assertEqual(len({item["id"] for item in issue}), 6)
                self.assertEqual(reasons(issue).count("world"), 2)
                self.assertEqual(reasons(issue).count("explore"), 0)
                follows = [item for item in issue if item["reason"] == "follow"]
                self.assertEqual(len(follows), 4)
                self.assertTrue(all(item["topic"] == "technology" for item in follows))

    def test_exploration_budget_zero_to_three_is_preserved(self):
        stories = [story(n, "science", at=NOW - n, source="quanta") for n in range(1, 9)]
        stories += [story(20 + n, "technology", at=NOW - 100 - n, source="ars")
                    for n in range(1, 5)]
        stories += [story(40 + n, "culture", at=NOW - 200 - n, source="smithsonian")
                    for n in range(1, 3)]
        sources = ("bbc", "dw", "global-voices")
        stories += [story(100 + n, "world", at=NOW - 300 - n * 10, source=sources[(n - 1) % 3])
                    for n in range(1, 6)]

        for level in range(4):
            with self.subTest(explore=level):
                issue = select_issue(
                    stories, prefs(topics=["science"], explore=level), set(), NOW,
                    world_slots=2,
                )
                self.assertEqual(len(issue), 6)
                self.assertEqual(len({item["id"] for item in issue}), 6)
                self.assertEqual(reasons(issue).count("world"), 2)
                self.assertEqual(reasons(issue).count("explore"), level)
                self.assertEqual(reasons(issue).count("follow"), 4 - level)
                explorations = [item for item in issue if item["reason"] == "explore"]
                self.assertTrue(all(item["discovery"] in {"adjacent", "outside"}
                                    for item in explorations))
                self.assertTrue(all("world" not in item["topics"] for item in explorations))
                for position in (2, 4, 5)[:level]:
                    self.assertEqual(issue[position]["reason"], "explore")

    def test_mixed_discovery_does_not_turn_extra_world_stories_into_discovery(self):
        sources = ("bbc", "dw", "global-voices")
        stories = [story(1, "science", at=NOW - 1, source="quanta"),
                   story(2, "science", at=NOW - 2, source="quanta"),
                   story(10, "technology", at=NOW - 50, source="ars"),
                   story(11, "culture", at=NOW - 60, source="smithsonian")]
        stories += [story(100 + n, "world", at=NOW - 70 - n, source=sources[n % 3])
                    for n in range(1, 5)]
        issue = select_issue(
            stories, prefs(topics=["science"], explore=2), set(), NOW, world_slots=2,
        )
        self.assertEqual(len(issue), 6)
        self.assertEqual(reasons(issue).count("world"), 2)
        self.assertEqual(reasons(issue).count("explore"), 2)
        self.assertEqual(reasons(issue).count("follow"), 2)
        self.assertEqual(
            {item["topic"] for item in issue if item["reason"] == "explore"},
            {"technology", "culture"},
        )
        self.assertTrue(all(
            "discovery" not in item and "via" not in item
            for item in issue if item["reason"] == "world"
        ))

        only_extra_world = [
            story(1, "science", at=NOW - 1, source="quanta"),
            story(2, "science", at=NOW - 2, source="quanta"),
            *[story(100 + n, "world", at=NOW - 50 - n, source=sources[n % 3])
              for n in range(1, 5)],
        ]
        fallback = select_issue(
            only_extra_world, prefs(topics=["science"], explore=2), set(), NOW,
            world_slots=2,
        )
        self.assertEqual(len(fallback), 6)
        self.assertEqual(reasons(fallback).count("world"), 2)
        self.assertEqual(reasons(fallback).count("explore"), 0)
        self.assertEqual(reasons(fallback).count("edition"), 2)
        self.assertTrue(all("discovery" not in item and "via" not in item
                            for item in fallback))

    def test_all_muted_world_gracefully_uses_non_world_supply(self):
        stories = [story(n, "science", at=NOW - n, source="quanta") for n in range(1, 9)]
        stories += [story(100 + n, "world", at=NOW - 50 - n, source="bbc")
                    for n in range(1, 4)]
        stories.append(story(110, topics=["world", "science"], at=NOW - 40, source="dw"))
        issue = select_issue(
            stories, prefs(topics=["science"], muted=["world"], explore=1), set(), NOW,
            world_slots=2,
        )
        self.assertEqual(len(issue), 6)
        self.assertTrue(all("world" not in item["topics"] for item in issue))
        self.assertTrue(all(item["reason"] == "follow" for item in issue))
        self.assertEqual(select_issue(
            [story(200 + n, "world") for n in range(1, 5)],
            prefs(topics=["science"], muted=["world"]), set(), NOW, world_slots=2,
        ), [])

    def test_multi_topic_world_story_is_not_duplicated_or_mislabeled(self):
        stories = [
            story(1, topics=["world", "science"], at=NOW - 10, source="bbc"),
            story(2, "world", at=NOW - 20, source="dw"),
            story(3, "science", at=NOW - 30, source="quanta"),
            story(4, "science", at=NOW - 40, source="quanta"),
            story(5, "science", at=NOW - 50, source="quanta"),
            story(6, "science", at=NOW - 60, source="quanta"),
        ]
        issue = select_issue(
            stories, prefs(topics=["science"]), set(), NOW, world_slots=2,
        )
        worlds = [item for item in issue if item["reason"] == "world"]
        self.assertEqual(len(issue), 6)
        self.assertEqual({item["id"] for item in worlds},
                         {story(1)["id"], story(2)["id"]})
        self.assertEqual(sum(item["id"] == story(1)["id"] for item in issue), 1)
        self.assertEqual(next(item for item in worlds
                              if item["id"] == story(1)["id"])["topic"], "world")
        self.assertEqual([item["id"] for item in issue if item["reason"] == "follow"][0],
                         story(3)["id"])

        interest_first = [
            story(1, topics=["world", "science"], at=NOW - 10, source="bbc"),
            story(2, "world", at=NOW - 20, source="dw"),
            story(3, "world", at=NOW - 30, source="global-voices"),
            *[story(n, "science", at=NOW - 10 - n, source="quanta") for n in range(4, 10)],
        ]
        issue = select_issue(
            interest_first, prefs(topics=["science"]), set(), NOW, world_slots=2,
        )
        selected = [item for item in issue if item["id"] == story(1)["id"]]
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["reason"], "follow")
        self.assertEqual(selected[0]["topic"], "science")
        self.assertEqual(
            {item["id"] for item in issue if item["reason"] == "world"},
            {story(2)["id"], story(3)["id"]},
        )
        self.assertEqual(len({item["id"] for item in issue}), 6)

    def test_reduced_secondary_topic_is_penalized_for_world_picks(self):
        stories = [story(n, "science", at=NOW - n, source="quanta") for n in range(1, 7)]
        stories += [
            story(101, topics=["world", "economy"], at=NOW - 10, source="bbc"),
            story(102, "world", at=NOW - 1000, source="bbc"),
            story(103, "world", at=NOW - 1100, source="dw"),
            story(104, "world", at=NOW - 1200, source="global-voices"),
        ]
        issue = select_issue(
            stories, prefs(topics=["science"]), set(), NOW,
            less={"economy": NOW + DAY}, world_slots=2,
        )
        self.assertEqual(len(issue), 6)
        self.assertNotIn(story(101)["id"], {item["id"] for item in issue})
        self.assertEqual(
            [item["id"] for item in issue if item["reason"] == "world"],
            [story(102)["id"], story(103)["id"]],
        )

    def test_related_world_coverage_is_one_seat_and_filters_are_honored(self):
        base = "Coastal summit reaches rare maritime accord"
        stories = [story(n, "science", at=NOW - n, source="quanta") for n in range(1, 8)]
        stories += [
            story(201, "world", at=NOW - 100, source="bbc", title=base),
            story(202, "world", at=NOW - 110, source="dw", title=base + " today"),
            story(203, "world", at=NOW - 120, source="global-voices"),
        ]
        issue = select_issue(
            stories, prefs(topics=["science"]), set(), NOW, world_slots=2,
        )
        worlds = [item for item in issue if item["reason"] == "world"]
        self.assertEqual(len(issue), 6)
        self.assertEqual(len({item["id"] for item in issue}), 6)
        self.assertEqual({item["id"] for item in worlds},
                         {story(201)["id"], story(203)["id"]})
        self.assertNotIn(story(202)["id"], {item["id"] for item in issue})
        self.assertEqual([entry["source"] for entry in worlds[0]["coverage"]], ["dw"])

        candidates = [story(n, "science", at=NOW - n, source="quanta") for n in range(1, 9)]
        candidates += [
            story(301, "world", at=NOW - 100, source="bbc"),
            story(302, "world", at=NOW - 110, source="dw"),
            story(303, "world", at=NOW - 120, source="global-voices"),
            story(304, topics=["world", "culture"], at=NOW - 90, source="bbc"),
            story(305, "world", at=NOW - 8 * DAY, source="dw"),
            story(306, "world", at=NOW + 301, source="global-voices"),
            story(307, "world", at=NOW - 130, source="global-voices"),
        ]
        issue = select_issue(
            candidates, prefs(topics=["science"], muted=["culture"]),
            {story(302)["id"]}, NOW, previously_read={story(303)["id"]}, world_slots=2,
        )
        world_ids = {item["id"] for item in issue if item["reason"] == "world"}
        self.assertEqual(world_ids, {story(301)["id"], story(307)["id"]})
        self.assertEqual(len(issue), 6)
        self.assertEqual(len({item["id"] for item in issue}), 6)
        for excluded in (302, 303, 304, 305, 306):
            self.assertNotIn(story(excluded)["id"], {item["id"] for item in issue})

    def test_zero_source_and_sparse_fallback_fill_only_available_seats(self):
        self.assertEqual(select_issue([], prefs(topics=["science"]), set(), NOW,
                                      world_slots=2), [])

        non_world = [story(n, "science", at=NOW - n, source="quanta")
                     for n in range(1, 9)]
        issue = select_issue(
            non_world, prefs(topics=["science"], explore=1), set(), NOW, world_slots=2,
        )
        self.assertEqual(len(issue), 6)
        self.assertEqual(reasons(issue), ["follow"] * 6)

        sparse = [
            story(1, "world", at=NOW - 10, source="bbc"),
            story(2, "science", at=NOW - 20, source="quanta"),
            story(3, "technology", at=NOW - 30, source="ars"),
        ]
        issue = select_issue(
            sparse, prefs(topics=["science"], explore=3), set(), NOW, world_slots=2,
        )
        self.assertEqual([item["id"] for item in issue],
                         [story(2)["id"], story(1)["id"], story(3)["id"]])
        self.assertEqual(reasons(issue), ["follow", "world", "explore"])

        worlds_only = [
            story(10 + n, "world", at=NOW - 10 - n,
                  source=("bbc", "dw", "global-voices")[n % 3])
            for n in range(5)
        ]
        fallback = select_issue(
            worlds_only, prefs(topics=["science"], explore=2), set(), NOW, world_slots=2,
        )
        self.assertEqual(len(fallback), 5)
        self.assertEqual(reasons(fallback).count("world"), 2)
        self.assertEqual(reasons(fallback).count("edition"), 3)
        self.assertEqual(reasons(fallback).count("explore"), 0)
        self.assertTrue(all("discovery" not in item and "via" not in item
                            for item in fallback))

    def test_world_keyword_stays_keyword_and_one_world_slot_is_optional(self):
        stories = [
            story(1, "world", at=NOW - 10, source="bbc",
                  title="Harbor accord signed", summary=""),
            story(2, "world", at=NOW - 20, source="dw"),
            story(3, "world", at=NOW - 30, source="global-voices"),
            story(4, "culture", at=NOW - 40, source="smithsonian"),
            story(5, "technology", at=NOW - 50, source="ars"),
            story(6, "science", at=NOW - 60, source="quanta"),
            story(7, "society", at=NOW - 70, source="guardian-society"),
            story(8, "climate", at=NOW - 80, source="guardian-environment"),
        ]
        issue = select_issue(
            stories, prefs(keywords=["Harbor"]), set(), NOW, world_slots=2,
        )
        self.assertEqual(issue[0]["id"], story(1)["id"])
        self.assertEqual(issue[0]["reason"], "keyword")
        self.assertEqual(issue[0]["keyword"], "Harbor")
        self.assertEqual(issue[0]["topic"], "world")
        self.assertEqual([item["id"] for item in issue if item["reason"] == "world"],
                         [story(2)["id"], story(3)["id"]])
        self.assertTrue(all("discovery" not in item for item in issue))
        self.assertEqual(len({item["id"] for item in issue}), 6)

        one = select_issue(
            [story(n, "science", at=NOW - n, source="quanta") for n in range(1, 9)]
            + [story(101, "world", at=NOW - 90, source="bbc")],
            prefs(topics=["science"]), set(), NOW, world_slots=1,
        )
        self.assertEqual(reasons(one).count("world"), 1)
        self.assertEqual(len(one), 6)


if __name__ == "__main__":
    unittest.main()

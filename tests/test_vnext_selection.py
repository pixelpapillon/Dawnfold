"""Focused synthetic checks for the opt-in vNext selection and reader profile."""

import json
import math
import random
import time
import unittest

from patchcue import reading
from patchcue.core import DAY
from patchcue.news import FEEDS, select_issue
from patchcue.reading import (
    edition_record,
    feedback_affinity,
    personalization,
    record_feedback,
)
from patchcue.selection import ISSUE_SIZE, ROLES, group_stories, plan_issue

NOW = 1_800_000_000


def story(number, topic="science", *, title=None, summary="", at=None,
          source="quanta", topics=None, url=None, **extra):
    return {
        "id": f"{number:024x}",
        "title": title or f"Distinct {topic} report number {number} in Harbor",
        "summary": summary,
        "url": url or f"https://example.invalid/{number}",
        "source": source,
        "topics": list(topics or [topic]),
        "kind": "article",
        "at": NOW - number * 60 if at is None else at,
        **extra,
    }


def prefs(**changes):
    return {
        "topics": [],
        "muted": [],
        "keywords": [],
        "explore": 0,
        **changes,
    }


class GroupingDeterminismAndChangeTests(unittest.TestCase):
    def test_grouping_is_order_independent_and_keeps_newest_primary(self):
        base = "Coastal telescope captures rare comet passage"
        stories = [
            story(1, title=base, source="quanta", at=NOW - 30),
            story(2, title=base + " over northern islands", source="smithsonian",
                  at=NOW - 60),
            story(3, title=base + " tonight", source="bbc", at=NOW - 90),
            story(4, title="Museum restores ancient bronze gallery", source="dw",
                  at=NOW - 200),
        ]
        expected = group_stories(stories)
        self.assertEqual(expected[0]["id"], story(1)["id"])
        self.assertEqual([row["source"] for row in expected[0]["coverage"]],
                         ["smithsonian", "bbc"])
        shuffled = list(stories)
        random.Random(17).shuffle(shuffled)
        self.assertEqual(group_stories(shuffled), expected)
        self.assertEqual(group_stories(list(reversed(stories))), expected)
        self.assertEqual(group_stories(shuffled + [dict(stories[0])]), expected)

    def test_contained_title_is_found_whichever_report_is_newer(self):
        short = "River crossing returns"
        long = "Update after months of inspections and community hearings: river crossing returns"
        for primary, secondary in ((short, long), (long, short)):
            with self.subTest(primary=primary):
                grouped = group_stories([
                    story(1, title=primary, source="bbc", at=NOW - 30),
                    story(2, title=secondary, source="dw", at=NOW - 60),
                ])
                self.assertEqual(len(grouped), 1)
                self.assertEqual(grouped[0]["title"], primary)
                self.assertEqual(grouped[0]["coverage"][0]["title"], secondary)

    def test_meaningful_changes_entities_and_versions_stay_separate(self):
        cases = [
            ("Harbor bridge closes after coastal storm",
             "Harbor bridge reopens after coastal storm"),
            ("Regional tram line 4 closes for repairs",
             "Regional tram line 6 closes for repairs"),
            ("Quake damages Port Amber homes",
             "Quake damages City Finch homes"),
            ("Compiler version 4.1.2 ships parser update",
             "Compiler version 4.1.3 ships parser update"),
        ]
        for left_title, right_title in cases:
            with self.subTest(left=left_title, right=right_title):
                rows = [
                    story(1, "society", title=left_title, at=NOW - 30, source="bbc"),
                    story(2, "society", title=right_title, at=NOW - 60, source="dw"),
                ]
                self.assertEqual(len(group_stories(rows)), 2)
    def test_output_order_and_compatibility_corpus_groups_deterministically(self):
        base = "Coastal telescope captures rare comet passage"
        rows = [
            story(1, "science", title=base, source="quanta", at=NOW - 30),
            story(2, "science", title=base + " over northern islands",
                  source="smithsonian", at=NOW - 40),
            story(3, "science", title=base + " tonight", source="dw",
                  at=NOW - 50),
            story(4, "science", title="Museum restores ancient bronze gallery",
                  source="bbc", at=NOW - 60),
            # Same timestamp: the shorter ID is the deterministic primary.
            story(6, "culture", title="Orchestra announces winter concert season",
                  source="quanta", at=NOW - 70),
            story(5, "culture", title="Orchestra announces winter concert season",
                  source="dw", at=NOW - 70),
        ]
        expected = group_stories(rows)
        self.assertEqual(
            [row["id"] for row in expected],
            [story(1, "science")["id"], story(4, "science")["id"],
             story(5, "culture")["id"]],
        )
        self.assertEqual(
            [entry["source"] for entry in expected[0]["coverage"]],
            ["smithsonian", "dw"],
        )
        shuffled = list(rows)
        random.Random(43).shuffle(shuffled)
        self.assertEqual(group_stories(shuffled), expected)
        # The compatibility corpus keeps distinct numbers and change state apart.
        self.assertEqual(len(group_stories([
            story(10, "society", title="Harbor bridge closes after coastal storm"),
            story(11, "society", title="Harbor bridge reopens after coastal storm"),
            story(12, "society", title="Regional tram line 4 closes for repairs"),
            story(13, "society", title="Regional tram line 6 closes for repairs"),
        ])), 4)
    def test_same_summary_folds_only_with_enough_evidence(self):
        shared = "Observers confirmed the comet crossed the northern sky late Tuesday."
        rows = [
            story(1, "science", title="Coastal telescope captures rare comet passage",
                  summary=shared, at=NOW - 30, source="quanta"),
            story(2, "science", title="Astronomers record uncommon comet flyby",
                  summary=shared, at=NOW - 60, source="smithsonian"),
        ]
        grouped = group_stories(rows)
        self.assertEqual(len(grouped), 1)
        self.assertEqual(grouped[0]["id"], story(1)["id"])
        self.assertEqual(len(grouped[0]["coverage"]), 1)
        short = [
            story(3, "science", title="Coastal telescope captures rare comet passage",
                  summary="Comet seen.", at=NOW - 30, source="quanta"),
            story(4, "science", title="Astronomers record uncommon comet flyby",
                  summary="Comet seen.", at=NOW - 60, source="smithsonian"),
        ]
        self.assertEqual(len(group_stories(short)), 2)
        conflict = [
            story(5, "science", title="Harbor bridge closes after storm",
                  summary=shared, at=NOW - 30, source="quanta"),
            story(6, "science", title="Harbor bridge reopens after storm",
                  summary=shared, at=NOW - 60, source="smithsonian"),
        ]
        self.assertEqual(len(group_stories(conflict)), 2)


class PlanWorldAndExplorationTests(unittest.TestCase):
    def test_plan_is_deterministic_over_shuffled_and_duplicate_inputs(self):
        stories = [story(n, "science", at=NOW - n, source="quanta")
                   for n in range(1, 9)]
        stories += [story(n, "world", at=NOW - 100 - n, source=source)
                    for n, source in ((20, "bbc"), (21, "dw"))]
        stories += [story(30, "technology", source="ars"),
                    story(31, "culture", source="smithsonian")]
        config = prefs(topics=["science"], explore=2)
        baseline = plan_issue(stories, config, set(), NOW)
        self.assertEqual(len(baseline), ISSUE_SIZE)
        self.assertEqual(len({row["id"] for row in baseline}), ISSUE_SIZE)
        self.assertTrue(all(row["role"] in ROLES for row in baseline))
        shuffled = list(stories)
        random.Random(9).shuffle(shuffled)
        shuffled.append(dict(stories[0]))
        self.assertEqual(plan_issue(shuffled, config, set(), NOW), baseline)

    def test_world_match_prefers_feasible_distinct_publishers_and_falls_back(self):
        followers = [story(n, "science", at=NOW - n, source="quanta")
                     for n in range(1, 7)]
        worlds = [
            story(101, "world", at=NOW - 110, source="bbc"),
            story(102, "world", at=NOW - 120, source="bbc-business"),
            story(103, "world", at=NOW - 130, source="dw"),
            story(104, "world", at=NOW - 140, source="global-voices"),
        ]
        config = prefs(topics=["science"], explore=0)
        issue = plan_issue(followers + worlds, config, set(), NOW, feeds=FEEDS)
        chosen_worlds = [row for row in issue if row["role"] == "world"]
        self.assertEqual([row["id"] for row in chosen_worlds],
                         [story(101, "world")["id"], story(103, "world")["id"]])
        # Without feed metadata the built-in public brands still separate BBC
        # business from BBC News.
        default_issue = plan_issue(followers + worlds, config, set(), NOW)
        self.assertEqual(
            {row["source"] for row in default_issue if row["role"] == "world"},
            {"bbc", "dw"},
        )
        same_publisher = [
            story(201, "world", at=NOW - 100, source="bbc"),
            story(202, "world", at=NOW - 110, source="bbc-business"),
        ]
        fallback = plan_issue(followers + same_publisher, config, set(), NOW,
                              feeds=FEEDS)
        self.assertEqual(len([row for row in fallback if row["role"] == "world"]), 2)
        clamped = plan_issue(followers + worlds, config, set(), NOW,
                             feeds=FEEDS, world_slots=9)
        self.assertEqual(len([row for row in clamped if row["role"] == "world"]), 2)
        none = plan_issue(followers + worlds, config, set(), NOW,
                          feeds=FEEDS, world_slots=0)
        self.assertFalse(any(row["role"] == "world" for row in none))

    def test_exploration_prefers_one_near_and_second_outside(self):
        stories = [story(n, "science", at=NOW - n, source="quanta")
                   for n in range(1, 8)]
        stories += [
            story(20, "technology", at=NOW - 20, source="ars"),
            story(21, "technology", at=NOW - 21, source="ars"),
            story(30, "culture", at=NOW - 30, source="smithsonian"),
            story(40, "world", at=NOW - 40, source="bbc"),
            story(41, "world", at=NOW - 41, source="dw"),
        ]
        for level in (1, 2, 3):
            with self.subTest(level=level):
                issue = plan_issue(
                    stories, prefs(topics=["science"], explore=level), set(), NOW,
                )
                explored = [row for row in issue if row["role"] == "explore"]
                self.assertEqual(len(explored), level)
                self.assertTrue(all(row["reason"] == "explore" for row in explored))
                self.assertEqual(explored[0]["discovery"], "adjacent")
                self.assertEqual(explored[0]["via"], "science")
                if level >= 2:
                    self.assertEqual(explored[1]["discovery"], "outside")
                    self.assertNotIn("via", explored[1])
        off = plan_issue(stories, prefs(topics=["science"], explore=0), set(), NOW)
        self.assertFalse(any(row["role"] == "explore" for row in off))
        self.assertFalse(any(row["reason"] == "explore" for row in off))

    def test_off_strict_and_opt_in_general_fill_has_no_exploration_labels(self):
        stories = [
            story(1, "science"), story(2, "science"),
            story(3, "culture", source="smithsonian"),
            story(4, "technology", source="ars"),
            story(5, "world", source="dw"), story(6, "world", source="bbc"),
        ]
        strict = plan_issue(stories, prefs(topics=["science"]), set(), NOW)
        self.assertEqual({row["reason"] for row in strict}, {"follow", "world"})
        self.assertEqual(len(strict), 4)
        filled = plan_issue(
            stories, prefs(topics=["science"], generalFill=True), set(), NOW,
        )
        self.assertEqual(len(filled), ISSUE_SIZE)
        regular = [row for row in filled if row["role"] == "regular"]
        self.assertEqual(len(regular), 2)
        self.assertTrue(all(row["reason"] == "edition" for row in regular))
        self.assertFalse(any(row["role"] == "explore" for row in filled))
        self.assertFalse(any(row["reason"] == "explore" for row in filled))
        self.assertTrue(all("discovery" not in row and "via" not in row
                            for row in regular))

    def test_plan_preserves_followups_and_suppresses_old_event_beats(self):
        base_title = "Harbor authority approves revised ferry schedule"
        stories = [
            story(1, "science", at=NOW - 10),
            story(2, "science", at=NOW - 20),
            story(3, "science", at=NOW - 30),
            story(4, "science", at=NOW - 40),
            story(5, "science", at=NOW - 50),
            story(6, "science", at=NOW - 60),
            story(50, "culture", title=base_title, at=NOW - 100),
            story(51, "culture", title=base_title, at=NOW - 5 * DAY, source="dw"),
        ]
        followups = {story(50, "culture")["id"]: {
            "id": "seed", "title": "Earlier ferry report", "url": "https://example.invalid/seed",
        }}
        issue = plan_issue(
            stories, prefs(topics=["science"]), set(), NOW,
            followups=followups,
        )
        ids = [row["id"] for row in issue]
        self.assertIn(story(50, "culture")["id"], ids)
        self.assertNotIn(story(51, "culture")["id"], ids)
        follow_item = next(row for row in issue if row["id"] == story(50, "culture")["id"])
        self.assertEqual(follow_item["followup"], followups[story(50, "culture")["id"]])

    def test_dual_world_focus_feasibility_keeps_world_floor_focus_and_diversity(self):
        stories = [
            story(1, "science", topics=["world", "science"], source="bbc",
                  at=NOW - 10),
            story(2, "world", source="bbc-business", at=NOW - 20),
            story(3, "world", source="dw", at=NOW - 30),
            story(4, "science", source="quanta", at=NOW - 40),
            story(5, "technology", source="ars", at=NOW - 50),
            story(6, "culture", source="smithsonian", at=NOW - 60),
        ]
        config = prefs(topics=["science"], explore=2)
        issue = plan_issue(stories, config, set(), NOW)
        worlds = [row for row in issue if row["role"] == "world"]
        self.assertEqual(len(worlds), 2)
        self.assertEqual(
            {row["id"] for row in worlds},
            {story(1, "science")["id"], story(3, "world")["id"]},
        )
        self.assertEqual({row["source"] for row in worlds}, {"bbc", "dw"})
        self.assertGreaterEqual(sum(row["role"] == "focus" for row in issue), 1)
        self.assertEqual(sum(row["role"] == "explore" for row in issue), 2)
        shuffled = list(stories)
        random.Random(31).shuffle(shuffled)
        self.assertEqual(plan_issue(shuffled, config, set(), NOW), issue)

        keyword_stories = [
            story(11, "science", topics=["world", "science"], source="bbc",
                  title="Quantum computing milestone announced", at=NOW - 10),
            story(12, "world", source="dw", at=NOW - 20),
            story(13, "science", source="quanta", at=NOW - 30),
            story(14, "technology", source="ars", at=NOW - 40),
        ]
        keyword_config = prefs(topics=["science"], keywords=["Quantum"], explore=1)
        keyword_issue = plan_issue(keyword_stories, keyword_config, set(), NOW)
        self.assertEqual(
            {row["id"] for row in keyword_issue if row["role"] == "world"},
            {story(11, "science")["id"], story(12, "world")["id"]},
        )
        self.assertTrue(any(row["role"] == "focus" for row in keyword_issue))
        self.assertEqual(sum(row["role"] == "explore" for row in keyword_issue), 1)

    def test_scarce_focus_and_followup_guards_remain_intact(self):
        sole = [
            story(1, "science", topics=["world", "science"], source="bbc",
                  at=NOW - 10),
            story(2, "world", source="dw", at=NOW - 20),
        ]
        issue = plan_issue(sole, prefs(topics=["science"]), set(), NOW)
        self.assertEqual(sum(row["role"] == "world" for row in issue), 1)
        focus = [row for row in issue if row["role"] == "focus"]
        self.assertEqual(len(focus), 1)
        self.assertEqual(focus[0]["id"], story(1, "science")["id"])

        followup = {"seed": {"id": "seed", "title": "Earlier",
                             "url": "https://example.invalid/seed"}}
        guarded = plan_issue(
            sole, prefs(topics=["science"]), set(), NOW,
            followups={story(1, "science")["id"]: followup},
        )
        kept = next(row for row in guarded if row["id"] == story(1, "science")["id"])
        self.assertEqual((kept["role"], kept["reason"]), ("focus", "follow"))
        self.assertEqual(kept["followup"], followup)

    def test_supply_filters_repeated_and_duplicate_excluded_events(self):
        title = "Coastal telescope captures rare comet passage"
        stories = [
            story(1, "science", at=NOW - 10),
            story(2, "science", at=NOW - 20),
            story(3, "science", at=NOW - 30),
            story(4, "science", at=NOW - 40),
            story(5, "science", at=NOW - 50),
            story(6, "science", at=NOW - 60),
            story(90, "science", title=title, source="bbc", at=NOW - 70),
            story(91, "science", title=title, source="dw", at=NOW - 80),
            story(92, "science", source="ars", at=NOW - 90),
        ]
        hidden = {story(90, "science")["id"]}
        repeated = {story(92, "science")["id"]}
        issue = plan_issue(
            stories, prefs(topics=["science"]), hidden, NOW, repeated=repeated,
        )
        ids = {row["id"] for row in issue}
        self.assertNotIn(story(90, "science")["id"], ids)
        self.assertNotIn(story(91, "science")["id"], ids)
        self.assertNotIn(story(92, "science")["id"], ids)
        read = plan_issue(stories, prefs(topics=["science"]), set(), NOW,
                          previously_read={story(1, "science")["id"]})
        self.assertNotIn(story(1, "science")["id"], {row["id"] for row in read})
        muted = plan_issue(stories, prefs(topics=["science"], muted=["science"]),
                           set(), NOW)
        self.assertEqual(muted, [])


class PlanRolesProjectAndSnapshotTests(unittest.TestCase):
    def test_roles_are_independent_of_reason_and_snapshot_keeps_generic_reason(self):
        stories = [
            story(1, "science", at=NOW - 10),
            story(2, "science", at=NOW - 20),
            story(3, "world", at=NOW - 30, source="bbc"),
            story(4, "world", at=NOW - 40, source="dw"),
            story(5, "technology", at=NOW - 50, source="ars"),
            story(6, "culture", at=NOW - 60, source="smithsonian"),
            story(7, "culture", at=NOW - 70, source="global-voices"),
        ]
        issue = plan_issue(
            stories, prefs(topics=["science"], explore=1), set(), NOW,
            affinity={"topics": {"culture": 0.8}, "terms": {"museum": 0.5}},
        )
        roles = {row["role"] for row in issue}
        self.assertTrue(roles <= set(ROLES))
        self.assertTrue({"world", "focus", "explore", "regular"} & roles)
        snapshot = edition_record(issue, "2027-01-15", NOW)
        self.assertTrue(all(row.get("reason") in reading._REASONS
                            for row in snapshot["stories"]))
        self.assertTrue(all(row.get("role") in ROLES
                            for row in snapshot["stories"] if "role" in row))

    def _project_baseline(self, **extra):
        stories = [
            story(1, "science", at=NOW - 10),
            story(2, "science", at=NOW - 20),
            story(3, "culture", source="smithsonian", at=NOW - 30),
            story(4, "culture", source="global-voices", at=NOW - 40),
            story(5, "culture", source="bbc", at=NOW - 50),
            story(6, "world", source="dw", at=NOW - 60),
            story(7, "world", source="bbc", at=NOW - 70),
        ]
        return stories, prefs(topics=["science"], generalFill=True, **extra)

    def test_one_project_slot_replaces_only_unprotected_and_snapshots_generic(self):
        stories, config = self._project_baseline()
        baseline = plan_issue(stories, config, set(), NOW)
        self.assertEqual(len(baseline), ISSUE_SIZE)
        baseline_ids = {row["id"] for row in baseline}
        protected = {row["id"] for row in baseline
                     if row["role"] in {"world", "explore"}
                     or row["reason"] in {"follow", "keyword"}}
        unselected = next(row for row in stories if row["id"] not in baseline_ids
                          and row["topics"] == ["culture"])
        matches = {
            story(1, "science")["id"]: {
                "label": "Atlas", "projectId": "project-1",
                "term": "ferry", "weight": 0.4,
            },
            unselected["id"]: {
                "label": "Atlas", "projectId": "project-1",
                "term": "museum", "weight": 0.9,
            },
        }
        result = plan_issue(stories, config, set(), NOW, project_matches=matches)
        result_ids = {row["id"] for row in result}
        self.assertEqual(len(result), len(baseline))
        self.assertEqual(len(result_ids), len(result))
        self.assertEqual(len(result_ids - baseline_ids), 1)
        self.assertEqual(len(baseline_ids - result_ids), 1)
        self.assertTrue(protected <= result_ids)
        self.assertIn(unselected["id"], result_ids)
        added = next(row for row in result if row["id"] == unselected["id"])
        self.assertEqual((added["reason"], added["role"]), ("project", "regular"))
        self.assertEqual(added["project"], "Atlas")
        existing = next(row for row in result if row["id"] == story(1, "science")["id"])
        self.assertEqual(existing["project"], "Atlas")
        self.assertEqual(existing["reason"], "follow")
        snapshot = edition_record(result, "2027-01-15", NOW)
        dumped = json.dumps(snapshot)
        self.assertNotIn("Atlas", dumped)
        self.assertNotIn("museum", dumped)
        self.assertNotIn("project-1", dumped)
        self.assertTrue(all(row.get("reason") in reading._REASONS
                            for row in snapshot["stories"]))

    def test_project_never_replaces_protected_slots_or_more_than_one_member(self):
        stories, config = self._project_baseline()
        # Keyword plus explicit follows, worlds and exploration fill all seats.
        config = prefs(topics=["science"], keywords=["Museum"], explore=1)
        stories[2]["title"] = "Museum restores coastal gallery"
        baseline = plan_issue(stories, config, set(), NOW)
        baseline_ids = {row["id"] for row in baseline}
        protected = {
            row["id"] for row in baseline
            if row["role"] in {"world", "explore"}
            or row["reason"] in {"follow", "keyword", "followup"}
            or row.get("fixed")
        }
        unselected = [row for row in stories if row["id"] not in baseline_ids]
        matches = {
            row["id"]: {
                "label": "Atlas", "projectId": "p", "term": "term",
                "weight": 0.9 - index * 0.1,
            }
            for index, row in enumerate(unselected)
        }
        result = plan_issue(stories, config, set(), NOW, project_matches=matches)
        result_ids = {row["id"] for row in result}
        self.assertTrue(protected <= result_ids)
        self.assertLessEqual(len(result_ids - baseline_ids), 1)
        self.assertLessEqual(len(baseline_ids - result_ids), 1)

        fixed_stories, fixed_config = self._project_baseline()
        fixed_stories[2] = dict(fixed_stories[2], fixed=True)
        fixed_baseline = plan_issue(fixed_stories, fixed_config, set(), NOW)
        fixed_id = fixed_stories[2]["id"]
        self.assertIn(fixed_id, {row["id"] for row in fixed_baseline})
        candidate = next(row for row in fixed_stories
                         if row["id"] not in {item["id"] for item in fixed_baseline}
                         and row["topics"] == ["culture"])
        with_match = plan_issue(
            fixed_stories, fixed_config, set(), NOW,
            project_matches={candidate["id"]: {
                "label": "Atlas", "projectId": "p", "term": "t", "weight": 1.0,
            }},
        )
        self.assertIn(fixed_id, {row["id"] for row in with_match})

    def test_project_match_can_fill_a_vacancy_when_all_selected_are_protected(self):
        stories = [
            story(1, "science", at=NOW - 10),
            story(2, "science", at=NOW - 20),
            story(3, "world", source="bbc", at=NOW - 30),
            story(4, "world", source="dw", at=NOW - 40),
            story(5, "culture", source="smithsonian", at=NOW - 50),
        ]
        config = prefs(topics=["science"])
        baseline = plan_issue(stories, config, set(), NOW)
        self.assertEqual(len(baseline), 4)
        baseline_ids = {row["id"] for row in baseline}
        result = plan_issue(
            stories, config, set(), NOW,
            project_matches={story(5, "culture")["id"]: {
                "label": "Atlas", "projectId": "p", "term": "gallery", "weight": 0.7,
            }},
        )
        result_ids = {row["id"] for row in result}
        self.assertEqual(len(result), 5)
        self.assertTrue(baseline_ids <= result_ids)
        self.assertEqual(result_ids - baseline_ids, {story(5, "culture")["id"]})
        added = next(row for row in result if row["id"] == story(5, "culture")["id"])
        self.assertEqual((added["reason"], added["role"], added["project"]),
                         ("project", "regular", "Atlas"))

    def test_project_weight_and_malformed_evidence_are_bounded(self):
        stories, config = self._project_baseline()
        baseline = plan_issue(stories, config, set(), NOW)
        baseline_ids = {row["id"] for row in baseline}
        candidate = next(row for row in stories if row["id"] not in baseline_ids)
        for bad in (
            {"label": "Atlas", "projectId": "p", "term": "t", "weight": 0},
            {"label": "Atlas", "projectId": "p", "term": "t", "weight": True},
            {"label": "Atlas", "projectId": "p", "term": "t", "weight": "1"},
            {"label": "", "projectId": "", "term": "t", "weight": 1},
            {"label": "Atlas", "projectId": "p", "term": "t", "weight": float("nan")},
        ):
            with self.subTest(bad=bad):
                result = plan_issue(
                    stories, config, set(), NOW,
                    project_matches={candidate["id"]: bad},
                )
                self.assertEqual({row["id"] for row in result}, baseline_ids)
        clamped = plan_issue(
            stories, config, set(), NOW,
            project_matches={candidate["id"]: {
                "label": "Atlas", "projectId": "p", "term": "t", "weight": 5,
            }},
        )
        added = next(row for row in clamped if row["id"] == candidate["id"])
        self.assertEqual(added["projectWeight"], 1.0)


class PersonalizationTests(unittest.TestCase):
    def test_personalization_learns_bounded_terms_topics_and_dedupes(self):
        saved = story(1, title="Quantum telescope tracks comet in northern sky",
                      summary="Astronomers use telescope to observe comet.",
                      at=NOW - DAY)
        state = {
            "saved": [dict(saved, savedAt=NOW - 2 * DAY),
                      dict(saved, savedAt=NOW - 2 * DAY)],
            "reading_feedback": {},
        }
        profile = personalization(state, NOW)
        self.assertEqual(set(profile), {"topics", "terms"})
        self.assertGreater(profile["topics"]["science"], 0)
        self.assertLessEqual(profile["topics"]["science"], 1)
        self.assertIn("quantum", profile["terms"])
        self.assertIn("telescope", profile["terms"])
        self.assertNotIn("finds", profile["terms"])
        duplicate = personalization(
            {"saved": [dict(saved, savedAt=NOW - 2 * DAY),
                       dict(saved, savedAt=NOW - 2 * DAY)],
             "reading_feedback": {}},
            NOW,
        )
        self.assertEqual(profile, duplicate)
        bounded = {
            "saved": [
                dict(story(index, topic=topic,
                           title=f"Unique topicword{index} term{index}",
                           at=NOW - index, summary=""), savedAt=NOW - DAY)
                for index, topic in enumerate(
                    ("science", "culture", "society", "world", "economy",
                     "technology", "climate", "science", "culture", "society",
                     "world", "economy", "technology", "climate", "science",
                     "culture"), start=1)
            ],
        }
        limited = personalization(bounded, NOW)
        self.assertLessEqual(len(limited["topics"]), reading.MAX_PERSONALIZATION_TOPICS)
        self.assertLessEqual(len(limited["terms"]), reading.MAX_PERSONALIZATION_TERMS)
        self.assertTrue(all(0 < value <= 1 for value in limited["topics"].values()))
        self.assertTrue(all(0 < value <= 1 for value in limited["terms"].values()))

    def test_a_save_replaces_the_same_article_opening_signal(self):
        article = story(1, title="Quantum telescope tracks comet")
        state = {"saved": {article["id"]: dict(article, savedAt=NOW)}}
        expected = personalization(state, NOW)
        state["reading_feedback"] = record_feedback({}, article, "read", NOW)
        self.assertEqual(personalization(state, NOW), expected)

    def test_ordinary_skip_is_item_local_and_cancels_same_item_click(self):
        item = story(1, title="Quantum telescope tracks comet")
        hidden = record_feedback({}, item, "hide", NOW)
        self.assertEqual(personalization({"reading_feedback": hidden}, NOW),
                         {"topics": {}, "terms": {}})
        read = record_feedback({}, item, "read", NOW)
        self.assertIn("science", personalization({"reading_feedback": read}, NOW)["topics"])
        cancelled = record_feedback(read, item, "hide", NOW)
        self.assertEqual(personalization({"reading_feedback": cancelled}, NOW),
                         {"topics": {}, "terms": {}})
        other = record_feedback(cancelled, story(2, "culture", title="Museum gallery"), "hide", NOW)
        saved = story(3, title="Quantum telescope tracks comet")
        profile = personalization({
            "saved": [dict(saved, savedAt=NOW)],
            "reading_feedback": other,
        }, NOW)
        self.assertIn("science", profile["topics"])
        self.assertNotIn("culture", profile["topics"])

    def test_feedback_derives_bounded_terms_from_public_story_and_ignores_raw_logs(self):
        public = story(1, title="Quantum telescope tracks comet",
                       summary="Astronomers observe comet with telescope.")
        public["raw_log"] = "secret oneoff raw sentence"
        events = record_feedback({}, public, "read", NOW)
        entry = events[f"{public['id']}:read"]
        self.assertLessEqual(len(entry["terms"]), reading.MAX_DERIVED_TERMS)
        self.assertNotIn("secret", entry["terms"])
        self.assertNotIn("raw_log", entry)
        profile = personalization({"reading_feedback": events}, NOW)
        self.assertNotIn("secret", profile["terms"])
        # A legacy feedback entry can use an actual public story record.
        legacy = {f"{public['id']}:read": {
            "action": "read", "at": NOW, "topics": ["science"],
        }}
        via_record = personalization({
            "reading_feedback": legacy,
            "stories": {public["id"]: public},
        }, NOW)
        self.assertIn("quantum", via_record["terms"])
        self.assertNotIn("secret", via_record["terms"])
        raw_only = {
            "raw_log": "arbitrary oneoff phrase should never be learned",
            "reading_feedback": {
                "x:read": {"action": "read", "at": NOW, "topics": ["science"],
                           "raw": "arbitrary oneoff phrase"},
            },
        }
        self.assertEqual(personalization(raw_only, NOW)["terms"], {})

    def test_legacy_feedback_affinity_and_record_contract_are_unchanged(self):
        state = {
            "saved": [{"savedAt": NOW, "topics": ["science"]}],
            "reading_feedback": {
                "a": {"action": "read", "at": NOW, "topics": ["science"]},
                "b": {"action": "skip", "at": NOW, "topics": ["science"]},
            },
        }
        self.assertAlmostEqual(feedback_affinity(state, NOW)["science"], 1.0)
        events = {f"x{i}": {"action": "read", "at": NOW, "topics": ["x"]}
                  for i in range(601)}
        result = record_feedback(events, story(1), "hide", NOW)
        self.assertEqual(len(result), 600)
        self.assertEqual(result[f"{story(1)['id']}:skip"]["action"], "skip")
        self.assertEqual(record_feedback({}, story(1), "unread", NOW), {})


class GroupingPerformanceTests(unittest.TestCase):
    def test_actual_group_stories_p95_stays_within_budget(self):
        words = (
            "harbor coastal telescope comet passage regional tram line repair "
            "museum gallery council budget storm ferry research climate energy "
            "market bank port city northern southern rare ancient modern river "
            "valley bridge transit school hospital water power solar wind forest "
            "ocean island festival archive library sensor robot satellite mission "
            "probe study report"
        ).split()

        def corpus(count):
            rng = random.Random(2026)
            return [
                story(
                    number, source=("bbc", "dw", "quanta", "ars")[number % 4],
                    title=" ".join(rng.choice(words) for _ in range(9)).title(),
                    at=NOW - number,
                )
                for number in range(1, count + 1)
            ]

        for count, budget in ((500, 0.100), (2000, 0.300)):
            with self.subTest(count=count):
                rows = corpus(count)
                baseline = group_stories(rows)
                self.assertGreater(len(baseline), count * 0.9)
                shuffled = list(rows)
                random.Random(count).shuffle(shuffled)
                self.assertEqual(group_stories(shuffled), baseline)
                times = []
                # Twenty observations let P95 exclude a single scheduler spike.
                for _ in range(20):
                    started = time.perf_counter()
                    group_stories(rows)
                    times.append(time.perf_counter() - started)
                times.sort()
                p95 = times[math.ceil(0.95 * len(times)) - 1]
                self.assertLess(p95, budget)


class CompatibilityEntryPointTests(unittest.TestCase):
    def test_legacy_select_issue_stays_available_and_plan_does_not_mutate_input(self):
        stories = [story(n, "science", at=NOW - n) for n in range(1, 8)]
        original = json.loads(json.dumps(stories))
        config = prefs(topics=["science"], explore=1)
        legacy = select_issue(stories, config, set(), NOW, world_slots=2)
        self.assertEqual(len(legacy), ISSUE_SIZE)
        planned = plan_issue(stories, config, set(), NOW)
        self.assertEqual(len(planned), ISSUE_SIZE)
        self.assertEqual(stories, original)


if __name__ == "__main__":
    unittest.main()

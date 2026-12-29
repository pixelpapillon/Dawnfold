"""Offline multi-reader replays through selection, reading, activity, and editorial review."""

import json
import random
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

from patchcue import activity, editorial, reading
from patchcue.event_links import earlier
from patchcue.selection import select_issue

DAY = 24 * 60 * 60
NOW = int(datetime(2026, 12, 30, 12, tzinfo=timezone.utc).timestamp())
START = date(2026, 12, 17)


def article(number, day, topic, *, title=None, summary=None, world=False):
    at = NOW - (13 - day) * DAY + number
    topics = [topic, "world"] if world and topic != "world" else [topic]
    headlines = {
        "science": "Telescope captures new galaxy",
        "technology": "Compiler fixes processor bug",
        "society": "City opens a public library",
        "world": "Diplomats negotiate a treaty",
        "culture": "Museum restores an ancient vase",
        "climate": "River levels reach seasonal peak",
        "economy": "Factory orders rise in March",
    }
    return {
        "id": f"replay-{day:02d}-{number:02d}",
        "title": title or f"{headlines[topic]} {day}-{number}",
        "summary": summary or (
            f"The {topic} desk reports a concrete public development on day {day}, "
            f"with signal {number} recorded by the local bulletin."
        ),
        "source": "synthetic-wire",
        "url": f"https://offline.invalid/replay/{day}/{number}",
        "topics": topics,
        "at": at,
        "kind": "article",
    }


def shared_pool():
    rows = []
    for day in range(14):
        rows.extend([
            article(1, day, "science"),
            article(2, day, "technology"),
            article(3, day, "society"),
            article(4, day, "world", title=f"Coastal election results for district {day}"),
            article(5, day, "world", title=f"Regional trade conference session {day}"),
            article(6, day, "culture"),
            article(7, day, "climate"),
            article(8, day, "economy"),
        ])
    return rows


def preferences(topics, *, explore=1):
    return {
        "topics": list(topics),
        "muted": [],
        "keywords": [],
        "explore": explore,
    }


def day_name(day):
    return (START + timedelta(days=day)).isoformat()


class EditorialReplay(unittest.TestCase):
    def replay_reader(self, name, topics, *, include_context, seed):
        rng = random.Random(seed)
        candidates = shared_pool()
        feedback = {}
        hidden = set()
        saved = []
        editions = []
        selected_by_day = []

        with tempfile.TemporaryDirectory() as directory:
            connection = activity.new_connection("opencode", directory, name)
            summaries = {}
            for day in (0, 4, 8, 13):
                at = NOW - (13 - day) * DAY + 600
                observed = activity.observe([
                    (
                        f"Private {name} work on research writing and technology "
                        f"review for day {day}.",
                        at,
                    ),
                ], NOW)
                summaries[connection["id"]] = activity.merge(
                    summaries.get(connection["id"], {"days": {}, "completion": 0}),
                    observed,
                    NOW,
                )
            context = {}

            for day in range(14):
                current = NOW - (13 - day) * DAY + 900
                if include_context:
                    observed = {key: row for key, row in summaries[connection["id"]]["days"].items()
                                if row["at"] <= current}
                    context = activity.profile(
                        [connection], {connection["id"]: {"days": observed, "completion": 0}}, {}, current,
                    )
                pool = list(candidates)
                rng.shuffle(pool)
                issue = select_issue(
                    pool,
                    preferences(topics),
                    hidden,
                    current,
                    context=context,
                    affinity=reading.feedback_affinity(
                        {"saved": saved, "reading_feedback": feedback}, current,
                    ),
                    previously_read={
                        key.split(":", 1)[0]
                        for key, value in feedback.items()
                        if value["action"] == "read"
                    },
                    world_slots=2,
                )
                selected_by_day.append(issue)
                editions.append(reading.edition_record(issue, day_name(day), current))
                if issue:
                    actions = [("read", issue[0])]
                    if len(issue) > 1:
                        actions.append(("save", issue[1]))
                    if len(issue) > 2:
                        actions.append(("skip", issue[2]))
                    for action, story in actions:
                        if action == "save":
                            saved.append(dict(story, savedAt=current))
                        elif action == "skip":
                            hidden.add(story["id"])
                            feedback = reading.record_feedback(feedback, story, "hide", current)
                        else:
                            feedback = reading.record_feedback(feedback, story, "read", current)
        return {
            "context": context,
            "editions": editions,
            "feedback": feedback,
            "hidden": hidden,
            "saved": saved,
            "selected": selected_by_day,
        }

    def test_two_readers_replay_shared_pool_and_feedback(self):
        contextual = self.replay_reader(
            "Transit Lab private project", ["science"], include_context=True, seed=7,
        )
        opted_out = self.replay_reader(
            "Transit Lab private project", ["science"], include_context=False, seed=7,
        )

        self.assertEqual(len(contextual["editions"]), 14)
        self.assertEqual(len(opted_out["editions"]), 14)
        self.assertTrue(contextual["context"]["recent"])
        self.assertEqual(opted_out["context"], {})
        self.assertTrue(contextual["hidden"])
        self.assertTrue(contextual["saved"])
        self.assertTrue(any(value["action"] == "read" for value in contextual["feedback"].values()))

        contextual_ids = {
            story["id"] for issue in contextual["selected"] for story in issue
        }
        opted_out_ids = {
            story["id"] for issue in opted_out["selected"] for story in issue
        }
        self.assertNotEqual(contextual_ids, opted_out_ids)
        for replay in (contextual, opted_out):
            for issue in replay["selected"]:
                self.assertEqual(len(issue), 6)
                self.assertEqual(sum(story["reason"] == "world" for story in issue), 2)
                self.assertEqual(sum(story["reason"] == "explore" for story in issue), 1)
            read_ids = {
                key.split(":", 1)[0]
                for key, value in replay["feedback"].items()
                if value["action"] == "read"
            }
            hidden_ids = replay["hidden"]
            self.assertTrue(read_ids)
            self.assertTrue(hidden_ids)
            self.assertTrue(read_ids.isdisjoint(hidden_ids))
            seen = set()
            for issue in replay["selected"]:
                ids = {story["id"] for story in issue}
                self.assertFalse(ids & seen)
                seen.update(ids & (hidden_ids | read_ids))

    def test_reader_learning_without_project_context(self):
        pool = [article(n, 13, t) for n, t in enumerate(
            ("science", "science", "culture", "climate", "society", "economy", "world", "world"), 1)]
        pool[-1]["title"] = "Parliament ratifies border agreement"
        state = {"saved": [dict(pool[0], savedAt=NOW - DAY)], "reading_feedback": {}}
        base = select_issue(pool, preferences([]), set(), NOW + 60, world_slots=2)
        learned = select_issue(pool, preferences([]), set(), NOW + 60, world_slots=2,
                               affinity=reading.feedback_affinity(state, NOW + 60))
        self.assertFalse(any(item["reason"] == "reading" for item in base))
        self.assertTrue(any(item["reason"] == "reading" and item["topic"] == "science"
                            for item in learned))

    def test_duplicate_ids_and_shuffles_do_not_change_a_day_or_history_artifact(self):
        pool = shared_pool()
        prefs = preferences(["science", "technology"], explore=2)
        now = NOW - 5 * DAY
        baseline = select_issue(pool, prefs, set(), now, world_slots=2)
        shuffled = list(pool)
        random.Random(44).shuffle(shuffled)
        shuffled.append(dict(pool[0]))
        repeated = select_issue(shuffled, prefs, set(), now, world_slots=2)
        self.assertEqual(
            [(story["id"], story["reason"]) for story in baseline],
            [(story["id"], story["reason"]) for story in repeated],
        )
        artifact = reading.edition_record(baseline, day_name(8), now)
        self.assertEqual(artifact["day"], day_name(8))
        self.assertEqual(
            [story["id"] for story in artifact["stories"]],
            [story["id"] for story in baseline],
        )
        self.assertNotIn("project", artifact["stories"][0])
        self.assertEqual(len({story["id"] for story in artifact["stories"]}), len(artifact["stories"]))

    def test_editorial_boundary_handles_private_context_conflicts_and_inaccessible_evidence(self):
        current = article(
            90,
            13,
            "science",
            title="Research station in Port Amber changes sample route",
            summary="The station reports that a sample route changed after a public review.",
        )
        conflict = article(
            91,
            12,
            "science",
            title="Research station in Port Finch changes sample route",
            summary="The station previously reported a sample route for a different city.",
        )
        inaccessible_prior = dict(
            article(92, 12, "science", title="Research station in Port Finch changes sample route"),
            summary="",
        )
        prior = reading.edition_record(
            [conflict, inaccessible_prior],
            day_name(12),
            NOW - DAY,
        )
        issue = dict(
            current,
            project="Private Project Name",
            private_prompt="Do not send this project prompt to any model.",
        )
        messages, sources = editorial.prepare(
            [issue], {day_name(12): prior}, day_name(13), "en",
        )
        payload = json.dumps(messages, ensure_ascii=False)
        self.assertNotIn("Private Project Name", payload)
        self.assertNotIn("private project prompt", payload.lower())
        self.assertIn(current["summary"], payload)
        self.assertNotIn("b1", sources)
        self.assertIsNone(earlier(current, [prior], day_name(13)))

        raw = json.dumps({
            "stories": [{
                "id": "a1",
                "score": 7,
                "brief": "The route changed after review.",
                "quote": "The station reports that a sample route changed",
                "background": "The station previously reported a sample route for a different city.",
            }],
        })
        reviews = editorial.validate(raw, sources)
        self.assertEqual(len(reviews), 1)
        self.assertNotIn("background", reviews[0])
        self.assertEqual(editorial.proposed_order([issue], reviews), [issue["id"]])

        no_summary = dict(issue, id="replay-no-summary", summary="")
        messages, sources = editorial.prepare([no_summary, issue], {}, day_name(13), "en")
        self.assertEqual(list(sources), ["a2"])
        self.assertEqual(sources["a2"]["id"], issue["id"])
        self.assertNotIn(no_summary["id"], json.dumps(messages))


if __name__ == "__main__":
    unittest.main()

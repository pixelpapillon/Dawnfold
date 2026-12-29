import unittest

from patchcue.reading import (
    DAY, NINETY_DAYS, edition_record, feedback_affinity, followups,
    record_feedback, track_story,
)


NOW = 1_800_000_000


def story(number, title, topics=("science",), at=NOW):
    return {
        "id": f"story-{number}", "title": title,
        "summary": title + " summary", "url": f"https://example.invalid/{number}",
        "topics": list(topics), "at": at,
    }


class ReadingPolicyTests(unittest.TestCase):
    def test_affinity_decay_weights_and_expiry(self):
        state = {
            "saved": [{"savedAt": NOW, "topics": ["science"]},
                      {"savedAt": NOW - NINETY_DAYS - 1, "topics": ["stale"]}],
            "reading_feedback": {
                "a": {"action": "read", "at": NOW, "topics": ["science"]},
                "b": {"action": "skip", "at": NOW, "topics": ["science"]},
            },
        }
        self.assertAlmostEqual(feedback_affinity(state, NOW)["science"], 1.0)
        self.assertNotIn("stale", feedback_affinity(state, NOW))

    def test_affinity_accepts_newsroom_saved_mapping_and_caps_accumulation(self):
        state = {
            "saved": {
                "news-1": {"savedAt": NOW, "topics": ["science"]},
                "news-2": {"savedAt": NOW, "topics": ["science"]},
            },
            "reading_feedback": {
                "read": {"action": "read", "at": NOW, "topics": ["science"]},
            },
        }
        self.assertEqual(feedback_affinity(state, NOW)["science"], 1.5)

    def test_feedback_is_latest_bounded_and_undoable(self):
        events = {f"x{i}": {"action": "read", "at": NOW, "topics": ["x"]} for i in range(601)}
        result = record_feedback(events, story(1, "one"), "hide", NOW)
        self.assertEqual(len(result), 600)
        self.assertEqual(result["story-1:skip"]["action"], "skip")
        self.assertNotIn("story-1:skip", record_feedback(result, story(1, "one"), "undo", NOW))
        self.assertEqual(record_feedback({}, story(1, "one"), "unread", NOW), {})

    def test_feedback_does_not_accept_future_or_expired_records(self):
        result = record_feedback(
            {"old": {"action": "read", "at": NOW - NINETY_DAYS - 1, "topics": ["x"]},
             "future": {"action": "read", "at": NOW + 1, "topics": ["x"]}},
            story(2, "two"), "read", NOW,
        )
        self.assertEqual(set(result), {"story-2:read"})

    def test_feedback_actions_only_undo_their_own_action_and_read_time_is_stable(self):
        first = record_feedback({}, story(9, "nine"), "read", NOW - DAY)
        repeated = record_feedback(first, story(9, "nine"), "read", NOW)
        self.assertEqual(repeated["story-9:read"]["at"], NOW - DAY)
        skipped = record_feedback(repeated, story(9, "nine"), "hide", NOW)
        self.assertEqual(set(record_feedback(skipped, story(9, "nine"), "unread", NOW)), {
            "story-9:skip",
        })
        self.assertEqual(record_feedback(skipped, story(9, "nine"), "undo", NOW), first)

    def test_track_story_excludes_recommendation_context(self):
        item = story(3, "tracked")
        item.update(project="secret", keyword="secret", via="secret")
        result = track_story(item, NOW)
        self.assertEqual(result["followedAt"], NOW)
        self.assertNotIn("project", result)
        self.assertNotIn("keyword", result)

    def test_followups_require_topic_anchor_and_time_and_reject_duplicate(self):
        seed = track_story(story(4, "Mars rover landing", ("space",), NOW - DAY), NOW - DAY)
        later = story(5, "Mars rover mission discovers ice", ("space",), NOW)
        duplicate = story(6, "Mars rover landing", ("space",), NOW)
        unrelated = story(7, "Mars weather report", ("weather",), NOW)
        result = followups([later, duplicate, unrelated], [seed], NOW)
        self.assertEqual(set(result), {"story-5"})
        self.assertEqual(result["story-5"]["id"], seed["id"])

    def test_followups_accept_mappings_require_tracking_time_and_stable_limit(self):
        seed = track_story(story(10, "Mars rover landing", ("space",), NOW - 2 * DAY), NOW - DAY)
        before = story(11, "Mars rover mission finds ice", ("space",), NOW - 2 * DAY)
        later = story(12, "Mars rover mission finds water", ("space",), NOW)
        same_copy = dict(later, id="story-13", source="other")
        result = followups(
            {"a": before, "b": later, "c": same_copy},
            {"seed": seed},
            NOW,
        )
        self.assertEqual(set(result), {"story-12"})

    def test_edition_is_deep_public_copy(self):
        item = story(8, "public")
        item.update(keyword="hidden", project="hidden", via="hidden",
                    followup={"id": "seed", "title": "Seed", "url": "https://seed"})
        record = edition_record([item], "2026-12-29", NOW)
        self.assertEqual(record["publishedAt"], NOW)
        self.assertNotIn("keyword", record["stories"][0])
        self.assertEqual(record["stories"][0]["followup"]["id"], "seed")
        item["title"] = "changed"
        self.assertEqual(record["stories"][0]["title"], "public")

    def test_public_snapshot_uses_allowlist_and_safe_reasons(self):
        item = story(14, "public")
        item.update(reason="world", private="secret", topic="world", kind="article",
                    coverage=[{"id": "c", "title": "C", "source": "S",
                               "url": "https://example.invalid/coverage", "private": "x"}])
        record = edition_record([item], "2026-12-29", NOW)
        public, = record["stories"]
        self.assertEqual((public["reason"], public["topic"], public["kind"]), ("world", "world", "article"))
        self.assertNotIn("private", public)
        self.assertNotIn("private", public["coverage"][0])


if __name__ == "__main__":
    unittest.main()

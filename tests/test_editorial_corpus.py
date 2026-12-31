"""Synthetic editions exercising the local selector and the editorial model boundary."""

import json
import unittest
from copy import deepcopy
from datetime import UTC, datetime

from patchcue import editorial, reading
from patchcue.core import DAY
from patchcue.event_links import earlier
from patchcue.news import suggest_topics
from patchcue.selection import select_issue

TODAY = "2026-12-29"
YESTERDAY = "2026-12-28"
NOW = int(datetime(2026, 12, 29, 12, tzinfo=UTC).timestamp())


def report(name, title, summary, *topics, age=0):
    return {
        "id": f"local-id-{name}",
        "title": title,
        "summary": summary,
        "source": f"wire-{name}",
        "url": f"https://example.invalid/{name}",
        "topics": list(topics),
        "at": NOW - age,
        "kind": "article",
    }


def corpus():
    return [
        report("radio", "Orchid radio network restores service",
               "All 12 Orchid radio stations resumed broadcasts.", "technology"),
        report("bridge", "海湾大桥：恢复通行",
               "台风青岚过后，海湾大桥今天恢复双向通行。", "world", "technology", age=60),
        report("bridge-copy", "海湾大桥：恢复通行",
               "海湾大桥今天恢复双向通行。", "world", age=90),
        report("water", "Treaty opens the Alder canal",
               "Both countries signed a water sharing agreement.", "world", "economy", age=120),
        report("lab", "Island laboratory maps seabird nests",
               "Researchers counted 80 nests on the island.", "science", age=180),
        report("patch", "新版本修复离线同步错误",
               "补丁修复了离线同步时重复保存文件的问题。", "technology", age=240),
        report("theatre", "Theatre offers a second matinee",
               "The theatre added a Sunday afternoon performance.", "culture", age=300),
        report("spare", "A new library opens",
               "The library opened on Tuesday.", "society", age=360),
    ]


def history():
    old = report("outage", "Orchid radio network loses power",
                 "A power failure interrupted broadcasts at twelve stations.",
                 "technology", age=DAY)
    bridge = report("closed", "海湾大桥：暂停通行",
                    "台风青岚过后，海湾大桥暂停双向通行。", "world", age=DAY)
    unrelated = report("concert", "An outdoor concert ends",
                       "The orchestra played two encores.", "technology", age=DAY)
    return {YESTERDAY: reading.edition_record([old, bridge, unrelated], YESTERDAY, NOW - DAY)}


def select(stories, topics=("technology",)):
    prefs = {"topics": list(topics), "muted": [], "explore": 2}
    return select_issue(stories, prefs, set(), NOW, world_slots=2)


def response(*rows):
    return json.dumps({"stories": rows}, ensure_ascii=False)


class EditorialCorpus(unittest.TestCase):
    def test_six_slots_are_stable_across_input_order_and_overlapping_topics(self):
        stories = corpus()
        issue = select(stories)
        self.assertEqual(issue, select(reversed(stories)))
        self.assertEqual([row["id"] for row in issue], [
            "local-id-radio", "local-id-bridge", "local-id-lab",
            "local-id-water", "local-id-theatre", "local-id-patch",
        ])
        self.assertEqual([row["reason"] for row in issue],
                         ["follow", "world", "explore", "world", "explore", "follow"])
        self.assertEqual([row["source"] for row in issue[1]["coverage"]], ["wire-bridge-copy"])

    def test_general_coverage_fills_a_shortfall_without_extra_discovery(self):
        issue = select_issue(corpus(), {"topics": ["technology"], "muted": [], "explore": 1},
                             set(), NOW, world_slots=2)
        self.assertEqual(len(issue), 6)
        self.assertEqual(len({story["id"] for story in issue}), 6)
        reasons = [story["reason"] for story in issue]
        self.assertEqual(reasons.count("world"), 2)
        self.assertEqual(reasons.count("explore"), 1)
        self.assertIn("edition", reasons)

    def test_cross_day_links_exclude_duplicate_reports_and_unrelated_history(self):
        issue = select(corpus())
        editions = list(history().values())
        self.assertEqual(earlier(issue[0], editions, TODAY)["id"], "local-id-outage")
        self.assertEqual(earlier(issue[1], editions, TODAY)["id"], "local-id-closed")
        self.assertIsNone(earlier(issue[-1], editions, TODAY))
        copy = dict(issue[0], id="local-id-reprint", url="https://example.invalid/reprint",
                    at=NOW - DAY)
        duplicate = reading.edition_record([copy], YESTERDAY, NOW - DAY)
        self.assertIsNone(earlier(issue[0], [duplicate], TODAY))

    def test_same_name_in_different_cities_and_different_route_ids_are_not_updates(self):
        for old, new in [
            ("Riverside bridge closes in Port Amber", "Riverside bridge reopens in City Finch"),
            ("Northpoint tram line 4 closes", "Northpoint tram line 6 reopens"),
        ]:
            with self.subTest(old=old, new=new):
                prior = report("prior", old, old, "society", age=DAY)
                current = report("current", new, new, "society")
                record = reading.edition_record([prior], YESTERDAY, NOW - DAY)
                self.assertIsNone(earlier(current, [record], TODAY))

    def test_conflicting_topic_or_version_excludes_an_otherwise_matching_report(self):
        current = dict(select(corpus())[0], version=2)
        old = history()[YESTERDAY]["stories"][0]
        for change in ({"topics": ["culture"]}, {"version": 2}, {"version": 3}):
            with self.subTest(change=change):
                record = {"day": YESTERDAY, "stories": [{**old, **change}]}
                self.assertIsNone(earlier(current, [record], TODAY))

    def test_dsh_topics_affect_local_selection_without_exporting_private_context(self):
        session = {"type": "session", "id": "private-session", "version": 4, "createdAt": NOW}
        events = [
            {"type": "user/message", "seq": seq, "time": NOW, "surfaceOp": "append",
             "data": {"role": "user", "source": {"kind": kind},
                      "content": [{"type": "text", "text": text}]}}
            for seq, (kind, text) in enumerate([
                ("user", "DeepSeek Harness 编程 private-prompt"),
                ("plugin", "外交 private-plugin"),
            ])
        ]
        raw = "\n".join(json.dumps(row) for row in [session, *events])
        topics = suggest_topics(raw, "dsh")
        self.assertEqual(topics, ["technology"])
        issue = select(corpus(), topics)
        issue[0].update(project="private-project", keyword="private-keyword",
                        note="private-note", prompt=raw)
        editions = history()
        editions[YESTERDAY]["stories"][0]["project"] = "private-history"
        before = deepcopy((issue, editions))
        messages, sources = editorial.prepare(issue, editions, TODAY, "zh")
        self.assertEqual((issue, editions), before)
        payload = json.dumps(messages, ensure_ascii=False)
        self.assertNotIn("private-", payload)
        self.assertNotIn("local-id-", payload)
        self.assertNotIn("example.invalid", payload)
        self.assertNotIn("two encores", payload)
        self.assertNotIn("wire-", payload)
        self.assertIn(issue[0]["summary"], payload)
        self.assertIn(issue[1]["summary"], payload)
        self.assertEqual(sources["a1"]["id"], issue[0]["id"])
        self.assertEqual(sources["b1"]["id"], "local-id-outage")
        self.assertEqual(sources["b2"]["id"], "local-id-closed")
        self.assertIn(sources["b1"]["summary"], payload)
        self.assertIn(sources["b2"]["summary"], payload)
        self.assertNotIn("b6", sources)

    def test_missing_summary_skips_a_slot_without_renumbering_other_reports(self):
        issue = select(corpus())
        issue[0]["summary"] = ""
        messages, sources = editorial.prepare([*issue, corpus()[-1]], {}, TODAY, "en")
        self.assertEqual(list(sources), ["a2", "a3", "a4", "a5", "a6"])
        self.assertNotIn(issue[0]["title"], str(messages))
        self.assertNotIn(corpus()[-1]["title"], str(messages))


class EditorialValidation(unittest.TestCase):
    def setUp(self):
        self.issue = select(corpus())
        _, self.sources = editorial.prepare(self.issue, history(), TODAY, "en")
        self.radio = {
            "id": "a1", "score": 10, "brief": "12 stations resumed broadcasts.",
            "quote": "12 Orchid radio stations resumed broadcasts",
            "background": "A power failure interrupted broadcasts",
        }
        self.bridge = {
            "id": "a2", "score": 0, "brief": "海湾大桥恢复双向通行。",
            "quote": "海湾大桥今天恢复双向通行",
        }
        self.expected_radio = {
            "id": "local-id-radio", "score": self.radio["score"],
            "brief": self.issue[0]["summary"], "quote": self.issue[0]["summary"],
            "background": {
                "quote": history()[YESTERDAY]["stories"][0]["summary"], "day": YESTERDAY,
                "title": "Orchid radio network loses power",
                "url": "https://example.invalid/outage",
            },
        }
        self.expected_bridge = {
            "id": "local-id-bridge", "score": self.bridge["score"],
            "brief": self.issue[1]["summary"], "quote": self.issue[1]["summary"],
        }

    def test_bilingual_briefs_and_score_boundaries(self):
        self.assertEqual(editorial.validate(response(self.radio, self.bridge), self.sources),
                         [self.expected_radio, self.expected_bridge])

    def test_chinese_review_keeps_english_source_wording(self):
        messages, sources = editorial.prepare(self.issue, history(), TODAY, "zh")
        self.assertIn("Keep the original language.", messages[0]["content"])
        row = {key: value for key, value in self.radio.items() if key != "brief"}
        self.assertEqual(editorial.validate(response(row), sources), [self.expected_radio])

    def test_duplicate_ids_reject_every_copy_and_keep_other_rows(self):
        for duplicate in ({**self.radio, "score": 1}, {"id": "a1"}):
            with self.subTest(duplicate=duplicate):
                result = editorial.validate(response(self.radio, self.bridge, duplicate),
                                            self.sources)
                self.assertEqual(result, [self.expected_bridge])

    def test_evidence_must_be_in_the_excerpt_sent_to_the_model(self):
        story = dict(self.issue[0], summary="x" * 600 + self.radio["quote"])
        messages, sources = editorial.prepare([story], {}, TODAY, "en")
        self.assertNotIn(self.radio["quote"], str(messages))
        self.assertEqual(editorial.validate(response(self.radio), sources), [])

    def test_discards_model_prose_including_negation_numbers_links_and_markup(self):
        for brief in ("12 stations did not resume broadcasts.", "13 stations resumed broadcasts.",
                      "12 stations resumed at 7 pm.",
                      "1 station resumed broadcasts.", "12.5 stations resumed broadcasts.",
                      "<b>12 stations resumed broadcasts.</b>",
                      "Read https://example.invalid/radio"):
            with self.subTest(brief=brief):
                self.assertEqual(
                    editorial.validate(response({**self.radio, "brief": brief}), self.sources),
                    [self.expected_radio],
                )

    def test_short_quote_preserves_source_negation(self):
        block = "Officials did not confirm a reopening date."
        story = dict(self.issue[0], summary=block + " A safety review will follow.")
        _, sources = editorial.prepare([story], {}, TODAY, "en")
        result = response({"id": "a1", "score": 7, "quote": "confirm a reopening date",
                           "brief": "Officials confirmed a reopening date."})
        self.assertEqual(editorial.validate(result, sources), [
            {"id": story["id"], "score": 7, "brief": block, "quote": block},
        ])

    def test_source_block_must_fit_within_the_wire_excerpt(self):
        quote = "Broadcasts resumed"
        summary = "Previous report. " * 34 + quote + " after inspectors approved the repaired equipment."
        self.assertIn(quote, summary[:600])
        story = dict(self.issue[0], summary=summary)
        _, sources = editorial.prepare([story], {}, TODAY, "en")
        result = response({"id": "a1", "score": 7, "quote": quote})
        self.assertEqual(editorial.validate(result, sources), [])

    def test_ambiguous_cross_block_and_truncated_quotes_are_not_reprinted(self):
        for summary, quote, extra in (
            ("The stations resumed service. The stations resumed testing.",
             "The stations resumed", {}),
            ("The stations had closed. The stations reopened.", "closed. The stations", {}),
            ("All 12 Orchid stations resumed broadcasts after",
             "resumed broadcasts", {"summaryTruncated": True}),
            ("All 12 Orchid stations resumed broadcasts with " + "additional details " * 9 + ".",
             "resumed broadcasts", {}),
        ):
            with self.subTest(summary=summary):
                story = dict(self.issue[0], summary=summary, **extra)
                _, sources = editorial.prepare([story], {}, TODAY, "en")
                result = response({"id": "a1", "score": 7, "quote": quote})
                self.assertEqual(editorial.validate(result, sources), [])

    def test_reordering_preserves_the_six_protected_slots(self):
        reviews = editorial.validate(response(self.bridge, self.radio), self.sources)
        self.assertEqual(editorial.proposed_order(self.issue, reviews),
                         [item["id"] for item in self.issue])

    def test_invalid_rows_do_not_displace_valid_reports(self):
        invalid = [
            None, "a1", [], {"id": "a1"},
            {**self.radio, "id": "a99"},
            {**self.radio, "id": "b1"},
            {**self.radio, "id": []},
            {**self.radio, "quote": "resumed"},
            {**self.radio, "quote": "all 12 Orchid"},
            {**self.radio, "quote": self.bridge["quote"]},
            {**self.radio, "quote": "The orchestra played two encores."},
            {key: value for key, value in self.radio.items() if key != "quote"},
            *[{**self.radio, "score": score} for score in (-1, 11, True, 6.0, "9", None)],
        ]
        for row in invalid:
            with self.subTest(row=row):
                self.assertEqual(editorial.validate(response(row, self.bridge), self.sources),
                                 [self.expected_bridge])

    def test_background_must_come_from_the_matching_prior_report(self):
        for text in ("The orchestra played two encores.", self.radio["quote"],
                     "海湾大桥暂停双向通行"):
            with self.subTest(text=text):
                result = editorial.validate(
                    response({**self.radio, "background": text}), self.sources)
                self.assertEqual(result, [{k: v for k, v in self.expected_radio.items()
                                           if k != "background"}])

    def test_malformed_output_is_recoverable_without_mutating_local_issue(self):
        before = deepcopy((self.issue, self.sources))
        for raw in ("", "not JSON", "{", "null", "[]", "{}", '{"stories": 3}',
                    '{"stories": {"id": "a1"}}'):
            with self.subTest(raw=raw):
                self.assertEqual(editorial.validate(raw, self.sources), [])
        self.assertEqual(editorial.validate(response(self.radio), self.sources),
                         [self.expected_radio])
        self.assertEqual((self.issue, self.sources), before)

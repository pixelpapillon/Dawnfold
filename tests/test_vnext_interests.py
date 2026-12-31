"""Focused regression tests for fine-grained project interests and grants."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from patchcue import activity, grants
from patchcue.core import DAY, Invalid

NOW = 1_800_000_000


def story(ident, title, summary="", topics=("technology",)):
    return {
        "id": ident,
        "title": title,
        "summary": summary,
        "topics": list(topics),
        "source": "bbc",
        "url": f"https://example.invalid/{ident}",
        "at": NOW,
        "kind": "article",
    }


class ProjectInterestTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.one = self.tmp / "one"
        self.two = self.tmp / "two"
        self.one.mkdir()
        self.two.mkdir()

    def observed(self, project, messages, *, now=NOW):
        return activity.observe(messages, now)

    def test_known_technical_terms_match_immediately_and_chinese_aliases(self):
        project = activity.new_connection("codex", str(self.one), "Atlas")
        summary = activity.observe([
            ("Use FTS5 and WebView2 for the desktop surface.", NOW - 60),
            ("这个项目使用全文检索，并适配 WebView2。", NOW - 30),
        ], NOW)
        self.assertIn("FTS5", json.dumps(summary, ensure_ascii=False))
        self.assertIn("WebView2", json.dumps(summary, ensure_ascii=False))
        self.assertNotIn("这个项目", json.dumps(summary, ensure_ascii=False))
        stories = [
            story("fts", "FTS5 search extension gains tokenizer", "SQLite index update"),
            story("web", "WebView2 runtime update ships", "Desktop engine notes"),
            story("zh", "全文检索性能改进", "本地索引"),
        ]
        matches = activity.project_matches(
            [project], {project["id"]: summary}, {}, stories, NOW,
        )
        self.assertEqual(matches["fts"]["term"], "FTS5")
        self.assertEqual(matches["fts"]["projectId"], project["project"])
        self.assertEqual(matches["fts"]["label"], "Atlas")
        self.assertGreater(matches["fts"]["weight"], 0)
        self.assertLessEqual(matches["fts"]["weight"], 1)
        self.assertEqual(matches["web"]["term"], "WebView2")
        self.assertIn("zh", matches)
        self.assertEqual(matches["zh"]["term"], "FTS5")

    def test_ambiguous_common_words_need_clues_and_paths_or_code_do_not_match(self):
        project = activity.new_connection("opencode", str(self.one), "Atlas")
        summary = activity.observe([
            ("I want to search restaurants tonight.", NOW - 60),
            ("Please update the sidebar colour.", NOW - 50),
            ("Run the tests before lunch.", NOW - 40),
            ("I made a backup of my photos.", NOW - 30),
            ("Look at /Users/alice/fts5/src/sidebar.py and `search.py`", NOW - 20),
            ("```python\nimport sqlite3\n# FTS5 WebView2 search index\n```", NOW - 10),
        ], NOW)
        serialized = json.dumps(summary)
        for term in ("FTS5", "WebView2", "Sidebar", "Regression tests"):
            self.assertNotIn(term, serialized)
        stories = [
            story("search", "Search tips for local restaurants"),
            story("sidebar", "Sidebar colours refreshed"),
            story("test", "Tests run in the morning"),
            story("backup", "Backup your photo library"),
        ]
        self.assertEqual(
            activity.project_matches([project], {project["id"]: summary}, {}, stories, NOW),
            {},
        )
        # A real clue in the same sentence unlocks the ambiguous alias, and a
        # different sentence with a coincidental clue does not.
        clue = activity.observe([
            ("We indexed search queries for the reader.", NOW - 5),
            ("I searched restaurants. SQLite is installed somewhere.", NOW - 20),
        ], NOW)
        matches = activity.project_matches(
            [project], {project["id"]: clue}, {},
            [story("fts", "SQLite search index changes", "Local FTS5")], NOW,
        )
        self.assertEqual(matches["fts"]["term"], "FTS5")

    def test_unknown_tokens_are_hashed_only_and_named_by_story_or_explicit_pin(self):
        project = activity.new_connection("claude", str(self.one), "Atlas")
        raw = "Refactor Zephyr9 and QuantumWidget. I like recipes and improved songs."
        one_day = activity.observe([(raw, NOW - 30), (raw, NOW - 60)], NOW)
        stories = [story("z", "Zephyr9 crashes after update", "The widget fails.")]
        self.assertNotIn("z", activity.project_matches(
            [project], {project["id"]: one_day}, {}, stories, NOW,
        ))
        summary = activity.observe([(raw, NOW - 30), (raw, NOW - DAY - 30)], NOW)
        serialized = json.dumps(summary, ensure_ascii=False)
        for token in ("Zephyr9", "QuantumWidget", "recipes", "improved"):
            self.assertNotIn(token, serialized)
        term_keys = [
            key for row in summary["days"].values() for key in row["terms"]
        ]
        self.assertTrue(any(key.startswith("h:") for key in term_keys))

        match = activity.project_matches(
            [project], {project["id"]: summary}, {},
            [story("z", "Zephyr9 crashes after update", "The widget fails.")], NOW,
        )
        self.assertEqual(match["z"]["term"], "Zephyr9")
        self.assertEqual(match["z"]["projectId"], project["project"])

        preview = activity.project_interests(
            [project], {project["id"]: summary}, {}, NOW,
        )
        preview_json = json.dumps(preview, ensure_ascii=False)
        self.assertNotIn("Zephyr9", preview_json)
        self.assertNotIn("QuantumWidget", preview_json)
        rows = preview[project["project"]]
        self.assertTrue(any(not row["known"] and row["key"].startswith("h:")
                            for row in rows))

        pinned = activity.edit_interest({}, project["project"], "Zephyr9", "pin")
        pinned_matches = activity.project_matches(
            [project], {}, {}, [story("z", "Zephyr9 update", "")], NOW, edits=pinned,
        )
        self.assertEqual(pinned_matches["z"]["term"], "Zephyr9")
        self.assertEqual(pinned_matches["z"]["weight"], 1.0)
        pinned_preview = activity.project_interests(
            [project], {}, {}, NOW, edits=pinned,
        )
        self.assertEqual(pinned_preview[project["project"]][0]["state"], "pinned")

        # A different pseudonymisation key must not match the old hash.
        keyed = activity.observe([("Zephyr9 work", NOW - 10),
                                  ("Zephyr9 work", NOW - DAY - 10)], NOW, term_key="one")
        self.assertEqual(
            activity.project_matches(
                [project], {project["id"]: keyed}, {},
                [story("z", "Zephyr9 update", "")], NOW, term_key="one",
            )["z"]["projectId"],
            project["project"],
        )
        self.assertEqual(
            activity.project_matches(
                [project], {project["id"]: keyed}, {},
                [story("z", "Zephyr9 update", "")], NOW, term_key="two",
            ),
            {},
        )

    def test_scoped_projects_share_no_terms_and_cross_host_project_merges(self):
        one = activity.new_connection("codex", str(self.one), "Atlas")
        opencode = activity.new_connection("opencode", str(self.one), "Atlas")
        two = activity.new_connection("codex", str(self.two), "Fieldwork")
        self.assertEqual(one["project"], opencode["project"])
        self.assertNotEqual(one["project"], two["project"])
        summaries = {
            one["id"]: activity.observe([("Atlas uses FTS5 indexing.", NOW - 60)], NOW),
            opencode["id"]: activity.observe([("Atlas also tuned WebView2.", NOW - 50)], NOW),
            two["id"]: activity.observe([("Fieldwork focuses on SQLite migrations.", NOW - 40)], NOW),
        }
        stories = [
            story("fts", "FTS5 tokenizer changes", ""),
            story("web", "WebView2 release notes", ""),
            story("sql", "SQLite migration guide", ""),
            story("both", "SQLite and FTS5 together", ""),
        ]
        matches = activity.project_matches([one, opencode, two], summaries, {}, stories, NOW)
        self.assertEqual(matches["fts"]["label"], "Atlas")
        self.assertEqual(matches["fts"]["term"], "FTS5")
        self.assertEqual(matches["web"]["term"], "WebView2")
        self.assertEqual(matches["sql"]["label"], "Fieldwork")
        self.assertEqual(matches["sql"]["projectId"], two["project"])
        # Both projects match the mixed story; one deterministic winner is returned.
        self.assertIn(matches["both"]["projectId"], {one["project"], two["project"]})
        merged = activity.profile([one, opencode], summaries, {}, NOW)
        self.assertEqual(len(merged["projects"]), 1)
        self.assertEqual(merged["projects"][0]["hosts"], ["codex", "opencode"])
        preview = activity.project_interests([one, opencode, two], summaries, {}, NOW)
        self.assertEqual(set(preview), {one["project"], two["project"]})
        terms = {row["term"] for row in preview[one["project"]]}
        self.assertEqual(terms, {"FTS5", "WebView2"})

    def test_edits_pin_ignore_reset_are_immutable_and_affect_matches(self):
        project = activity.new_connection("codex", str(self.one), "Atlas")
        ident = project["project"]
        summary = self.observed(project, [("We use FTS5 and WebView2.", NOW - 10)])
        original = {}
        pinned = activity.edit_interest(original, ident, "fts5", "pin")
        self.assertEqual(original, {})
        self.assertEqual(pinned, {ident: {"FTS5": "pin"}})
        ignored = activity.edit_interest(pinned, ident, "FTS5", "ignore")
        self.assertEqual(pinned, {ident: {"FTS5": "pin"}})
        self.assertEqual(ignored, {ident: {"FTS5": "ignore"}})
        reset = activity.edit_interest(ignored, ident, "FTS5", "reset")
        self.assertEqual(reset, {})
        self.assertEqual(ignored, {ident: {"FTS5": "ignore"}})

        stories = [
            story("fts", "FTS5 extension", ""),
            story("web", "WebView2 runtime", ""),
        ]
        all_matches = activity.project_matches(
            [project], {project["id"]: summary}, {}, stories, NOW,
        )
        self.assertEqual(set(all_matches), {"fts", "web"})
        only_web = activity.project_matches(
            [project], {project["id"]: summary}, {}, stories, NOW, edits=ignored,
        )
        self.assertEqual(set(only_web), {"web"})
        pin_without_activity = activity.edit_interest({}, ident, "FTS5", "pin")
        # Pin works even without observed activity.
        pinned_matches = activity.project_matches(
            [project], {}, {}, [story("fts", "FTS5 extension", "")], NOW,
            edits=pin_without_activity,
        )
        self.assertEqual(pinned_matches["fts"]["term"], "FTS5")
        self.assertEqual(pinned_matches["fts"]["weight"], 1.0)
        self.assertEqual(
            activity.project_matches(
                [project], {}, {}, [story("fts", "FTS5 extension", "")], NOW,
                edits=activity.edit_interest(pin_without_activity, ident, "FTS5", "reset"),
            ),
            {},
        )
        with self.assertRaises(Invalid):
            activity.edit_interest({}, ident, "FTS5", "delete")
        ignored_rows = activity.project_interests(
            [project], {project["id"]: summary}, {}, NOW, edits=ignored,
        )[ident]
        self.assertTrue(any(row["term"] == "FTS5" and row["state"] == "ignored"
                            for row in ignored_rows))
        self.assertTrue(all(row["editable"] for row in ignored_rows))

    def test_completed_projects_suppress_inferred_matches_and_revocation_drops_scope(self):
        project = activity.new_connection("codex", str(self.one), "Atlas")
        summary = self.observed(project, [("Use FTS5.", NOW - 10)])
        stories = [story("fts", "FTS5 extension", "")]
        self.assertTrue(activity.project_matches(
            [project], {project["id"]: summary}, {}, stories, NOW))
        completed = {project["project"]: {"status": "completed", "at": NOW - 5}}
        self.assertEqual(activity.project_matches(
            [project], {project["id"]: summary}, completed, stories, NOW), {})
        # Removing the connection from the permitted set revokes its signals even
        # when the old summary is still present in state.
        self.assertEqual(activity.project_matches(
            [], {project["id"]: summary}, {}, stories, NOW), {})
        # Summaries without any connection id are never matched by label or hash.
        self.assertEqual(activity.project_matches(
            [], {"revoked": summary}, {}, stories, NOW), {})

    def test_old_summary_shapes_stay_valid_and_42_day_window_prunes(self):
        project = activity.new_connection("opencode", str(self.one), "Atlas")
        old_shape = {
            "days": {
                str((NOW - 2 * DAY) // DAY): {
                    "at": NOW - 2 * DAY,
                    "topics": ["technology"],
                    "directions": ["Testing and delivery"],
                },
            },
            "completion": 0,
        }
        prof = activity.profile([project], {project["id"]: old_shape}, {}, NOW)
        self.assertEqual(prof["projects"][0]["status"], "recent")
        self.assertEqual(prof["projects"][0]["topics"], ["technology"])
        self.assertEqual(activity.project_matches(
            [project], {project["id"]: old_shape}, {},
            [story("fts", "FTS5 extension", "technology")], NOW,
        ), {})

        fresh = activity.observe([("Use FTS5.", NOW - 10)], NOW)
        stale = activity.observe([("Use WebView2.", NOW - 42 * DAY - 1)], NOW)
        self.assertEqual(stale["days"], {})
        merged = activity.merge(stale, fresh, NOW)
        self.assertEqual(len(merged["days"]), 1)
        later = NOW + 42 * DAY + 1
        pruned = activity.merge(merged, {"days": {}, "completion": 0}, later)
        self.assertEqual(pruned["days"], {})
        self.assertEqual(activity.project_matches(
            [project], {project["id"]: merged}, {},
            [story("fts", "FTS5 extension", "")], later,
        ), {})
        # The exact 42-day boundary is kept, then expires once now advances.
        boundary = activity.observe([("Use FTS5.", NOW - 42 * DAY)], NOW)
        self.assertTrue(activity.merge(boundary, {"days": {}, "completion": 0}, NOW)["days"])
        expired = activity.merge(boundary, {"days": {}, "completion": 0}, NOW + 1)
        self.assertEqual(expired["days"], {})


class GrantTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.directory = self.tmp / "project"
        self.directory.mkdir()
        self.connection = activity.new_connection(
            "codex", str(self.directory), "Atlas",
        )

    def test_absent_corrupt_and_safe_round_trip_with_atomic_save(self):
        path = self.tmp / "news.grants.json"
        self.assertEqual(grants.load(path), {})
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(Invalid):
            grants.load(path)
        path.write_text(json.dumps({"bad": {"host": "unknown"}}), encoding="utf-8")
        with self.assertRaises(Invalid):
            grants.load(path)
        path.unlink()

        entry = dict(self.connection, paused=False)
        calls = []
        real_fsync, real_replace = os.fsync, os.replace

        def fsync(fd):
            calls.append(("fsync", Path(path).exists()))
            return real_fsync(fd)

        def replace(source, target):
            calls.append(("replace", Path(source).stat().st_mode & 0o777))
            return real_replace(source, target)

        with patch.object(grants.os, "fsync", side_effect=fsync), \
                patch.object(grants.os, "replace", side_effect=replace):
            grants.save(path, {self.connection["id"]: entry})
        self.assertEqual(calls[0], ("fsync", False))
        self.assertEqual(calls[1][0], "replace")
        if os.name != "nt":
            self.assertEqual(calls[1][1], 0o600)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(grants.load(path), {self.connection["id"]: entry})
        self.assertEqual(
            sorted(item.name for item in self.tmp.iterdir()),
            ["news.grants.json", "project"],
        )

        # A failed replace leaves the old grant intact and removes the temp file.
        def fail_replace(source, target):
            raise OSError("simulated failure")

        with patch.object(grants.os, "replace", side_effect=fail_replace), \
                self.assertRaises(OSError):
            grants.save(path, {})
        self.assertEqual(grants.load(path), {self.connection["id"]: entry})
        self.assertEqual(
            sorted(item.name for item in self.tmp.iterdir()),
            ["news.grants.json", "project"],
        )

        # Messages and credentials are never accepted into the durable file.
        for extra in ({"messages": ["secret"]}, {"apiKey": "secret"}, {"text": "x"}):
            with self.assertRaises(Invalid):
                grants.save(path, {self.connection["id"]: {**entry, **extra}})
        self.assertNotIn("secret", path.read_text(encoding="utf-8"))

    def test_legacy_migration_fails_closed_on_corrupt_or_unsafe_file(self):
        path = self.tmp / "legacy.grants.json"
        self.assertEqual(grants.load(path), {})
        path.write_text("[]", encoding="utf-8")
        with self.assertRaises(Invalid):
            grants.load(path)
        path.write_text("", encoding="utf-8")
        with self.assertRaises(Invalid):
            grants.load(path)
        path.unlink()
        link = self.tmp / "link.grants.json"
        link.symlink_to(path)
        with self.assertRaises(Invalid):
            grants.load(link)
        with self.assertRaises(Invalid):
            grants.save(link, {})

        wrapped = self.tmp / "wrapped.grants.json"
        wrapped.write_text(json.dumps({
            "version": 1,
            "connections": {self.connection["id"]: self.connection},
        }), encoding="utf-8")
        self.assertEqual(
            grants.load(wrapped),
            {self.connection["id"]: self.connection},
        )

    def test_exact_identity_nonce_pause_pending_and_revocation_checks(self):
        entries = {self.connection["id"]: dict(self.connection, paused=False)}
        self.assertTrue(grants.authorized(entries, self.connection))
        self.assertFalse(grants.authorized(entries, self.connection, paused=True))
        self.assertFalse(grants.authorized({}, self.connection))
        self.assertFalse(grants.authorized(entries, dict(self.connection, root="/other")))
        self.assertFalse(grants.authorized(entries, dict(self.connection, host="claude")))
        self.assertFalse(grants.authorized(entries, dict(self.connection, nonce="othernonce")))
        self.assertFalse(grants.authorized(
            entries, {**self.connection, "id": "different-connection"},
        ))

        pending = {self.connection["id"]: {**self.connection, "pending": True}}
        self.assertFalse(grants.authorized(pending, self.connection))
        pending_path = self.tmp / "pending.grants.json"
        grants.save(pending_path, pending)
        self.assertEqual(grants.load(pending_path), pending)
        activated = grants.load(pending_path)
        activated[self.connection["id"]]["pending"] = False
        grants.save(pending_path, activated)
        self.assertTrue(grants.authorized(grants.load(pending_path), self.connection))

        paused = {self.connection["id"]: dict(self.connection, paused=True)}
        self.assertTrue(grants.authorized(paused, self.connection, paused=True))
        # Revoking removes the record and is durable.
        path = self.tmp / "revoked.grants.json"
        grants.save(path, {self.connection["id"]: self.connection})
        grants.save(path, {})
        self.assertEqual(grants.load(path), {})
        self.assertFalse(grants.authorized(grants.load(path), self.connection))


if __name__ == "__main__":
    unittest.main()

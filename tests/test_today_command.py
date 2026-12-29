import io
import json
import sys
import types
import unicodedata
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from patchcue.cli import main, parser
from patchcue.core import Invalid

DAY = "2026-12-28"
AT = 1798444800  # 2026-12-28T08:00:00Z


def story(number=1, **changes):
    item = {
        "id": f"{number:024x}",
        "title": f"Harbor story {number}",
        "summary": f"Summary for story {number}.",
        "url": f"https://example.com/story-{number}",
        "source": "BBC News",
        "at": AT,
        "kind": "article",
    }
    item.update(changes)
    return item


def edition(*stories):
    return {"schema": 1, "day": DAY, "stories": list(stories)}


class FakeEdition:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.paths = []

    def cached(self, path):
        self.paths.append(path)
        if self.error is not None:
            raise self.error
        return self.result


@contextmanager
def fake_edition(result=None, error=None):
    fake = FakeEdition(result, error)
    module = types.ModuleType("patchcue.edition")
    module.cached = fake.cached
    with patch.dict(sys.modules, {"patchcue.edition": module}):
        yield fake


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main([str(part) for part in argv])
    return code, out.getvalue(), err.getvalue()


class TodayCommand(unittest.TestCase):
    def test_parser_exposes_today_options_and_defaults(self):
        args = parser().parse_args(["today", "--news-db", "custom.sqlite3", "--json"])
        self.assertEqual(args.command, "today")
        self.assertEqual(args.news_db, "custom.sqlite3")
        self.assertTrue(args.json)
        defaults = parser().parse_args(["today"])
        self.assertIsNone(defaults.news_db)
        self.assertFalse(defaults.json)

    def test_json_is_the_pure_portable_edition_and_uses_news_db(self):
        data = edition(
            story(1),
            story(2, title="Second headline — café", source="Quanta Magazine"),
        )
        with fake_edition(result=data) as fake:
            code, out, err = run_cli("today", "--news-db", "synthetic.sqlite3", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), data)
        self.assertEqual(list(json.loads(out)), ["schema", "day", "stories"])
        self.assertEqual(out.count("\n"), 1)
        self.assertTrue(out.isascii())
        self.assertEqual(fake.paths, [Path("synthetic.sqlite3")])

    def test_json_never_forwards_extra_or_private_fields(self):
        raw = story(1, note="SECRET-NOTE", reason="SECRET-REASON", keyword="SECRET-KEYWORD")
        raw["topics"] = ["world"]
        data = edition(raw)
        data["note"] = "SECRET-TOP"
        with fake_edition(result=data):
            code, out, err = run_cli("today", "--news-db", "db.sqlite3", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), edition(story(1)))
        self.assertNotIn("SECRET", out)

    def test_default_state_path_is_reused(self):
        default = Path("synthetic-data") / "PatchCue" / "news.sqlite3"
        with (
            patch("patchcue.sidebar.default_state_path", return_value=default) as finder,
            fake_edition(result=edition(story(1))) as fake,
        ):
            code, out, err = run_cli("today", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(fake.paths, [default])
        finder.assert_called_once_with()

    def test_terminal_is_plain_text_with_titles_summaries_sources_and_links(self):
        data = edition(
            story(1),
            story(
                2,
                title="Second headline",
                source="Quanta Magazine",
                url="https://example.com/second",
                summary="Second summary.",
                kind="video",
            ),
        )
        with fake_edition(result=data):
            code, out, err = run_cli("today", "--news-db", "db.sqlite3")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertIn("Dawnfold - A personal newspaper", out)
        self.assertIn("Edition for 2026-12-28 | 2 stories", out)
        self.assertIn("1. Harbor story 1", out)
        self.assertIn("2. Second headline", out)
        self.assertIn("Summary for story 1.", out)
        self.assertIn("Second summary.", out)
        self.assertIn("BBC News", out)
        self.assertIn("Quanta Magazine", out)
        self.assertIn("2026-12-28 08:00 UTC", out)
        self.assertIn("Video", out)
        self.assertIn("https://example.com/story-1", out)
        self.assertIn("https://example.com/second", out)
        self.assertLess(out.index("Harbor story 1"), out.index("Second headline"))

    def test_terminal_clips_controls_and_omits_unsafe_links(self):
        hostile = story(
            1,
            title="Safe\x1b[31m Red\x1b[0m\x07\r\nNext\u202eWord",
            summary="Read\x1b]8;;https://example.com/wrong\x07 this\x9b2J\u200b now",
            source="Pub\x1b[2J\u202esher",
            url="javascript:alert(1)",
            kind="article\x1b[0m",
        )
        with fake_edition(result=edition(hostile, story(2))):
            code, out, err = run_cli("today", "--news-db", "db.sqlite3")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        for forbidden in ("\x1b", "\x07", "\r", "\x9b", "\u202e", "\u200b"):
            self.assertNotIn(forbidden, out)
        for char in out:
            if char != "\n":
                self.assertFalse(unicodedata.category(char).startswith("C"), repr(char))
        self.assertIn("Safe Red NextWord", out)
        self.assertIn("Read this now", out)
        self.assertNotIn("javascript:", out)
        self.assertNotIn("example.com/wrong", out)
        self.assertIn("Link unavailable", out)
        self.assertEqual(out.count("Link unavailable"), 1)
        self.assertIn("Harbor story 2", out)

    def test_terminal_never_prints_unsafe_or_credential_links(self):
        links = (
            "javascript:alert(1)",
            "data:text/html,hi",
            "file:///C:/secret",
            "//example.com/story",
            "/local/path",
            "https://user:pass@example.com/x",
        )
        for url in links:
            with self.subTest(url=url), fake_edition(result=edition(story(1, url=url))):
                code, out, err = run_cli("today", "--news-db", "db.sqlite3")
                self.assertEqual(code, 0)
                self.assertEqual(err, "")
                self.assertNotIn(url, out)
                self.assertNotIn("C:/secret", out)
                self.assertIn("Link unavailable", out)

    def test_terminal_clips_overlong_fields(self):
        data = edition(story(1, title="A" * 5000, summary="B" * 5000, source="C" * 5000))
        with fake_edition(result=data):
            code, out, err = run_cli("today", "--news-db", "db.sqlite3")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertLess(len(out), 1600)
        self.assertIn("...", out)
        self.assertNotIn("A" * 241, out)
        self.assertNotIn("B" * 601, out)
        self.assertNotIn("C" * 121, out)

    def test_empty_edition_is_actionable_in_terminal(self):
        with fake_edition(result=edition()):
            code, out, err = run_cli("today", "--news-db", "db.sqlite3")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertIn("Dawnfold - A personal newspaper", out)
        self.assertIn("Edition for 2026-12-28 | 0 stories", out)
        self.assertIn("No stories are cached for this edition yet.", out)
        self.assertIn("dawnfold sidebar", out)
        self.assertIn("python -m patchcue sidebar", out)
        self.assertIn("--news-db", out)
        self.assertIn("dawnfold today", out)

    def test_empty_edition_is_pure_json(self):
        with fake_edition(result=edition()):
            code, out, err = run_cli("today", "--news-db", "db.sqlite3", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(out.strip(), '{"schema": 1, "day": "2026-12-28", "stories": []}')
        self.assertNotIn("sidebar", out)

    def test_json_fields_are_clipped_of_controls(self):
        data = edition(
            story(
                1,
                title="Bad\x1b[31m Title\x07",
                summary="Sum\x9b2J\u202e",
                source="S\x00ource",
            )
        )
        with fake_edition(result=data):
            code, out, err = run_cli("today", "--news-db", "db.sqlite3", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        parsed = json.loads(out)
        self.assertEqual(parsed["stories"][0]["title"], "Bad Title")
        self.assertEqual(parsed["stories"][0]["summary"], "Sum")
        self.assertEqual(parsed["stories"][0]["source"], "Source")
        for char in out:
            if char != "\n":
                self.assertFalse(unicodedata.category(char).startswith("C"), repr(char))

    def test_missing_database_is_discreet_and_json_stdout_stays_empty(self):
        for extra in ((), ("--json",)):
            with self.subTest(extra=extra), fake_edition(
                error=FileNotFoundError("C:/private/SECRET.sqlite3")
            ):
                code, out, err = run_cli("today", "--news-db", "missing.sqlite3", *extra)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("Dawnfold", err)
                self.assertIn("No cached edition was found.", err)
                self.assertIn("dawnfold sidebar", err)
                self.assertIn("python -m patchcue sidebar", err)
                self.assertNotIn("SECRET", err)
                self.assertNotIn("Traceback", err)

    def test_invalid_database_error_is_discreet(self):
        with fake_edition(error=Invalid("SECRET-RAW-DIAGNOSTIC")):
            code, out, err = run_cli("today", "--news-db", "broken.sqlite3")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("could not be read", err)
        self.assertIn("dawnfold sidebar", err)
        self.assertIn("python -m patchcue sidebar", err)
        self.assertNotIn("SECRET-RAW-DIAGNOSTIC", err)
        self.assertNotIn("Traceback", err)

    def test_unexpected_reader_error_is_discreet(self):
        with fake_edition(error=PermissionError("C:/private/SECRET.sqlite3")):
            code, out, err = run_cli("today", "--news-db", "locked.sqlite3", "--json")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("could not be read", err)
        self.assertIn("dawnfold sidebar", err)
        self.assertNotIn("SECRET", err)
        self.assertNotIn("Traceback", err)

    def test_malformed_or_future_edition_is_rejected_discreetly(self):
        broken = (
            None,
            {"schema": 2, "day": DAY, "stories": []},
            {"schema": True, "day": DAY, "stories": []},
            {"schema": 1, "day": "28-12-2026", "stories": []},
            {"schema": 1, "day": DAY, "stories": [{"title": "Missing fields"}]},
            {"schema": 1, "day": DAY, "stories": [{**story(1), "at": "yesterday"}]},
        )
        for value in broken:
            with self.subTest(value=repr(value)[:60]), fake_edition(result=value):
                code, out, err = run_cli("today", "--news-db", "db.sqlite3", "--json")
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("could not be read", err)
                self.assertNotIn("Traceback", err)

    def test_prior_commands_do_not_import_edition(self):
        with patch.dict(sys.modules, {"patchcue.edition": None}):
            code, out, err = run_cli("demo", "--scenario", "quiet", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out)["cards"], [])

    def test_today_without_reader_module_is_discreet(self):
        with patch.dict(sys.modules, {"patchcue.edition": None}):
            code, out, err = run_cli("today", "--news-db", "db.sqlite3")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("Dawnfold", err)
        self.assertIn("not available", err)
        self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()

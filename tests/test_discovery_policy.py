"""Synthetic policy checks for pure issue selection."""

import unittest

from patchcue import news, selection
from patchcue.news import DEFAULT_FEEDS, FEEDS, parse_feed, select_issue
from patchcue.selection import select_issue as pure_select_issue

NOW = 1_800_000_000


def story(number, topic, *, topics=None, title=None, source="quanta", at=None):
    return {
        "id": f"{number:024x}",
        "title": title or f"Item {number:08x}",
        "summary": "",
        "url": f"https://example.invalid/{number}",
        "source": source,
        "topics": list(topics or [topic]),
        "kind": "article",
        "at": NOW - number if at is None else at,
    }


def prefs(**changes):
    return {"topics": [], "muted": [], "keywords": [], "explore": 0, **changes}


class DiscoveryPolicyTests(unittest.TestCase):
    def test_social_sources_are_not_configured_or_collected(self):
        self.assertEqual(news.configured_feeds({"DAWNFOLD_X_BEARER_TOKEN": "synthetic"}), FEEDS)
        self.assertEqual(news.collect(["x-12345", "reddit-python"]), {})

    def test_reading_affinity_can_replace_an_ordinary_seat(self):
        issue = select_issue(
            [story(1, "economy"), story(2, "science")],
            prefs(), set(), NOW, affinity={"science": 2},
        )
        self.assertEqual(issue[0]["reason"], "reading")
        self.assertEqual(issue[0]["topic"], "science")

    def test_followup_is_prioritized_without_displacing_world_or_exploration(self):
        candidates = [
            story(1, "economy"),
            story(2, "science"),
            story(3, "world", source="bbc"),
            story(4, "technology", source="ars"),
        ]
        followup = {"000000000000000000000002": {
            "id": "000000000000000000000002", "title": "Earlier science",
            "url": "https://example.invalid/earlier",
        }}
        issue = select_issue(
            candidates, prefs(topics=["science"], explore=1), set(), NOW,
            world_slots=1, followups=followup,
        )
        self.assertEqual(issue[0]["id"], story(2, "science")["id"])
        self.assertEqual(issue[0]["followup"], followup[story(2, "science")["id"]])
        self.assertEqual(sum(item["reason"] == "world" for item in issue), 1)
        self.assertEqual(sum(item["reason"] == "explore" for item in issue), 1)
    def test_keyword_only_does_not_make_unrelated_feed_exploration(self):
        issue = select_issue(
            [story(1, "science", title="Codex ships a release"),
             story(2, "technology"), story(3, "culture", source="smithsonian")],
            prefs(keywords=["Codex"], explore=3), set(), NOW,
        )
        self.assertEqual(issue[0]["reason"], "keyword")
        self.assertIn("explore", {item["reason"] for item in issue[1:]})
        self.assertEqual(
            [item["discovery"] for item in issue if item["reason"] == "explore"],
            ["adjacent", "outside"],
        )

        no_match = select_issue(
            [story(4, "science"), story(5, "technology")],
            prefs(keywords=["absent"], explore=3), set(), NOW,
        )
        self.assertNotIn("explore", {item["reason"] for item in no_match})

    def test_light_prefers_adjacent_and_falls_back_to_outside(self):
        candidates = [story(1, "science"), story(2, "technology", source="ars"),
                      story(3, "culture", source="smithsonian")]
        issue = select_issue(candidates, prefs(topics=["science"], explore=1), set(), NOW)
        self.assertEqual(issue[1]["discovery"], "adjacent")

        issue = select_issue(
            [story(1, "science"), story(2, "culture", source="smithsonian")],
            prefs(topics=["science"], explore=1), set(), NOW,
        )
        self.assertEqual(issue[1]["discovery"], "outside")

    def test_medium_uses_cross_circle_when_available(self):
        candidates = [story(1, "science"), story(2, "technology", source="ars"),
                      story(3, "culture", source="smithsonian")]
        issue = select_issue(candidates, prefs(topics=["science"], explore=2), set(), NOW)
        self.assertEqual({item["discovery"] for item in issue if item["reason"] == "explore"},
                         {"adjacent", "outside"})

    def test_world_seats_remain_separate_and_filters_are_honored(self):
        candidates = [story(1, "science"), story(2, "world", source="bbc"),
                      story(3, "world", source="dw"), story(4, "culture", source="smithsonian"),
                      story(5, "science", title="blocked")]
        issue = select_issue(
            candidates, prefs(topics=["science"], explore=1), {story(5, "science", title="blocked")["id"]},
            NOW, world_slots=2,
        )
        self.assertEqual(sum(item["reason"] == "world" for item in issue), 2)
        self.assertEqual(sum(item["reason"] == "explore" for item in issue), 1)
        self.assertEqual(len({item["id"] for item in issue}), len(issue))

    def test_news_adapter_and_pure_function_have_same_result(self):
        candidates = [story(1, "science"), story(2, "technology", source="ars")]
        settings = prefs(topics=["science"], explore=1)
        self.assertEqual(
            select_issue(candidates, settings, set(), NOW),
            pure_select_issue(candidates, settings, set(), NOW, feeds=FEEDS),
        )

    def test_publisher_falls_back_for_an_unknown_source(self):
        self.assertEqual(selection.publisher({"source": "stale-source"}, FEEDS), "stale-source")

    def test_optional_github_release_feed_is_not_default_and_prefixes_project(self):
        self.assertIn("github-codex", FEEDS)
        self.assertNotIn("github-codex", DEFAULT_FEEDS)
        xml = """<feed xmlns="http://www.w3.org/2005/Atom">
          <title>Releases</title>
          <entry><title>v1.2.3</title>
            <link href="https://github.com/openai/codex/releases/tag/v1.2.3"/>
            <updated>2026-12-28T12:00:00Z</updated>
          </entry>
        </feed>"""
        parsed, = parse_feed("github-codex", xml)
        self.assertIn("OpenAI Codex", parsed["title"])
        self.assertEqual(parsed["at"], 1798459200)

    def test_github_release_sources_keep_ten_valid_releases(self):
        for key, repo in (
            ("github-codex", "openai/codex"),
            ("github-claude-code", "anthropics/claude-code"),
            ("github-opencode", "anomalyco/opencode"),
        ):
            entries = "".join(
                f"""<entry><title>v1.0.{number}</title>
                <link href="https://github.com/{repo}/releases/tag/v1.0.{number}"/>
                <updated>2026-12-28T12:00:00Z</updated></entry>"""
                for number in range(10)
            )
            parsed = parse_feed(key, f'<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>')
            self.assertEqual(len(parsed), 10)

    def test_github_release_links_are_repo_scoped_and_content_is_atom_fallback(self):
        xml = """<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><title></title>
            <link href="https://github.com/openai/codex/releases/tag/v1.0.0"/>
            <updated>2026-12-28T12:00:00Z</updated>
          </entry>
          <entry><title>v2.0.0-rc.1</title>
            <link href="https://github.com/openai/codex/releases/tag/v2.0.0-rc.1"/>
            <updated>2026-12-28T12:00:00Z</updated>
            <content type="html">&lt;p&gt;A &lt;em&gt;pre-release&lt;/em&gt; note.&lt;/p&gt;</content>
          </entry>
          <entry><title>wrong repo</title>
            <link href="https://github.com/other/project/releases/tag/v9.9.9"/>
            <updated>2026-12-28T12:00:00Z</updated>
          </entry>
          <entry><title>wrong path</title>
            <link href="https://github.com/openai/codex/releases/latest"/>
            <updated>2026-12-28T12:00:00Z</updated>
          </entry>
          <entry><title>external</title>
            <link href="https://example.invalid/openai/codex/releases/tag/v9.9.9"/>
            <updated>2026-12-28T12:00:00Z</updated>
          </entry>
        </feed>"""
        parsed, = parse_feed("github-codex", xml)
        self.assertEqual(parsed["title"], "OpenAI Codex: v2.0.0-rc.1")
        self.assertEqual(parsed["url"], "https://github.com/openai/codex/releases/tag/v2.0.0-rc.1")
        self.assertEqual(parsed["summary"], "A pre-release note.")

    def test_github_description_priority_remains_before_atom_content(self):
        xml = """<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><title>v3.0.0</title>
            <link href="https://github.com/openai/codex/releases/tag/v3.0.0"/>
            <updated>2026-12-28T12:00:00Z</updated>
            <summary>Summary wins</summary>
            <content>Content loses</content>
          </entry>
        </feed>"""
        parsed, = parse_feed("github-codex", xml)
        self.assertEqual(parsed["summary"], "Summary wins")

    def test_feed_parser_retains_existing_size_limit(self):
        entries = "".join(
            f"""<entry><title>v4.0.{number}</title>
            <link href="https://github.com/openai/codex/releases/tag/v4.0.{number}"/>
            <updated>2026-12-28T12:00:00Z</updated></entry>"""
            for number in range(46)
        )
        parsed = parse_feed("github-codex", f'<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>')
        self.assertEqual(len(parsed), 45)


if __name__ == "__main__":
    unittest.main()

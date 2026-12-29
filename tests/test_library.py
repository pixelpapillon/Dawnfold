import sqlite3
import unittest

from patchcue import library
from patchcue.core import DAY, Invalid


NOW = 1_800_000_000


def story(ident, *, title="Market update", summary="", at=NOW, source="former-feed",
          topics=("world",), kind="article"):
    return {
        "id": ident,
        "title": title,
        "summary": summary,
        "at": at,
        "url": f"https://example.org/{ident}",
        "source": source,
        "topics": list(topics),
        "kind": kind,
    }


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.indexed = library.initialize(self.conn)
        self.conn.commit()

    def search(self, indexed=None, **filters):
        return library.search(
            self.conn, filters, NOW, indexed=self.indexed if indexed is None else indexed
        )

    def test_get_keeps_public_fields_and_put_can_roll_back(self):
        original = story("saved-video", kind="video")
        library.put(self.conn, [{**original, "savedAt": NOW, "note": "private"}])
        self.assertEqual(library.get(self.conn, "saved-video"), original)
        self.assertEqual(self.search(query="private")["results"], [])
        self.conn.rollback()
        self.assertIsNone(library.get(self.conn, "saved-video"))
        self.assertEqual(self.search(query="Market")["results"], [])

    def test_initialize_is_idempotent_within_the_callers_transaction(self):
        library.put(self.conn, [story("uncommitted")])
        self.assertEqual(library.initialize(self.conn), self.indexed)
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()
        self.assertIsNone(library.get(self.conn, "uncommitted"))
        tables = {row[0] for row in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )}
        self.assertEqual(tables, library.TABLES if self.indexed else {"news_library"})

    def test_title_relevance_and_index_changes(self):
        library.put(self.conn, [
            story("headline", title="Climate bulletin", summary="Latest news", at=NOW - DAY),
            story("body", title="Morning bulletin", summary="Climate news"),
        ])
        self.assertEqual([hit["id"] for hit in self.search(query="climate")["results"]],
                         ["headline", "body"])
        library.put(self.conn, [story("headline", title="Health bulletin")])
        self.assertEqual([hit["id"] for hit in self.search(query="climate")["results"]], ["body"])
        self.conn.execute("DELETE FROM news_library WHERE id = ?", ("body",))
        self.assertFalse(self.search(query="climate")["results"])

    def test_literal_query_and_fallback(self):
        library.put(self.conn, [
            story("chinese", title="今日氣候新聞"),
            story("cpp", title="C++ release roundup"),
            story("c", title="C release roundup"),
            story("and", title="Fish and chips"),
            story("without-and", title="Fish chips"),
        ])
        for query, ident in [("氣候", "chinese"), ("C++ release", "cpp"), ("fish AND chips", "and")]:
            with self.subTest(query=query):
                for indexed in (self.indexed, False):
                    self.assertEqual(
                        [hit["id"] for hit in self.search(indexed=indexed, query=query)["results"]],
                        [ident],
                    )
        self.assertFalse(self.search(query='") OR title:*')["results"])

    def test_filters_page_and_stable_order(self):
        library.put(self.conn, [
            story(f"match-{i:02d}", topics=("politics", "world"), at=NOW - DAY)
            for i in range(23)
        ] + [
            story("too-old", at=NOW - 8 * DAY),
            story("other-source", source="different-feed"),
            story("partial", topics=("world-affairs",)),
        ])
        first = self.search(topic="world", source="former-feed", days=7)
        second = self.search(topic="world", source="former-feed", days=7, offset=20)
        self.assertTrue(first["hasMore"])
        self.assertFalse(second["hasMore"])
        self.assertEqual([hit["id"] for hit in first["results"] + second["results"]],
                         [f"match-{i:02d}" for i in range(23)])
        self.assertEqual(first["results"][0]["topic"], "world")
        self.assertEqual(first["results"][0]["reason"], "search")
        self.assertEqual(first["results"][0]["coverage"], [])
        self.assertEqual(self.search()["results"][0]["id"], "other-source")

    def test_stories_can_be_added_when_fts_is_unavailable_and_indexed_later(self):
        class Connection(sqlite3.Connection):
            enable_fts = False

            def execute(self, sql, parameters=()):
                if not self.enable_fts and "CREATE VIRTUAL TABLE" in sql:
                    raise sqlite3.OperationalError("no such module: fts5")
                return super().execute(sql, parameters)

        conn = sqlite3.connect(":memory:", factory=Connection)
        self.addCleanup(conn.close)
        if self.indexed:
            conn.enable_fts = True
            self.assertTrue(library.initialize(conn))
            conn.enable_fts = False
        self.assertFalse(library.initialize(conn))
        library.put(conn, [story("archive", title="Handcrafted furniture")])
        filters = {"query": "furniture"}
        fallback = library.search(conn, filters, NOW, indexed=False)
        self.assertEqual(fallback["results"][0]["id"], "archive")
        if self.indexed:
            conn.enable_fts = True
            self.assertTrue(library.initialize(conn))
            self.assertEqual(library.search(conn, filters, NOW, indexed=True), fallback)

    def test_invalid_requests(self):
        for filters in (
            {"query": 17}, {"query": "\0"}, {"query": "x" * 201}, {"days": True},
            {"days": 8}, {"offset": -1}, {"offset": 10_001}, {"topic": "x y"},
            {"source": []},
        ):
            with self.subTest(filters=filters), self.assertRaises(Invalid):
                self.search(**filters)


if __name__ == "__main__":
    unittest.main()

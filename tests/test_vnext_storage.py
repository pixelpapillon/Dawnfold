"""Regression tests for immutable article versions and timed observations."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from patchcue import backup, library, news
from patchcue.core import DAY, Invalid
from patchcue.sidebar import NEWS_DB_ID

NOW = 1_800_000_000
V3 = 3
STATE_SQL = "CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT);\n"
ARCHIVE_SQL = """CREATE TABLE news_library (
    rowid INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    at INTEGER NOT NULL,
    url TEXT NOT NULL,
    source TEXT NOT NULL,
    topics TEXT NOT NULL,
    kind TEXT NOT NULL
);\n"""
OBSERVATION_SQL = (
    "CREATE TABLE news_observation ("
    "id TEXT NOT NULL PRIMARY KEY, observed_at INTEGER NOT NULL);\n"
)


def story(ident, *, title="Market update", summary="", at=NOW, source="bbc",
          topics=("world",), kind="article", **extra):
    return {
        "id": ident,
        "title": title,
        "summary": summary,
        "at": at,
        "url": f"https://example.invalid/{ident}",
        "source": source,
        "topics": list(topics),
        "kind": kind,
        **extra,
    }


def observation_rows(conn):
    return dict(conn.execute(
        f"SELECT id, observed_at FROM {library.OBSERVATION_TABLE} ORDER BY id"
    ))


def table_exists(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone() is not None


def write_script(path, script, *, version=V3, app_id=NEWS_DB_ID):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(f"PRAGMA application_id = {int(app_id)}")
        conn.execute(f"PRAGMA user_version = {int(version)}")
        conn.executescript(script)
    return path


def write_v3_database(path, stories=(), *, state=None):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
        conn.execute(f"PRAGMA user_version = {V3}")
        library.initialize(conn)
        conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
        for key, value in (state or {}).items():
            conn.execute("INSERT INTO news_state VALUES (?, ?)", (key, json.dumps(value)))
        if stories:
            library.put(conn, stories, observed_at=NOW)
    return path


def write_archive_database(path, version, stories=(), *, observation=False):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
        conn.execute(f"PRAGMA user_version = {version}")
        conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute(ARCHIVE_SQL)
        conn.execute("CREATE INDEX news_library_recent ON news_library(at DESC, id)")
        if observation:
            conn.execute(library.OBSERVATION_SQL)
        for item in stories:
            conn.execute(
                "INSERT INTO news_library(id, title, summary, at, url, source, topics, kind) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (item["id"], item["title"], item["summary"], item["at"], item["url"],
                 item["source"], json.dumps(item["topics"]), item["kind"]),
            )
    return path


def rss_article(description, *, url="https://example.test/article", title="Feed report"):
    return (
        "<rss><channel><item>"
        f"<title>{title}</title><link>{url}</link>"
        "<pubDate>Mon, 28 Dec 2026 08:38:09 GMT</pubDate>"
        f"<description>{description}</description>"
        "</item></channel></rss>"
    )


class VersionObservationTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.indexed = library.initialize(self.conn)
        self.conn.commit()

    def test_immutable_versions_timed_observations_and_aba(self):
        ident = "a" * 24
        first = story(ident, title="Version A", summary="First copy",
                      summaryTruncated=True)
        library.put(self.conn, [first], observed_at=NOW)
        library.put(self.conn, [first], observed_at=NOW + 10)
        rows = library.observations(self.conn, ident)
        self.assertEqual(len(rows), 1)
        self.assertIsInstance(rows[0]["versionId"], int)
        self.assertEqual(rows[0]["observedAt"], NOW)
        self.assertEqual(rows[0]["lastSeen"], NOW + 10)
        self.assertEqual(rows[0]["firstSeen"], NOW)
        self.assertEqual(rows[0]["summaryTruncated"], True)
        self.assertEqual({key: rows[0][key] for key in library.FIELDS},
                         {key: first[key] for key in library.FIELDS})
        version_one = rows[0]["versionId"]

        second = story(ident, title="Version B", summary="Second copy",
                       at=NOW + 1, summaryTruncated=False)
        library.put(self.conn, [second], observed_at=NOW + 20)
        rows = library.observations(self.conn, ident)
        self.assertEqual([row["title"] for row in rows], ["Version B", "Version A"])
        self.assertEqual([row["observedAt"] for row in rows], [NOW + 20, NOW])
        self.assertEqual(len({row["versionId"] for row in rows}), 2)
        version_two = rows[0]["versionId"]

        library.put(self.conn, [first], observed_at=NOW + 30)
        rows = library.observations(self.conn, ident)
        self.assertEqual([row["title"] for row in rows],
                         ["Version A", "Version B", "Version A"])
        self.assertEqual([row["observedAt"] for row in rows],
                         [NOW + 30, NOW + 20, NOW])
        self.assertEqual(len({row["versionId"] for row in rows}), 3)
        self.assertEqual(rows[0]["versionId"], version_one + 2)
        self.assertNotIn(version_two, {rows[0]["versionId"], rows[2]["versionId"]})
        self.assertEqual(rows[0]["firstSeen"], NOW + 30)
        self.assertEqual(rows[0]["lastSeen"], NOW + 30)
        self.assertEqual(rows[2]["lastSeen"], NOW + 10)
        self.assertEqual(library.get(self.conn, ident),
                         {key: first[key] for key in library.FIELDS})

        versions = library.observed_versions(self.conn, NOW, NOW + 30)
        self.assertEqual([row["title"] for row in versions],
                         ["Version A", "Version B", "Version A"])
        self.assertEqual([row["observedAt"] for row in versions],
                         [NOW, NOW + 20, NOW + 30])
        self.assertEqual(len({row["versionId"] for row in versions}), 3)
        self.assertEqual(versions[2]["versionId"], rows[0]["versionId"])
        self.assertEqual(versions[0]["lastSeen"], NOW + 10)
        self.assertEqual({key: versions[0][key] for key in library.FIELDS},
                         {key: first[key] for key in library.FIELDS})

    def test_before_limit_and_repeated_refresh_do_not_duplicate_or_backdate(self):
        ident = "b" * 24
        library.put(self.conn, [story(ident, title="One")], observed_at=NOW + 100)
        library.put(self.conn, [story(ident, title="One")], observed_at=NOW + 50)
        rows = library.observations(self.conn, ident)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["observedAt"], rows[0]["lastSeen"]),
                         (NOW + 100, NOW + 100))
        library.put(self.conn, [story(ident, title="Two")], observed_at=NOW + 40)
        rows = library.observations(self.conn, ident)
        self.assertEqual([row["title"] for row in rows], ["One"])
        self.assertEqual(library.get(self.conn, ident)["title"], "One")
        self.assertEqual(rows[0]["observedAt"], NOW + 100)
        self.assertEqual(rows[0]["lastSeen"], NOW + 100)
        library.put(self.conn, [story(ident, title="Three")], observed_at=NOW + 200)
        self.assertEqual(
            [row["title"] for row in library.observations(self.conn, ident, limit=1)],
            ["Three"],
        )
        self.assertEqual(
            [row["title"] for row in library.observations(
                self.conn, ident, before=NOW + 200, limit=2)],
            ["One"],
        )
        self.assertEqual(library.observations(self.conn, ident, limit=0), [])
        with self.assertRaises(Invalid):
            library.observations(self.conn, ident, before=True)
        with self.assertRaises(Invalid):
            library.observations(self.conn, ident, limit=-1)

    def test_observe_false_is_unknown_and_later_observation_is_not_backdated(self):
        ident = "c" * 24
        old = story(ident, title="Migrated headline", at=NOW - 100)
        library.put(self.conn, [old], observed_at=NOW, observe=False)
        self.assertEqual(library.observations(self.conn, ident), [])
        self.assertIsNone(library.first_seen(self.conn, ident))
        self.assertEqual(observation_rows(self.conn), {})
        self.assertEqual(library.get(self.conn, ident), old)
        version_rows = self.conn.execute(
            f"SELECT material, published_at, summary_truncated FROM {library.VERSION_TABLE}"
        ).fetchall()
        self.assertEqual(len(version_rows), 1)
        self.assertIsNone(version_rows[0][2])
        library.put(self.conn, [old], observed_at=NOW + 500)
        rows = library.observations(self.conn, ident)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["observedAt"], NOW + 500)
        self.assertIsNone(rows[0]["summaryTruncated"])
        self.assertIsNone(library.first_seen(self.conn, ident))
        self.assertEqual(observation_rows(self.conn), {})

    def test_summary_truncated_unknown_and_caller_enrichment(self):
        ident = "d" * 24
        legacy = story(ident, title="Legacy metadata", summary="Plain summary")
        library.put(self.conn, [legacy], observed_at=NOW)
        row = library.observations(self.conn, ident)[0]
        self.assertIsNone(row["summaryTruncated"])
        version_one = row["versionId"]
        enriched = dict(legacy, summaryTruncated=False)
        library.put(self.conn, [enriched], observed_at=NOW + 5)
        row = library.observations(self.conn, ident)[0]
        self.assertNotEqual(row["versionId"], version_one)
        self.assertEqual(row["observedAt"], NOW + 5)
        self.assertEqual(row["lastSeen"], NOW + 5)
        self.assertIs(row["summaryTruncated"], False)
        old = library.observations(self.conn, ident, before=NOW + 5)
        self.assertEqual([version["versionId"] for version in old], [version_one])
        self.assertIsNone(old[0]["summaryTruncated"])
        changed = dict(legacy, summaryTruncated=True)
        library.put(self.conn, [changed], observed_at=NOW + 10)
        rows = library.observations(self.conn, ident)
        self.assertEqual(len(rows), 3)
        self.assertIs(rows[0]["summaryTruncated"], True)
        self.assertIs(rows[1]["summaryTruncated"], False)
        self.assertNotEqual(rows[0]["versionId"], rows[1]["versionId"])

    def test_dedup_across_feeds_keeps_stable_winner_and_source(self):
        ident = "e" * 24
        environment = story(ident, title="Same article", summary="Same body",
                            source="guardian-environment")
        society = story(ident, title="Same article", summary="Same body",
                        source="guardian-society")
        library.put(self.conn, [society, environment], observed_at=NOW)
        self.assertEqual(library.get(self.conn, ident)["source"], "guardian-environment")
        self.assertEqual(len(library.observations(self.conn, ident)), 2)
        rows = library.observations(self.conn, ident, source="guardian-environment")
        self.assertEqual(len(rows), 1)
        version_id = rows[0]["versionId"]
        library.put(self.conn, [environment, society], observed_at=NOW + 10)
        library.put(self.conn, [
            story(ident, title="Same article", summary="Same body", source="other-feed"),
        ], observed_at=NOW + 20)
        self.assertEqual(library.get(self.conn, ident)["source"], "guardian-environment")
        self.assertEqual(len(library.observations(self.conn, ident)), 3)
        rows = library.observations(self.conn, ident, source="guardian-environment")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["versionId"], version_id)
        self.assertEqual(rows[0]["observedAt"], NOW)
        self.assertEqual(rows[0]["lastSeen"], NOW + 10)
        self.assertEqual(library.observations(self.conn, ident, source="other-feed")[0]["lastSeen"],
                         NOW + 20)

        other = sqlite3.connect(":memory:")
        self.addCleanup(other.close)
        library.initialize(other)
        library.put(other, [environment, society], observed_at=NOW)
        library.put(other, [society, environment], observed_at=NOW + 10)
        self.assertEqual(library.get(other, ident)["source"], "guardian-environment")
        self.assertEqual(len(library.observations(other, ident)), 2)

    def test_prune_preserves_protected_editions_and_each_feeds_latest_version(self):
        ident = "f" * 24
        before = NOW - 65 * 86400
        for offset, title in enumerate(("Kept by edition", "Expired", "Present")):
            library.put(self.conn, [story(ident, title=title)], observed_at=before + offset)
        library.put(self.conn, [story(ident, title="Alternate edition", source="quanta")],
                    observed_at=before + 3)
        versions = library.observations(self.conn, ident, source="bbc")
        library.prune_versions(self.conn, NOW - 60 * 86400, protected=[versions[-1]["versionId"]])
        rows = library.observations(self.conn, ident)
        self.assertEqual([row["title"] for row in rows],
                         ["Alternate edition", "Present", "Kept by edition"])
        ids = {row[0] for row in self.conn.execute(f"SELECT version_id FROM {library.VERSION_TABLE}")}
        self.assertEqual(ids, {row["versionId"] for row in rows})

    def test_search_projection_and_fts_survive_version_history(self):
        ident = "f" * 24
        library.put(self.conn, [story(
            ident, title="Original observatory headline", summary="Original wording",
        )], observed_at=NOW)
        library.put(self.conn, [story(
            ident, title="Revised harbor headline", summary="Revised wording",
        )], observed_at=NOW + 100)
        for indexed in ((True, False) if self.indexed else (False,)):
            hit = library.search(self.conn, {"query": "Revised"}, NOW + 100,
                                 indexed=indexed)["results"][0]
            self.assertEqual(hit["id"], ident)
            self.assertEqual(set(hit), set(library.FIELDS) | {"topic", "reason", "coverage"})
            self.assertNotIn("summaryTruncated", hit)
            self.assertEqual(library.search(
                self.conn, {"query": "Original"}, NOW + 100, indexed=indexed)["results"],
                [],
            )
        if self.indexed:
            self.conn.execute(
                "INSERT INTO news_library_fts(news_library_fts) VALUES ('integrity-check')"
            )
        self.assertEqual(len(library.observations(self.conn, ident)), 2)

    def test_rollback_keeps_archive_versions_and_observations_coupled(self):
        ident = "g" * 24
        library.put(self.conn, [story(ident, title="Committed")], observed_at=NOW)
        self.conn.commit()
        library.put(self.conn, [
            story(ident, title="Uncommitted revision"),
            story("h" * 24, title="Uncommitted fresh"),
        ], observed_at=NOW + 100)
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()
        self.assertEqual(library.get(self.conn, ident)["title"], "Committed")
        self.assertIsNone(library.get(self.conn, "h" * 24))
        self.assertEqual(len(library.observations(self.conn, ident)), 1)
        self.assertEqual(library.observations(self.conn, ident)[0]["title"], "Committed")
        self.assertEqual(library.observations(self.conn, "h" * 24), [])
        self.assertEqual(observation_rows(self.conn), {ident: NOW})
        self.assertEqual(
            self.conn.execute(f"SELECT COUNT(*) FROM {library.VERSION_TABLE}").fetchone()[0],
            1,
        )

    def test_version_integrity_and_reference_validation(self):
        ident = "i" * 24
        library.put(self.conn, [story(ident, title="Integrity")], observed_at=NOW)
        version = self.conn.execute(
            f"SELECT version_id, content_hash, material FROM {library.VERSION_TABLE}"
        ).fetchone()
        version_id, digest, material = version
        changed = json.loads(material)
        changed["title"] = "Tampered"
        tampered = json.dumps(changed, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":"))
        self.conn.execute(
            f"UPDATE {library.VERSION_TABLE} SET material = ? WHERE version_id = ?",
            (tampered, version_id),
        )
        self.conn.commit()
        with self.assertRaises(Invalid):
            library.observations(self.conn, ident)
        with self.assertRaises(Invalid):
            library.observed_versions(self.conn, NOW, NOW)
        self.conn.execute(
            f"UPDATE {library.VERSION_TABLE} SET material = ?, content_hash = ? "
            "WHERE version_id = ?",
            (material, "0" * 64, version_id),
        )
        self.conn.commit()
        with self.assertRaises(Invalid):
            library.observations(self.conn, ident)
        self.conn.execute(
            f"UPDATE {library.VERSION_TABLE} SET content_hash = ?, published_at = ? "
            "WHERE version_id = ?",
            (digest, NOW - 1, version_id),
        )
        self.conn.commit()
        with self.assertRaises(Invalid):
            library.observations(self.conn, ident)
        self.conn.execute(
            f"UPDATE {library.VERSION_TABLE} SET published_at = ? WHERE version_id = ?",
            (NOW, version_id),
        )
        self.conn.execute(
            f"UPDATE {library.HISTORY_TABLE} SET article_id = ? WHERE version_id = ?",
            ("j" * 24, version_id),
        )
        self.conn.commit()
        with self.assertRaises(Invalid):
            library.observed_versions(self.conn, NOW, NOW)
        self.assertEqual(library.observations(self.conn, ident), [])

    def test_lazy_metadata_and_observations_when_fts_is_unavailable(self):
        class Connection(sqlite3.Connection):
            enable_fts = False

            def execute(self, sql, parameters=()):
                if not self.enable_fts and "CREATE VIRTUAL TABLE" in sql:
                    raise sqlite3.OperationalError("no such module: fts5")
                return super().execute(sql, parameters)

        conn = sqlite3.connect(":memory:", factory=Connection)
        self.addCleanup(conn.close)
        self.assertFalse(library.initialize(conn))
        self.assertFalse(table_exists(conn, library.VERSION_TABLE))
        library.put(conn, [story("k" * 24, title="No FTS archive")], observed_at=NOW)
        conn.commit()
        self.assertTrue(table_exists(conn, library.VERSION_TABLE))
        self.assertTrue(table_exists(conn, library.HISTORY_TABLE))
        rows = library.observations(conn, "k" * 24)
        self.assertEqual(rows[0]["observedAt"], NOW)
        self.assertEqual(rows[0]["title"], "No FTS archive")

    def test_legacy_archive_without_version_tables_returns_no_observations(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute(ARCHIVE_SQL)
        self.assertIsNone(library.first_seen(conn, "missing"))
        self.assertEqual(library.observations(conn, "missing"), [])
        self.assertEqual(library.observed_versions(conn, NOW, NOW + 10), [])


class ParserAndCollectionTests(unittest.TestCase):
    def test_parser_sets_summary_truncated_from_full_upstream_text(self):
        full = "x" * news.SUMMARY_LIMIT
        parsed, = news.parse_feed("bbc", rss_article(full))
        self.assertEqual(len(parsed["summary"]), news.SUMMARY_LIMIT)
        self.assertIs(parsed["summaryTruncated"], False)
        longer = "y" * (news.SUMMARY_LIMIT + 1)
        parsed, = news.parse_feed("bbc", rss_article(longer))
        self.assertEqual(len(parsed["summary"]), news.SUMMARY_LIMIT)
        self.assertTrue(parsed["summary"].endswith("…"))
        self.assertIs(parsed["summaryTruncated"], True)
        literal = "<p>Read “now…” and more</p>"
        parsed, = news.parse_feed("bbc", rss_article(literal))
        self.assertIn("…", parsed["summary"])
        self.assertIs(parsed["summaryTruncated"], False)
        duplicate_title = news.plain("Feed report", 100)
        parsed, = news.parse_feed("bbc", rss_article(duplicate_title))
        self.assertEqual(parsed["summary"], "")
        self.assertIs(parsed["summaryTruncated"], False)

    def test_collect_retains_each_feeds_observation_of_the_same_url(self):
        xml = rss_article("Shared public summary", url="https://example.test/shared")
        def transport(url):
            if "bbci" in url:
                return xml
            if "rss.dw.com" in url:
                return xml.replace(
                    "</channel>",
                    "<item><title>DW report</title>"
                    "<link>https://example.test/dw</link>"
                    "<pubDate>Mon, 28 Dec 2026 08:38:09 GMT</pubDate>"
                    "<description>Other public summary</description></item></channel>",
                )
            raise AssertionError(url)

        first = news.collect(["dw", "bbc"], transport)
        second = news.collect(["bbc", "dw"], transport)
        self.assertEqual(first, second)
        bbc = first["bbc"]
        dw = first["dw"]
        self.assertEqual([item["url"] for item in bbc], ["https://example.test/shared"])
        self.assertEqual(bbc[0]["source"], "bbc")
        self.assertEqual([item["url"] for item in dw],
                         ["https://example.test/shared", "https://example.test/dw"])
        self.assertEqual(dw[0]["source"], "dw")
        self.assertEqual(bbc[0]["id"], dw[0]["id"])
        self.assertIs(bbc[0]["summaryTruncated"], False)
        self.assertIs(dw[0]["summaryTruncated"], False)


class BackupV3Tests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)

    def test_v3_backup_roundtrip_preserves_versions_observations_and_fts(self):
        path = self.tmp / "news.sqlite3"
        ident = "v" * 24
        first = story(ident, title="Bridge closed report", summary="Closed summary",
                      at=NOW - DAY, summaryTruncated=False)
        second = dict(first, title="Bridge reopened report", summary="Opened summary",
                      summaryTruncated=True)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
            conn.execute(f"PRAGMA user_version = {V3}")
            library.initialize(conn)
            conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO news_state VALUES ('note', ?)",
                         (json.dumps("kept"),))
            library.put(conn, [first], observed_at=NOW)
            library.put(conn, [first], observed_at=NOW + 10)
            library.put(conn, [second], observed_at=NOW + 20)
        backup_path = self.tmp / "backup.sqlite3"
        backup.backup(path, backup_path)
        backup.validate(backup_path, NEWS_DB_ID, V3)
        restored_path = self.tmp / "restored.sqlite3"
        backup.restore(restored_path, backup_path, NEWS_DB_ID, V3)
        backup.validate(restored_path, NEWS_DB_ID, V3)
        with closing(sqlite3.connect(restored_path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], V3)
            self.assertEqual(observation_rows(conn), {ident: NOW})
            self.assertEqual(library.first_seen(conn, ident), NOW)
            rows = library.observations(conn, ident)
            self.assertEqual([row["title"] for row in rows],
                             ["Bridge reopened report", "Bridge closed report"])
            self.assertEqual([row["observedAt"] for row in rows], [NOW + 20, NOW])
            self.assertEqual(rows[1]["lastSeen"], NOW + 10)
            self.assertIs(rows[1]["summaryTruncated"], False)
            versions = library.observed_versions(conn, NOW, NOW + 20)
            self.assertEqual([row["title"] for row in versions],
                             ["Bridge closed report", "Bridge reopened report"])
            self.assertEqual(
                [hit["id"] for hit in library.search(
                    conn, {"query": "reopened"}, NOW + 20, indexed=True)["results"]],
                [ident],
            )
            conn.execute(
                "INSERT INTO news_library_fts(news_library_fts) VALUES ('integrity-check')"
            )

    def test_v2_migration_preserves_first_seen_and_does_not_backdate(self):
        path = self.tmp / "legacy-v2.sqlite3"
        ident = "w" * 24
        old = story(ident, title="Old archived title", at=NOW - 400)
        write_archive_database(path, 2, [old], observation=True)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(
                f"INSERT INTO {library.OBSERVATION_TABLE}(id, observed_at) VALUES (?, ?)",
                (ident, NOW - 300),
            )
        backup.validate(path, NEWS_DB_ID, V3)
        target = self.tmp / "migrated.sqlite3"
        backup.restore(target, path, NEWS_DB_ID, V3)
        backup.validate(target, NEWS_DB_ID, V3)
        with closing(sqlite3.connect(target)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], V3)
            self.assertEqual(library.get(conn, ident), old)
            self.assertEqual(library.first_seen(conn, ident), NOW - 300)
            self.assertEqual(library.observations(conn, ident), [])
            self.assertEqual(library.observed_versions(conn, NOW - 1000, NOW), [])
            versions = conn.execute(
                f"SELECT material, summary_truncated FROM {library.VERSION_TABLE}"
            ).fetchall()
            self.assertEqual(len(versions), 1)
            self.assertIsNone(versions[0][1])
        with closing(sqlite3.connect(target)) as conn, conn:
            updated = dict(old, title="Current observed title")
            library.put(conn, [updated], observed_at=NOW + 100)
            self.assertEqual(library.first_seen(conn, ident), NOW - 300)
            rows = library.observations(conn, ident)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["title"], "Current observed title")
            self.assertEqual(rows[0]["observedAt"], NOW + 100)
            self.assertEqual(library.observations(conn, ident)[0]["lastSeen"], NOW + 100)
            hist = conn.execute(
                f"SELECT MIN(observed_at), MAX(observed_at) FROM {library.HISTORY_TABLE}"
            ).fetchone()
            self.assertEqual(hist, (NOW + 100, NOW + 100))

    def test_partial_v2_backup_without_observation_semantics(self):
        path = self.tmp / "partial-v2.sqlite3"
        ident = "p" * 24
        old = story(ident, title="Partial old archive", at=NOW - 200)
        write_archive_database(path, 2, [old], observation=False)
        backup.validate(path, NEWS_DB_ID, V3)
        target = self.tmp / "partial-restored.sqlite3"
        backup.restore(target, path, NEWS_DB_ID, V3)
        backup.validate(target, NEWS_DB_ID, V3)
        with closing(sqlite3.connect(target)) as conn:
            self.assertEqual(observation_rows(conn), {})
            self.assertIsNone(library.first_seen(conn, ident))
            self.assertEqual(library.first_seen_map(conn), {ident: None})
            self.assertEqual(library.observations(conn, ident), [])
            self.assertEqual(library.get(conn, ident), old)
            self.assertEqual(
                conn.execute(f"SELECT COUNT(*) FROM {library.VERSION_TABLE}").fetchone()[0],
                1,
            )
            self.assertEqual(
                conn.execute(f"SELECT COUNT(*) FROM {library.HISTORY_TABLE}").fetchone()[0],
                0,
            )

    def test_v1_restore_imports_unknown_versions_without_observations(self):
        path = self.tmp / "before-install.sqlite3"
        cached = story("x" * 24, title="Legacy cached", at=NOW - 120)
        saved = story("y" * 24, title="Legacy saved", source="dw", at=NOW - 240)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
            conn.execute("PRAGMA user_version = 1")
            conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
            conn.executemany("INSERT INTO news_state VALUES (?, ?)", [
                ("cache", json.dumps({"bbc": {"stories": [cached]}})),
                ("saved", json.dumps({saved["id"]: saved})),
            ])
        backup.validate(path, NEWS_DB_ID, V3)
        target = self.tmp / "from-v1.sqlite3"
        backup.restore(target, path, NEWS_DB_ID, V3)
        backup.validate(target, NEWS_DB_ID, V3)
        with closing(sqlite3.connect(target)) as conn:
            self.assertEqual(observation_rows(conn), {})
            self.assertIsNone(library.first_seen(conn, cached["id"]))
            self.assertIsNone(library.first_seen(conn, saved["id"]))
            self.assertEqual(library.observations(conn, cached["id"]), [])
            self.assertEqual(library.get(conn, cached["id"]), cached)
            self.assertEqual(library.get(conn, saved["id"]), saved)
            self.assertEqual(
                conn.execute(f"SELECT COUNT(*) FROM {library.HISTORY_TABLE}").fetchone()[0],
                0,
            )
            self.assertEqual(
                conn.execute(
                    f"SELECT COUNT(*) FROM {library.VERSION_TABLE} "
                    "WHERE summary_truncated IS NULL"
                ).fetchone()[0],
                2,
            )

    def test_strict_v3_schema_accepts_optional_metadata_and_rejects_forgeries(self):
        root = self.tmp / "guard"
        root.mkdir()
        state = (STATE_SQL + ARCHIVE_SQL).replace(";\n", ";\n")
        version_sql = library.VERSION_SQL.strip() + ";\n"
        history_sql = library.HISTORY_SQL.strip() + ";\n"
        full = state + OBSERVATION_SQL + version_sql + history_sql

        def validate_script(label, script, *, version=V3, expect_valid=False):
            path = root / f"{label}.sqlite3"
            write_script(path, script, version=version)
            if expect_valid:
                backup.validate(path, NEWS_DB_ID, V3)
            else:
                with self.assertRaises(Invalid):
                    backup.validate(path, NEWS_DB_ID, V3)

        validate_script("minimal-v3", state, expect_valid=True)
        validate_script("observation-v3", state + OBSERVATION_SQL, expect_valid=True)
        validate_script("full-v3", full, expect_valid=True)
        validate_script("legacy-v2-with-vnext", full, version=2)
        variants = (
            ("version-extra-column", full.replace(
                "summary_truncated INTEGER", "summary_truncated INTEGER, extra TEXT")),
            ("version-no-primary-key", full.replace(
                "version_id INTEGER PRIMARY KEY", "version_id INTEGER")),
            ("version-check", full.replace(
                "summary_truncated INTEGER",
                "summary_truncated INTEGER CHECK (summary_truncated IN (0, 1))")),
            ("history-wrong-type", full.replace(
                "observed_at INTEGER NOT NULL", "observed_at TEXT NOT NULL")),
            ("history-no-not-null", full.replace(
                "last_seen INTEGER NOT NULL", "last_seen INTEGER")),
            ("history-only-version", state + OBSERVATION_SQL + version_sql),
            ("version-only-history", state + OBSERVATION_SQL + history_sql),
            ("version-extra-index", full +
             "CREATE INDEX version_extra ON news_library_version(id);\n"),
            ("history-extra-index", full +
             "CREATE INDEX history_extra ON news_library_observation(article_id);\n"),
            ("version-trigger", full +
             "CREATE TRIGGER version_trigger AFTER INSERT ON news_library_version "
             "BEGIN DELETE FROM news_library_version; END;\n"),
            ("history-trigger", full +
             "CREATE TRIGGER history_trigger AFTER INSERT ON news_library_observation "
             "BEGIN DELETE FROM news_library_observation; END;\n"),
            ("forged-view", full +
             "CREATE VIEW version_view AS SELECT * FROM news_library_version;\n"),
            ("extra-table", full + "CREATE TABLE extra_version_table (value TEXT);\n"),
            ("without-rowid", full.replace(
                "CREATE TABLE IF NOT EXISTS news_library_version (",
                "CREATE TABLE IF NOT EXISTS news_library_version (",
            ).replace(
                "        summary_truncated INTEGER\n    )",
                "        summary_truncated INTEGER\n    ) WITHOUT ROWID",
            )),
        )
        for index, (label, script) in enumerate(variants, start=1):
            with self.subTest(label):
                validate_script(f"forged-{index:02d}-{label}", script)

        orphan_script = full + (
            "INSERT INTO news_library_version("
            "version_id, id, content_hash, material, published_at, summary_truncated"
            ") VALUES (1, 'a', 'hash', '{}', 1, NULL);\n"
            "INSERT INTO news_library_observation("
            "observation_id, article_id, version_id, observed_at, last_seen"
            ") VALUES (1, 'b', 1, 1, 1);\n"
        )
        validate_script("orphan-version-article", orphan_script)
        missing_script = full + (
            "INSERT INTO news_library_observation("
            "observation_id, article_id, version_id, observed_at, last_seen"
            ") VALUES (1, 'a', 99, 1, 1);\n"
        )
        validate_script("orphan-version-id", missing_script)

    def test_v3_corrupt_material_is_rejected_by_validation_and_reads(self):
        path = write_v3_database(self.tmp / "corrupt.sqlite3", [story("z" * 24)])
        backup.validate(path, NEWS_DB_ID, V3)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(f"UPDATE {library.VERSION_TABLE} SET material = ?", ("{}",))
        with self.assertRaises(Invalid):
            backup.validate(path, NEWS_DB_ID, V3)
        with closing(sqlite3.connect(path)) as conn:
            with self.assertRaises(Invalid):
                library.observations(conn, "z" * 24)
            with self.assertRaises(Invalid):
                library.observed_versions(conn, NOW, NOW)


if __name__ == "__main__":
    unittest.main()

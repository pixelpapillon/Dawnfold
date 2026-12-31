"""Offline, read-only evaluation by publication or observed edition history."""

import argparse
import json
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta
from datetime import time as clock
from pathlib import Path

from . import library, selection
from .core import DAY, Invalid
from .news import FEEDS, ISSUE_SIZE, WORLD_SLOTS, group_stories, publisher, select_issue
from .publication import prior_coverage
from .sidebar import DEFAULTS, NEWS_DB_ID

PROFILES = {
    "culture": (["culture", "society"], ["technology"], ["museum"]),
    "science": (["science", "climate"], ["economy"], ["telescope"]),
    "world": (["world", "economy"], ["culture"], ["election"]),
}
HORIZON_DAYS = 30
WINDOW_DAYS = 7
LOAD_DAYS = HORIZON_DAYS + WINDOW_DAYS + 1
READ_PER_DAY = 3
STRATA = ("empty", "sparse", "ample")
ISSUE_FIELDS = (
    "days", "empty_days", "full_days", "partial_days", "articles",
    "first_seen", "repeated_unread", "exploration", "keyword_matches",
)
SUPPLY_FIELDS = ("window_articles", "distinct_events")
STAT_FIELDS = ISSUE_FIELDS + SUPPLY_FIELDS
SUPPLY_DEFINITION = {
    "basis": "raw archive candidates before topic mutes and read state",
    "unit": (
        "distinct grouped events returned by group_stories() in a checkpoint's 7-day "
        "archive window"
    ),
    "empty": "0",
    "sparse": f"1-{ISSUE_SIZE - 1}",
    "ample": f"{ISSUE_SIZE}+",
    "window_articles": "distinct candidate article IDs in the same 7-day window",
    "repeated_event_rate": (
        "1 - (sum of distinct_events / sum of window_articles) over the checkpoints "
        "in the row; 0 when window_articles is 0"
    ),
    "mean_distinct_events_per_day": "distinct_events / days",
}
SELECTABLE_SUPPLY_DEFINITION = {
    "basis": (
        "selectable candidates after topic mutes and previously-read exclusion, sorted "
        "and grouped with the same call as select_issue()"
    ),
    "unit": "distinct grouped events available to the selector in a checkpoint's 7-day window",
    "empty": "0",
    "sparse": f"1-{ISSUE_SIZE - 1}",
    "ample": f"{ISSUE_SIZE}+",
    "window_articles": "distinct selectable candidate article IDs in the same window",
    "repeated_event_rate": (
        "1 - (sum of distinct_events / sum of window_articles) over the checkpoints "
        "in the row; 0 when window_articles is 0"
    ),
    "mean_distinct_events_per_day": "distinct_events / days",
}
EXPLORATION_SCHEMA = 1
EDITION_ROLES = ("world", "focus", "explore", "regular")
EXPLORATION_SECTIONS = (
    "follow_retention", "world_coverage", "general_coverage", "near_discovery", "outside_yield",
    "alternate_coverage", "repeated_exposure",
)
EXPLORATION_DEFINITIONS = {
    "unit": (
        "Counts cover shown article occurrences in one profile cell (profile x exploration "
        "level) across the same 30 UTC checkpoints as profiles; shares use shown articles "
        "as the denominator."
    ),
    "follow_retention": (
        "Shown articles with reason == 'follow' (directly followed topics). Keyword matches, "
        "near/outside exploration, and edition items are not counted; this is not reader "
        "retention or a relevance judgment."
    ),
    "world_coverage": (
        "Stories in world positions. Publication-timeline replays also count world supply "
        "used to fill a sparse issue."
    ),
    "general_coverage": (
        "General, reading-interest, recurring-interest and project articles in ordinary positions."
    ),
    "near_discovery": (
        "Shown articles with reason == 'explore' and discovery == 'adjacent': a topic in "
        "TOPIC_NEIGHBORS of a followed topic."
    ),
    "outside_yield": (
        "Shown articles with reason == 'explore' and discovery == 'outside': topics outside "
        "followed topics and their configured TOPIC_NEIGHBORS. Reported separately from near "
        "discovery and alternate coverage."
    ),
    "alternate_coverage": (
        "Shown articles whose group_stories() coverage list is non-empty (other-publisher "
        "reports on the same title-grouped story, at most two entries). alternate_entries "
        "sums list lengths; distinct_publishers counts publisher(entry) brands in those entries."
    ),
    "repeated_exposure": (
        "Shown article occurrences whose article ID appeared in an earlier issue of the same "
        "cell and was not read (baseline repeated_unread); distinct_articles counts unique "
        "IDs. It does not count same-event repeats from different article IDs."
    ),
    "shares": (
        "share_of_articles = articles / shown articles, rounded to 4 decimals, or 0.0 when "
        "there are no shown articles (empty-denominator sentinel, not a measured zero). "
        "days_with_any counts checkpoints with at least one matching article."
    ),
}
EXPLORATION_LIMITS = {
    "labels": "No relevance, usefulness, click, or stance annotation exists in the replay.",
    "reader": (
        "The synthetic reader marks only the first three shown articles read each day; no "
        "skip, less, saved, project, or assistant-activity feedback is simulated."
    ),
    "inference": (
        "Publisher brands and coverage presence are structural facts only. No ideology, "
        "viewpoint, stance, or causal effect is inferred or computed."
    ),
    "thresholds": (
        "No production thresholds are set; 30 overlapping checkpoints and small or synthetic "
        "denominators are directional, not independent samples."
    ),
}
EXPLORATION_CAVEAT = (
    "Exploration fields are additive descriptive counters over the same baseline replay "
    "issues, not relevance, usefulness, satisfaction, ideology, or causal estimates. Follow "
    "retention counts only shown articles with reason == 'follow'; keyword matches and "
    "exploration fill other slots. Near discovery (configured neighbor topics), outside "
    "yield (unfollowed topics), and alternate coverage (other-publisher links from the "
    "title-based group_stories() helper) are separate structural constructs and are not "
    "viewpoint or perspective labels. Publisher names are feed brands, not political "
    "positions. Repeated exposure counts the same article ID shown again while unread, not "
    "recurring events from different IDs. Zero-article shares are 0.0 sentinels."
)
CAVEAT = (
    "Snapshot-only replay: an article appears here only if the supplied Dawnfold archive "
    "already collected it. Days or feeds with no article may reflect quiet publication "
    "days, disabled or opt-in feeds, collection gaps (time away, failed or rolling feeds, "
    "retention), or archive coverage limits; this replay does not read news_state "
    "preferences, so enabled/disabled feeds and fetch failures are not distinguished. "
    "Top-level articles, publication_days, days_without_articles and availability cover "
    "the 30-day UTC calendar window [start, now]; profile replay windows also use up to "
    "7 days of prior lookback so early checkpoints keep a full 7-day candidate window. "
    "Calendar days use UTC, while the live sidebar uses local dates, so day assignment "
    "can differ around local midnight and DST. Metrics describe this snapshot and are "
    "not an estimate of real-world news supply."
)
SAMPLING_CAVEAT = (
    "The 30 checkpoints are consecutive UTC days evaluated over overlapping rolling "
    "7-day candidate windows, so adjacent observations share most candidates and are "
    "serially autocorrelated, not 30 independent samples. Per-stratum day counts can be "
    "small (including zero), the current day is a partial checkpoint at now, and the "
    "reader model marks the first three selected articles read each day without hidden, "
    "skip, less, or assistant-activity feedback. Treat differences as directional only."
)


def timeline(now):
    """Return the 30 UTC calendar-day checkpoints and the window start for ``now``."""
    today = datetime.fromtimestamp(now, UTC).date()
    checkpoints = [
        int(
            datetime.combine(
                today - timedelta(days=offset), clock(23, 59, 59), tzinfo=UTC
            ).timestamp()
        )
        for offset in range(HORIZON_DAYS - 1, 0, -1)
    ]
    checkpoints.append(now)
    start = int(
        datetime.combine(
            today - timedelta(days=HORIZON_DAYS - 1), clock.min, tzinfo=UTC
        ).timestamp()
    )
    return checkpoints, start, today


def _archive(path, end, since=None, *, observed=False, history=False):
    source = Path(path)
    if not source.is_file():
        raise Invalid("Choose a Dawnfold database.")
    oldest = end - LOAD_DAYS * DAY if since is None else since
    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            if conn.execute("PRAGMA application_id").fetchone()[0] != NEWS_DB_ID:
                raise Invalid("Choose a Dawnfold database.")
            if observed:
                conn.execute("BEGIN")
                versioned = history and (
                    library._table_exists(conn, library.VERSION_TABLE)
                    or library._table_exists(conn, library.HISTORY_TABLE)
                )
                versions = library.observed_versions(conn, max(0, oldest), end) if versioned else None
                has_observations = library._observations_exist(conn)
                stamp = "o.observed_at" if has_observations else "NULL"
                join = "LEFT JOIN news_observation o ON o.id = a.id" if has_observations else ""
                rows = conn.execute(f"""
                    SELECT a.id, a.title, a.summary, a.at, a.url, a.source, a.topics, a.kind, {stamp}
                    FROM news_library a {join}
                    WHERE a.at >= ? AND a.at <= ? ORDER BY a.at, a.id
                """, (oldest, end))
                articles = [dict(library.story_from_row(row[:8]), observed_at=row[8])
                            for row in rows if row[5] in FEEDS]
                if versions is not None:
                    versions = [item for item in versions if item["source"] in FEEDS]
                return articles, versions
            rows = conn.execute("""
                SELECT id, title, summary, at, url, source, topics, kind
                FROM news_library WHERE at >= ? AND at <= ? ORDER BY at, id
            """, (oldest, end))
            return [library.story_from_row(row) for row in rows if row[5] in FEEDS], None
    except sqlite3.DatabaseError as error:
        raise Invalid("Choose a Dawnfold database.") from error


def archive(path, end, since=None, *, observed=False):
    """Load the current article projection for compatibility with existing callers."""
    return _archive(path, end, since, observed=observed)[0]


def _version_windows(versions, checkpoints):
    """Project the latest version per article and feed at each requested cutoff."""
    timed = [
        (item.get("observedAt", item.get("observed_at")),
         item.get("observationId", order), item)
        for order, item in enumerate(versions)
    ]
    ordered = sorted(
        (entry for entry in timed if type(entry[0]) is int and entry[0] >= 0),
        key=lambda entry: entry[:2],
    )
    latest = {}
    windows = {}
    index = 0
    for cutoff in sorted(set(checkpoints)):
        while index < len(ordered) and ordered[index][0] <= cutoff:
            item = ordered[index][2]
            latest[item["id"], item["source"]] = item
            index += 1
        windows[cutoff] = [
            item for item in latest.values()
            if cutoff - WINDOW_DAYS * DAY <= item["at"] <= cutoff
        ]
    return windows, latest


def _new_tally():
    return {
        **dict.fromkeys(STAT_FIELDS, 0),
        "topics": set(),
        "sources": set(),
        "publishers": Counter(),
    }


def _share(count, total):
    return round(count / total, 4) if total else 0.0


def _concentration(counts, total):
    if not total or not counts:
        return {
            "publishers": 0,
            "top_publisher_share": 0.0,
            "top_two_publisher_share": 0.0,
            "publisher_hhi": 0.0,
        }
    values = sorted(counts.values(), reverse=True)
    return {
        "publishers": len(counts),
        "top_publisher_share": _share(values[0], total),
        "top_two_publisher_share": _share(sum(values[:2]), total),
        "publisher_hhi": round(
            sum((value / total) ** 2 for value in counts.values()), 4
        ),
    }


def _metrics(tally):
    result = {field: tally[field] for field in STAT_FIELDS}
    result["topics"] = len(tally["topics"])
    result["sources"] = len(tally["sources"])
    result.update(_concentration(tally["publishers"], tally["articles"]))
    result["repeated_event_rate"] = _share(
        tally["window_articles"] - tally["distinct_events"], tally["window_articles"]
    )
    result["mean_distinct_events_per_day"] = _share(
        tally["distinct_events"], tally["days"]
    )
    return result


def _groups(candidates):
    return group_stories(sorted(candidates, key=lambda story: (-story["at"], story["id"])))


def _stratum(events):
    if events == 0:
        return "empty"
    return "sparse" if events < ISSUE_SIZE else "ample"


def _supply_stratum(candidates):
    """Classify one checkpoint's raw archive supply by distinct event groups."""
    return _stratum(len(_groups(candidates)))


def _selectable_candidates(candidates, muted, read):
    mute = set(muted)
    return [
        item for item in candidates
        if not mute.intersection(item["topics"]) and item["id"] not in read
    ]


def _add_issue(tally, issue, ids, seen, explored, matched, articles, events):
    tally["days"] += 1
    tally["empty_days"] += not issue
    tally["full_days"] += len(issue) == ISSUE_SIZE
    tally["partial_days"] += 0 < len(issue) < ISSUE_SIZE
    tally["articles"] += len(issue)
    tally["first_seen"] += len(ids - seen)
    tally["repeated_unread"] += len(ids & seen)
    tally["exploration"] += explored
    tally["keyword_matches"] += matched
    tally["window_articles"] += articles
    tally["distinct_events"] += events
    tally["topics"].update(item["topic"] for item in issue)
    tally["sources"].update(item["source"] for item in issue)
    tally["publishers"].update(publisher(item) for item in issue)


def _new_exploration():
    return {
        "articles": 0,
        "follow": 0, "world": 0, "world_days": 0,
        "follow_days": 0, "general": 0, "general_days": 0,
        "near": 0,
        "near_days": 0,
        "outside": 0,
        "outside_days": 0,
        "alternate": 0,
        "alternate_days": 0,
        "alternate_entries": 0,
        "alternate_publishers": set(),
        "repeated": 0,
        "repeated_days": 0,
        "repeated_ids": set(),
        "roles": Counter(),
    }


def _record_exploration(details, issue, seen):
    details["articles"] += len(issue)
    follow = world = general = near = outside = alternate = repeated = 0
    for item in issue:
        reason = item.get("reason")
        role = item.get("role")
        if role in EDITION_ROLES:
            details["roles"][role] += 1
        if role == "world" or (role is None and (
            reason == "world" or (reason == "edition" and item.get("topic") == "world")
        )):
            world += 1
        elif role == "explore" or reason == "explore":
            if item.get("discovery") == "adjacent":
                near += 1
            elif item.get("discovery") == "outside":
                outside += 1
        elif reason == "follow":
            follow += 1
        elif reason in {"edition", "reading", "recurring", "project"}:
            general += 1
        if item["id"] in seen:
            repeated += 1
            details["repeated_ids"].add(item["id"])
        coverage = item.get("coverage") or ()
        if coverage:
            alternate += 1
            details["alternate_entries"] += len(coverage)
            for entry in coverage:
                details["alternate_publishers"].add(publisher(entry))
    details["follow"] += follow
    details["world"] += world
    details["world_days"] += world > 0
    details["general"] += general
    details["general_days"] += general > 0
    details["near"] += near
    details["outside"] += outside
    details["alternate"] += alternate
    details["repeated"] += repeated
    details["follow_days"] += follow > 0
    details["near_days"] += near > 0
    details["outside_days"] += outside > 0
    details["alternate_days"] += alternate > 0
    details["repeated_days"] += repeated > 0


def _exploration_view(details):
    articles = details["articles"]
    return {
        "follow_retention": {
            "articles": details["follow"],
            "share_of_articles": _share(details["follow"], articles),
            "days_with_any": details["follow_days"],
        },
        "world_coverage": {
            "articles": details["world"],
            "share_of_articles": _share(details["world"], articles),
            "days_with_any": details["world_days"],
        },
        "general_coverage": {
            "articles": details["general"],
            "share_of_articles": _share(details["general"], articles),
            "days_with_any": details["general_days"],
        },
        "near_discovery": {
            "articles": details["near"],
            "share_of_articles": _share(details["near"], articles),
            "days_with_any": details["near_days"],
        },
        "outside_yield": {
            "articles": details["outside"],
            "share_of_articles": _share(details["outside"], articles),
            "days_with_any": details["outside_days"],
        },
        "alternate_coverage": {
            "articles": details["alternate"],
            "share_of_articles": _share(details["alternate"], articles),
            "alternate_entries": details["alternate_entries"],
            "distinct_publishers": len(details["alternate_publishers"]),
            "days_with_any": details["alternate_days"],
        },
        "repeated_exposure": {
            "articles": details["repeated"],
            "share_of_articles": _share(details["repeated"], articles),
            "distinct_articles": len(details["repeated_ids"]),
            "days_with_any": details["repeated_days"],
        },
    }


def _count_events(candidates):
    return len(_groups(candidates))


def _simulate_core(
    stories, checkpoints, preferences, context=None, *,
    count_events=_count_events, details=False, observed_only=False, version_windows=None,
):
    read, seen = set(), set()
    seen_versions = set()
    editions = {}
    totals = _new_tally()
    strata = {name: _new_tally() for name in STRATA}
    selectable_totals = _new_tally()
    selectable_strata = {name: _new_tally() for name in STRATA}
    exploration = _new_exploration() if details else None
    for now in checkpoints:
        previously_read = read
        duplicates = set()
        if version_windows is None:
            candidates = [
                item for item in stories
                if now - WINDOW_DAYS * DAY <= item["at"] <= now
                and (not observed_only or (
                    type(item.get("observed_at")) is int and 0 <= item["observed_at"] <= now
                ))
            ]
            issue = select_issue(
                candidates, preferences, set(), now, context=context, previously_read=read,
                world_slots=WORLD_SLOTS,
            )
        else:
            candidates = version_windows[now]
            day = datetime.fromtimestamp(now, UTC).date().isoformat()
            duplicates, updates = prior_coverage(editions, candidates, day, now)
            previously_read = read - updates.keys()
            issue = selection.plan_issue(
                candidates, preferences, duplicates, now, context=context,
                previously_read=previously_read, feeds=FEEDS, world_slots=WORLD_SLOTS,
                followups=updates,
            )
            if issue:
                editions[day] = {"publishedAt": now, "stories": issue}
        ids = {item["id"] for item in issue}
        excluded = previously_read | duplicates
        if len(ids) != len(issue) or ids & excluded or len(issue) > ISSUE_SIZE:
            raise AssertionError("Repeated, previously read or excess article.")
        if any(set(preferences["muted"]).intersection(item["topics"]) for item in issue):
            raise AssertionError("Muted topic appeared.")
        explored = sum(item.get("role", item["reason"]) == "explore" for item in issue)
        if explored > preferences["explore"]:
            raise AssertionError("Exploration budget exceeded.")
        matched = sum(item["reason"] == "keyword" for item in issue)

        archive_events = count_events(candidates)
        stratum = _stratum(archive_events)
        archive_articles = len({item["id"] for item in candidates})

        eligible = _selectable_candidates(candidates, preferences["muted"], excluded)
        selectable_events = count_events(eligible)
        selectable_stratum = _stratum(selectable_events)
        selectable_articles = len({item["id"] for item in eligible})

        prior_exposure = seen
        if version_windows is not None:
            version_ids = {item["id"]: item["observationId"] for item in issue}
            prior_exposure = {ident for ident, value in version_ids.items() if value in seen_versions}
            seen_versions.update(version_ids.values())
        for tally in (totals, strata[stratum]):
            _add_issue(
                tally, issue, ids, prior_exposure, explored, matched,
                archive_articles, archive_events,
            )
        for tally in (selectable_totals, selectable_strata[selectable_stratum]):
            _add_issue(
                tally, issue, ids, prior_exposure, explored, matched,
                selectable_articles, selectable_events,
            )
        if exploration is not None:
            _record_exploration(exploration, issue, prior_exposure)
        seen.update(ids)
        read.update(item["id"] for item in issue[:READ_PER_DAY])
    result = _metrics(totals)
    result["strata"] = {name: _metrics(strata[name]) for name in STRATA}
    result["selectable_strata"] = {
        name: _metrics(selectable_strata[name]) for name in STRATA
    }
    selectable = _metrics(selectable_totals)
    result["selectable_supply"] = {
        field: selectable[field]
        for field in (
            "window_articles", "distinct_events", "repeated_event_rate",
            "mean_distinct_events_per_day",
        )
    }
    return result, exploration


def simulate(stories, checkpoints, preferences, context=None, *, count_events=_count_events):
    return _simulate_core(
        stories, checkpoints, preferences, context, count_events=count_events
    )[0]


def _availability(stories):
    counts = Counter()
    days = {}
    publisher_counts = Counter()
    publisher_days = {}
    for item in stories:
        source = item["source"]
        name = publisher(item)
        day = datetime.fromtimestamp(item["at"], UTC).date()
        counts[source] += 1
        days.setdefault(source, set()).add(day)
        publisher_counts[name] += 1
        publisher_days.setdefault(name, set()).add(day)
    absent = sorted(set(FEEDS) - set(counts))
    return {
        "snapshot_only": True,
        "preferences_read": False,
        "sources": {
            key: {"articles": counts[key], "publication_days": len(days[key])}
            for key in sorted(counts)
        },
        "publishers": {
            key: {
                "articles": publisher_counts[key],
                "publication_days": len(publisher_days[key]),
            }
            for key in sorted(publisher_counts)
        },
        "publisher_concentration": _concentration(publisher_counts, len(stories)),
        "absent_from_window": absent,
        "missing_sources": absent,
    }


def replay(path, now=None, *, observed_only=False):
    now = int(time.time()) if now is None else int(now)
    checkpoints, start, _today = timeline(now)
    archive_rows, versions = _archive(path, now, observed=observed_only, history=observed_only)
    stories = archive_rows
    version_windows = None
    if versions is not None:
        version_windows, latest = _version_windows(versions, checkpoints)
        representative = {}
        for item in sorted(latest.values(), key=lambda row: (-row["at"], row["id"], row["source"])):
            representative.setdefault(item["id"], item)
        stories = list(representative.values())
    in_window = [item for item in stories if start <= item["at"] <= now]
    profile_start = checkpoints[0] - WINDOW_DAYS * DAY
    profile_scope = [item for item in stories if profile_start <= item["at"] <= now]
    lookback = [item for item in stories if profile_start <= item["at"] < start]
    observation = _observation_metrics(archive_rows, profile_scope, profile_start, now,
                                       version_windows is not None) if observed_only else {}
    event_counts = {}

    def count_events(candidates):
        if version_windows is None:
            key = tuple(item["id"] for item in candidates)
        else:
            key = tuple((item["id"], item["source"], item["at"], item["title"],
                         item["summary"], tuple(item["topics"])) for item in candidates)
        if key not in event_counts:
            event_counts[key] = _count_events(candidates)
        return event_counts[key]

    results = {}
    exploration_profiles = {}
    edition_roles = {}
    for label, (topics, muted, keywords) in PROFILES.items():
        for level in range(4):
            prefs = dict(DEFAULTS, topics=topics, muted=muted, keywords=keywords, explore=level)
            key = f"{label}-{level}"
            result, observed = _simulate_core(
                stories, checkpoints, prefs, count_events=count_events, details=True,
                observed_only=observed_only, version_windows=version_windows,
            )
            results[key] = result
            exploration_profiles[key] = _exploration_view(observed)
            if version_windows is not None:
                edition_roles[key] = {role: observed["roles"][role] for role in EDITION_ROLES}
    first = next(iter(results.values()))
    supply_days = {name: first["strata"][name]["days"] for name in STRATA}
    supply = {
        field: first[field]
        for field in (
            "window_articles", "distinct_events", "repeated_event_rate",
            "mean_distinct_events_per_day",
        )
    }
    published = {datetime.fromtimestamp(item["at"], UTC).date() for item in in_window}
    lookback_published = {datetime.fromtimestamp(item["at"], UTC).date() for item in lookback}
    return {
        "days": HORIZON_DAYS,
        "timezone": "UTC",
        **observation,
        "articles": len(in_window),
        "publication_days": len(published),
        "days_without_articles": HORIZON_DAYS - len(published),
        "missing_days": HORIZON_DAYS - len(published),
        "lookback": {
            "start": profile_start,
            "end": start,
            "days": WINDOW_DAYS,
            "articles": len(lookback),
            "publication_days": len(lookback_published),
            "sources": sorted({item["source"] for item in lookback}),
            "note": (
                "Pre-window stories used by early checkpoints' 7-day candidate windows; "
                "not counted in top-level articles, publication_days, days_without_articles "
                "or availability."
            ),
        },
        "windows": {
            "availability": {"start": start, "end": now, "days": HORIZON_DAYS},
            "profile_scope": {
                "start": profile_start,
                "end": now,
                "days": HORIZON_DAYS + WINDOW_DAYS,
                "articles": len(profile_scope),
                "loaded_articles": len(stories),
                "outside_profile_window_articles": len(stories) - len(profile_scope),
            },
        },
        "caveat": CAVEAT,
        "sampling_caveat": SAMPLING_CAVEAT,
        "availability": _availability(in_window),
        "supply_definition": SUPPLY_DEFINITION,
        "selectable_supply_definition": SELECTABLE_SUPPLY_DEFINITION,
        "supply_days": supply_days,
        "supply": supply,
        "exploration": {
            "schema": EXPLORATION_SCHEMA,
            "definitions": EXPLORATION_DEFINITIONS,
            "limits": EXPLORATION_LIMITS,
            "caveat": EXPLORATION_CAVEAT,
            "profiles": exploration_profiles,
            **({"edition_roles": edition_roles} if version_windows is not None else {}),
        },
        "profiles": results,
    }


def _observation_metrics(archive_rows, profile_scope, profile_start, now, versioned):
    rows = [item for item in archive_rows if profile_start <= item["at"] <= now]
    if versioned:
        known = {item["id"] for item in profile_scope}
        rows = [item for item in rows if item["id"] not in known]
        after_end = sum(type(item.get("observed_at")) is int and item["observed_at"] > now
                        for item in rows)
        return {"observation": {
            "mode": "version_observed",
            "archive_rows_in_profile_window": len(known) + len(rows),
            "known_by_end": len(known),
            "unknown": len(rows) - after_end,
            "after_end": after_end,
            "note": "Each cutoff uses the latest archived version observed by then for each feed. "
                    "Supply counts use those versions. Repeated exposure uses observed versions, "
                    "and material updates can enter a later edition. Legacy article text without "
                    "version observations is excluded from selection.",
        }}
    return {"observation": {
        "mode": "first_observed",
        "archive_rows_in_profile_window": len(rows),
        "known_by_end": sum(type(item.get("observed_at")) is int
                           and 0 <= item["observed_at"] <= now for item in rows),
        "unknown": sum(type(item.get("observed_at")) is not int or item["observed_at"] < 0
                       for item in rows),
        "after_end": sum(type(item.get("observed_at")) is int and item["observed_at"] > now
                         for item in rows),
        "note": "Selection excludes rows never observed by each cutoff. Archive supply "
                "figures describe publication dates. Current article text can include later edits.",
    }}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument(
        "--now", type=int, default=None,
        help="Unix timestamp for the replay clock; defaults to the current time.",
    )
    parser.add_argument(
        "--observed-only", action="store_true",
        help="replay the versions observed by each cutoff, with a legacy timestamp fallback",
    )
    args = parser.parse_args()
    print(json.dumps(replay(args.database, args.now, observed_only=args.observed_only), indent=2, sort_keys=True))

#!/usr/bin/env python3
"""Deterministic parity harness for the portable Rust title-grouping prototype.

Production Python remains the only Unicode normalizer: this harness calls
``patchcue.news.comparable_title`` and transports the resulting code points as
Unicode scalar values (u32 little-endian) to the zero-dependency Rust binary.
Each run compares the exact partition (all story memberships, including
related stories that production drops after its coverage cap) and the visible
production output from ``patchcue.news.group_stories``.

Without ``--timing`` the printed JSON is deterministic for a given
``--size``/``--seed``. ``--timing`` adds a separate wall-clock section that is
not part of the deterministic digest and is not a speed claim.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import statistics
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patchcue.core import DAY  # noqa: E402
from patchcue.news import (  # noqa: E402
    FEEDS,
    comparable_title,
    group_stories,
    publisher,
    title_pairs,
)

CRATE_DIR = Path(__file__).resolve().parent
REQUEST_MAGIC = b"PTG1"
RESPONSE_MAGIC = b"PTR1"
PROTOCOL = "portable-title-group/1"
NOW = 1_798_761_600  # 2027-01-01T00:00:00Z; fixtures never read the clock.
MAX_U32 = 0xFFFFFFFF

BRANDS = (
    ("bbc", "bbc-business"),
    ("guardian-culture", "guardian-society"),
    ("bbc-business", "bbc"),
    ("guardian-environment", "guardian-culture"),
)
OTHER_SOURCES = ("dw", "quanta", "smithsonian", "ars", "ieee", "global-voices")
SUBJECTS = (
    "Harbor authority",
    "Regional court",
    "Research institute",
    "City council",
    "Power utility",
    "School board",
    "Health ministry",
    "Farm cooperative",
    "Rail operator",
    "Heritage trust",
    "Library district",
    "Water agency",
    "Planning commission",
)
ACTIONS = (
    "approves revised ferry schedule",
    "reviews coastal water permit",
    "publishes annual climate survey",
    "opens restored bronze gallery",
    "extends weekend night bus route",
    "tests solid state battery",
    "adopts updated safety guidance",
    "expands regional rail service",
    "launches joint health campaign",
    "restores riverside theatre",
)
DETAILS = (
    "for coastal commuters",
    "after public consultation",
    "across northern districts",
    "with local partners",
    "before winter session",
    "following summer review",
    "for regional schools",
    "near the old harbor",
)
USED_SOURCES = {source for pair in BRANDS for source in pair} | set(OTHER_SOURCES)
if not USED_SOURCES <= set(FEEDS):
    raise RuntimeError("fixture references a source missing from patchcue.news.FEEDS")


class ParityError(RuntimeError):
    """Harness, protocol, or subprocess failure."""


# --------------------------------------------------------------------------
# Deterministic synthetic fixture
# --------------------------------------------------------------------------


def _math_bold(char):
    if "a" <= char <= "z":
        return chr(0x1D41A + ord(char) - ord("a"))
    if "A" <= char <= "Z":
        return chr(0x1D400 + ord(char) - ord("A"))
    if "0" <= char <= "9":
        return chr(0x1D7CE + ord(char) - ord("0"))
    return char


def _fullwidth(char):
    if "!" <= char <= "~":
        return chr(0xFF00 + ord(char) - 0x20)
    return char


def _nfkc_variant(text):
    """Raw text whose production comparable_title equals text's comparable_title."""
    transformed = []
    for index, char in enumerate(text):
        if char.isascii() and char.isalnum():
            if index % 3 == 0:
                transformed.append(_math_bold(char))
            elif index % 3 == 1:
                transformed.append(_fullwidth(char))
            else:
                transformed.append(char)
        else:
            transformed.append(char)
    # Zero-width space, fullwidth exclamation, space and emoji are not word
    # characters, so comparable_title drops them after NFKC and lowercasing.
    return "".join(transformed) + "\u200b\uff01 \U0001F680"


def _base_title(family, seed):
    subject = SUBJECTS[family % len(SUBJECTS)]
    action = ACTIONS[(family + family // len(SUBJECTS)) % len(ACTIONS)]
    detail = DETAILS[(family * 3 + family // len(DETAILS)) % len(DETAILS)]
    # CJK Extension B and lowercase Deseret letters survive NFKC, lowercasing
    # and the \w filter, so normalized titles carry astral scalar values.
    cjk_marker = chr(0x20000 + (family + seed) % 32)
    deseret_marker = chr(0x10428 + (family + seed) % 40)
    return f"{subject} {action} {detail} \u7f8e\u56fd {cjk_marker}{deseret_marker} edition {family}"


def generate_stories(size, seed=0):
    """Return a deterministic corpus covering each grouping branch.

    Families are eight days apart. Inside one family:
      0 primary, 1 containment variant (new publisher -> coverage),
      2 NFKC/emoji/fullwidth/headline-equivalent variant (same publisher
        brand -> no coverage),
      3 bigram-only variant (not a substring, >= 0.58 overlap -> coverage),
      4 containment variant (coverage already full),
      5 same title outside the 2*DAY window (new group),
      6 duplicate id of 0 (skipped).
    """
    stories = []
    family_ids = {}
    for index in range(size):
        family, kind = divmod(index, 7)
        base = _base_title(family, seed)
        brand, secondary_brand = BRANDS[(family + seed) % len(BRANDS)]
        base_at = NOW - family * 8 * DAY - (family % 5) * 11
        if kind == 0:
            title, source, at = base, brand, base_at
        elif kind == 1:
            title = base + " latest update"
            source = OTHER_SOURCES[(family + 0) % len(OTHER_SOURCES)]
            at = base_at - 60
        elif kind == 2:
            # Traditional 美國 maps to simplified 美国 through HEADLINE_EQUIVALENTS.
            title = _nfkc_variant(base).replace("\u7f8e\u56fd", "\u7f8e\u570b")
            source, at = secondary_brand, base_at - 60
        elif kind == 3:
            subject = SUBJECTS[family % len(SUBJECTS)]
            suffix = f" edition {family}"
            body = base[len(subject):]
            if not body.endswith(suffix):
                raise ParityError("fixture template drifted")
            title = f"Report {subject}{body[:-len(suffix)]} roundup {family}"
            source = OTHER_SOURCES[(family + 1) % len(OTHER_SOURCES)]
            at = base_at - 180
        elif kind == 4:
            title = base + " special report"
            source = OTHER_SOURCES[(family + 2) % len(OTHER_SOURCES)]
            at = base_at - 240
        elif kind == 5:
            title = base + " late edition"
            source = OTHER_SOURCES[(family + 3) % len(OTHER_SOURCES)]
            at = base_at - 2 * DAY - 1
        else:
            title = base + " duplicate"
            source = OTHER_SOURCES[(family + 4) % len(OTHER_SOURCES)]
            at = base_at - 300

        story_id = hashlib.sha256(
            f"portable-rust/{seed}/{family}/{kind}".encode("utf-8")
        ).hexdigest()[:24]
        if kind == 0:
            family_ids[family] = story_id
        elif kind == 6:
            story_id = family_ids[family]
        stories.append({
            "id": story_id,
            "title": title,
            "summary": "",
            "url": f"https://example.invalid/portable-rust/{seed}/{family}/{kind}",
            "at": at,
            "source": source,
            "topics": ["science"],
            "kind": "article",
        })
    # Same ordering production hands to group_stories in select_issue.
    return sorted(stories, key=lambda item: (-item["at"], item["id"]))


# --------------------------------------------------------------------------
# Reference path: production comparable_title/title_pairs + instrumented mirror
# --------------------------------------------------------------------------


def reference_grouping(stories):
    """Mirror production group_stories while recording full partition membership."""
    groups = []
    seen = set()
    positions = {}
    stats = {
        "merged_by_containment": 0,
        "merged_by_bigrams": 0,
        "coverage_appended": 0,
        "coverage_suppressed": 0,
        "window_skips": 0,
    }
    for index, story in enumerate(stories):
        if story["id"] in seen:
            continue
        seen.add(story["id"])
        title = comparable_title(story["title"])
        pairs = title_pairs(title)
        signature = 0
        for pair in pairs:
            signature |= 1 << positions.setdefault(pair, len(positions))
        pair_count = len(pairs)
        for group in groups:
            primary = stories[group["primary"]]
            if abs(primary["at"] - story["at"]) > 2 * DAY:
                stats["window_skips"] += 1
                continue
            main_title = group["title"]
            shorter, longer = (title, main_title) if len(title) <= len(main_title) else (main_title, title)
            by_containment = len(shorter) >= 12 and shorter in longer
            by_bigrams = False
            if not by_containment and pair_count >= 7:
                overlap = (signature & group["signature"]).bit_count()
                union = pair_count + group["pair_count"] - overlap
                by_bigrams = overlap >= 0.58 * union
            if by_containment or by_bigrams:
                if publisher(primary) != publisher(story) and len(group["coverage"]) < 2:
                    group["coverage"].append({key: story[key] for key in ("url", "source", "title")})
                    stats["coverage_appended"] += 1
                else:
                    stats["coverage_suppressed"] += 1
                group["members"].append(index)
                if by_containment:
                    stats["merged_by_containment"] += 1
                else:
                    stats["merged_by_bigrams"] += 1
                break
        else:
            groups.append({
                "primary": index,
                "members": [index],
                "title": title,
                "signature": signature,
                "pair_count": pair_count,
                "coverage": [],
            })
    return groups, stats


def reference_visible(stories, groups):
    return [
        dict(stories[group["primary"]], coverage=[dict(entry) for entry in group["coverage"]])
        for group in groups
    ]


# --------------------------------------------------------------------------
# Binary protocol (little-endian; strings are length-prefixed UTF-8)
# --------------------------------------------------------------------------


def _pack_string(out, value):
    try:
        raw = value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ParityError("string field is not valid Unicode scalar text") from error
    if len(raw) > MAX_U32:
        raise ParityError("string too long for protocol")
    out += struct.pack("<I", len(raw))
    out += raw


def encode_request(stories):
    """Encode all stories in one request; return (bytes, normalized scalars)."""
    out = bytearray(REQUEST_MAGIC)
    if len(stories) > MAX_U32:
        raise ParityError("too many stories for protocol")
    out += struct.pack("<I", len(stories))
    normalized_scalars = []
    for story in stories:
        for key in ("id", "url", "source", "title"):
            _pack_string(out, story[key])
        _pack_string(out, publisher(story))
        at = story["at"]
        if not isinstance(at, int) or isinstance(at, bool) or not -(1 << 63) <= at < (1 << 63):
            raise ParityError("story timestamp does not fit i64")
        out += struct.pack("<q", at)
        # Production Python alone performs NFKC, lowercasing, headline
        # equivalents and \w filtering. Rust receives only these scalars.
        scalars = [ord(char) for char in comparable_title(story["title"])]
        if len(scalars) > MAX_U32:
            raise ParityError("normalized title too long for protocol")
        for value in scalars:
            if value > 0x10FFFF or 0xD800 <= value <= 0xDFFF:
                raise ParityError("comparable_title returned a non-scalar value")
        out += struct.pack("<I", len(scalars))
        if scalars:
            out += struct.pack(f"<{len(scalars)}I", *scalars)
        normalized_scalars.append(scalars)
    return bytes(out), normalized_scalars


class _Reader:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def take(self, count):
        end = self.pos + count
        if count < 0 or end > len(self.data):
            raise ParityError("truncated Rust response")
        start = self.pos
        self.pos = end
        return self.data[start:end]

    def u32(self):
        return struct.unpack("<I", self.take(4))[0]

    def string(self):
        raw = self.take(self.u32())
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ParityError("invalid UTF-8 in Rust response") from error

    def finish(self):
        if self.pos != len(self.data):
            raise ParityError("trailing bytes in Rust response")


def decode_response(data, story_count):
    reader = _Reader(data)
    if reader.take(4) != RESPONSE_MAGIC:
        raise ParityError("bad Rust response magic")
    groups = []
    covered = []
    for _ in range(reader.u32()):
        member_count = reader.u32()
        if member_count == 0:
            raise ParityError("Rust returned an empty group")
        members = [reader.u32() for _ in range(member_count)]
        for member in members:
            if member >= story_count:
                raise ParityError("Rust returned an out-of-range story index")
            covered.append(member)
        coverage = []
        for _ in range(reader.u32()):
            coverage.append({
                "url": reader.string(),
                "source": reader.string(),
                "title": reader.string(),
            })
        groups.append({"members": members, "coverage": coverage})
    reader.finish()
    if len(covered) != len(set(covered)):
        raise ParityError("Rust returned duplicate story membership")
    return groups


def run_prototype(binary, request_bytes, timeout=120):
    try:
        completed = subprocess.run(
            [str(binary)],
            input=request_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except OSError as error:
        raise ParityError(f"could not start Rust prototype: {error}") from error
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", "replace").strip()
        raise ParityError(
            f"Rust prototype exited with status {completed.returncode}: {message}"
        )
    return completed.stdout


def portable_partition(stories, binary):
    request, normalized_scalars = encode_request(stories)
    response = run_prototype(binary, request)
    groups = decode_response(response, len(stories))
    return request, response, normalized_scalars, groups


# --------------------------------------------------------------------------
# Deterministic metrics
# --------------------------------------------------------------------------


def canonical_json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def sha256_text(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def scalars_digest(normalized_scalars):
    digest = hashlib.sha256()
    for scalars in normalized_scalars:
        digest.update(struct.pack("<I", len(scalars)))
        if scalars:
            digest.update(struct.pack(f"<{len(scalars)}I", *scalars))
    return digest.hexdigest()


def build_result(size, seed, binary):
    stories = generate_stories(size, seed)
    reference_groups, rule_stats = reference_grouping(stories)
    reference_partition = [group["members"] for group in reference_groups]
    mirrored_output = reference_visible(stories, reference_groups)
    production_output = group_stories(stories)
    mirror_matches_production = mirrored_output == production_output

    request, response, normalized_scalars, rust_groups = portable_partition(stories, binary)
    rust_partition = [group["members"] for group in rust_groups]
    rust_visible = [
        dict(stories[group["members"][0]], coverage=[dict(entry) for entry in group["coverage"]])
        for group in rust_groups
    ]
    exact_partitions = rust_partition == reference_partition
    exact_visible = rust_visible == production_output

    raw_titles = [story["title"] for story in stories]
    unique_ids = len({story["id"] for story in stories})
    group_sizes = [len(group["members"]) for group in reference_groups]

    result = {
        "schema": 1,
        "protocol": PROTOCOL,
        "size": size,
        "seed": seed,
        "ok": mirror_matches_production and exact_partitions and exact_visible,
        "checks": {
            "mirror_matches_production": mirror_matches_production,
            "exact_partitions": exact_partitions,
            "exact_visible_output": exact_visible,
        },
        "counts": {
            "stories": len(stories),
            "unique_ids": unique_ids,
            "duplicate_ids_skipped": len(stories) - unique_ids,
            "python_groups": len(reference_groups),
            "rust_groups": len(rust_groups),
            "multi_member_groups": sum(1 for group in reference_groups if len(group["members"]) > 1),
            "largest_group": max(group_sizes, default=0),
            "coverage_entries": sum(len(group["coverage"]) for group in reference_groups),
        },
        "rules": {
            "merged_by_containment": rule_stats["merged_by_containment"],
            "merged_by_bigrams": rule_stats["merged_by_bigrams"],
            "coverage_appended": rule_stats["coverage_appended"],
            "coverage_suppressed": rule_stats["coverage_suppressed"],
            "window_skips": rule_stats["window_skips"],
        },
        "unicode_transport": {
            "raw_title_scalars": sum(len(title) for title in raw_titles),
            "normalized_scalars": sum(len(scalars) for scalars in normalized_scalars),
            "raw_astral_scalars": sum(
                1 for title in raw_titles for char in title if ord(char) > 0xFFFF
            ),
            "normalized_astral_scalars": sum(
                1 for scalars in normalized_scalars for value in scalars if value > 0xFFFF
            ),
            "normalized_non_ascii_scalars": sum(
                1 for scalars in normalized_scalars for value in scalars if value > 0x7F
            ),
            "normalized_scalar_payload_bytes": sum(len(scalars) * 4 for scalars in normalized_scalars),
            "normalized_scalars_sha256": scalars_digest(normalized_scalars),
        },
        "transport": {
            "mode": "single-batch-binary",
            "process_launches": 1,
            "round_trips": 1,
            "request_bytes": len(request),
            "response_bytes": len(response),
            "total_bytes": len(request) + len(response),
            "request_sha256": hashlib.sha256(request).hexdigest(),
            "response_sha256": hashlib.sha256(response).hexdigest(),
        },
        "partitions": {
            "python_sha256": sha256_text(canonical_json(reference_partition)),
            "rust_sha256": sha256_text(canonical_json(rust_partition)),
            "exact": exact_partitions,
            "visible_python_sha256": sha256_text(canonical_json(production_output)),
            "visible_rust_sha256": sha256_text(canonical_json(rust_visible)),
            "visible_exact": exact_visible,
        },
    }
    if not exact_partitions:
        result["first_partition_mismatch"] = next(
            (
                index
                for index, (left, right) in enumerate(zip(reference_partition, rust_partition))
                if left != right
            ),
            min(len(reference_partition), len(rust_partition)),
        )
    result["digest"] = sha256_text(canonical_json(result))
    return result


# --------------------------------------------------------------------------
# Optional non-deterministic end-to-end timing (excluded from digest)
# --------------------------------------------------------------------------


def measure_timing(stories, binary, repeats):
    reference_ns = []
    portable_ns = []
    for _ in range(repeats):
        start = time.perf_counter_ns()
        group_stories(stories)
        reference_ns.append(time.perf_counter_ns() - start)

        start = time.perf_counter_ns()
        request, _ = encode_request(stories)
        response = run_prototype(binary, request)
        decoded = decode_response(response, len(stories))
        [
            dict(stories[group["members"][0]], coverage=[dict(entry) for entry in group["coverage"]])
            for group in decoded
        ]
        portable_ns.append(time.perf_counter_ns() - start)

    def summary(values):
        return {
            "min": min(values),
            "median": statistics.median(values),
            "max": max(values),
        }

    reference = summary(reference_ns)
    portable = summary(portable_ns)
    return {
        "note": (
            "Wall-clock observation only; non-deterministic, excluded from digest, "
            "and not a speed claim."
        ),
        "repeats": repeats,
        "python_reference_end_to_end_ns": reference,
        "portable_end_to_end_ns": portable,
        "portable_minus_python_median_ns": portable["median"] - reference["median"],
    }


# --------------------------------------------------------------------------
# Build and CLI
# --------------------------------------------------------------------------


def _source_files():
    files = [CRATE_DIR / "Cargo.toml"]
    source = CRATE_DIR / "src"
    if source.is_dir():
        files.extend(sorted(source.glob("*.rs")))
    return files


def ensure_binary(explicit_path=None, no_build=False):
    if explicit_path is not None:
        path = Path(explicit_path).resolve()
        if not path.is_file():
            raise ParityError(f"Rust binary not found: {path}")
        return path
    name = "portable-title-group" + (".exe" if os.name == "nt" else "")
    path = CRATE_DIR / "target" / "release" / name
    stale = not path.is_file() or any(
        source.exists() and source.stat().st_mtime > path.stat().st_mtime
        for source in _source_files()
    )
    if not stale:
        return path
    if no_build:
        raise ParityError(f"Rust binary missing or stale and --no-build was given: {path}")
    cargo = shutil.which("cargo")
    if cargo is None:
        raise ParityError(
            "cargo was not found on PATH; build benchmarks/portable-rust or pass --rust-bin"
        )
    completed = subprocess.run(
        [
            cargo,
            "build",
            "--release",
            "--offline",
            "--manifest-path",
            str(CRATE_DIR / "Cargo.toml"),
            "--target-dir",
            str(CRATE_DIR / "target"),
        ],
        cwd=CRATE_DIR,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        details = (completed.stderr or completed.stdout).strip()
        raise ParityError(f"cargo build failed with status {completed.returncode}:\n{details}")
    if not path.is_file():
        raise ParityError(f"cargo build did not produce {path}")
    return path


def _non_negative_int(text):
    try:
        value = int(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected an integer") from error
    if value < 0:
        raise argparse.ArgumentTypeError("expected an integer >= 0")
    return value


def _positive_int(text):
    try:
        value = int(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected an integer") from error
    if value < 1:
        raise argparse.ArgumentTypeError("expected an integer >= 1")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--size", type=_non_negative_int, default=64, metavar="N",
        help="number of synthetic stories (default: 64)",
    )
    parser.add_argument("--seed", type=int, default=0, help="deterministic fixture seed (default: 0)")
    parser.add_argument(
        "--rust-bin", type=Path, default=None,
        help="prebuilt Rust binary; default builds/uses benchmarks/portable-rust/target/release",
    )
    parser.add_argument(
        "--no-build", action="store_true",
        help="never invoke cargo; fail if the default binary is missing or stale",
    )
    parser.add_argument(
        "--timing", action="store_true",
        help="add non-deterministic wall-clock end-to-end measurements (excluded from digest)",
    )
    parser.add_argument(
        "--repeats", type=_positive_int, default=5, metavar="N",
        help="timing repetitions (default: 5)",
    )
    args = parser.parse_args(argv)
    try:
        binary = ensure_binary(args.rust_bin, args.no_build)
        result = build_result(args.size, args.seed, binary)
        if args.timing:
            result["timing"] = measure_timing(
                generate_stories(args.size, args.seed), binary, args.repeats
            )
    except ParityError as error:
        print(f"parity.py: {error}", file=sys.stderr)
        return 2
    except subprocess.TimeoutExpired as error:
        print(f"parity.py: Rust prototype timed out: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

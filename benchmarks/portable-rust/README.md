# Portable title-grouping prototype (Rust 2021)

This directory is an isolated benchmark prototype for the hot title-grouping
path in `patchcue.news.group_stories`. It is not wired into the production
package, adds no production dependency, and makes no speed claim.

## Boundary

- **Production Python owns normalization.** `parity.py` calls
  `patchcue.news.comparable_title` (NFKC, lowercasing, `HEADLINE_EQUIVALENTS`,
  `\w` filtering) and sends its output to Rust. The Rust crate has no Unicode
  normalization, case-folding, or regex code; raw titles cross the wire only
  so coverage entries can copy them and are never used for grouping.
- **Lossless scalar transport.** Each normalized title is sent as a vector of
  Unicode scalar values (`u32` little-endian), not UTF-8 bytes and not UTF-16
  code units. Astral values such as `U+20000` and `U+10428` occupy one `u32`
  each. Rust rejects surrogate code points with `char::from_u32` instead of
  replacing them. Raw titles, ids, urls, sources, publishers, and coverage
  titles use length-prefixed UTF-8.
- **Same grouping rules as production.** `src/lib.rs` mirrors
  `patchcue.core.DAY` (2-day absolute window), containment of the shorter
  normalized title when it has at least 12 scalars, exact bigram overlap when
  the incoming title has at least 7 distinct bigrams (`overlap >= 0.58 * union`
  using `f64`, matching Python's float arithmetic), first-seen dedupe by id,
  and at most two coverage entries from different publisher names. Group order
  is the first-seen order of primaries; member and coverage order follow input
  order.
- **Single-batch I/O.** One process launch and one request/response pair carry
  the whole corpus. Transport bytes are linear in the number of stories and
  normalized scalars; there is no per-title or per-pair process/IPC round trip.
  The in-memory grouping scan is still the same O(stories * groups) loop as
  production; this prototype only changes where that loop runs.

## Files

- `Cargo.toml` — zero-dependency crate (`[dependencies]` is empty), edition 2021.
- `src/lib.rs` — protocol codec, grouping mirror, unit tests (`cargo test`).
- `src/main.rs` — reads one request on stdin, writes one response on stdout.
- `parity.py` — deterministic fixture, production reference, Rust runner, and
  JSON metrics. Python standard library plus the production `patchcue` package.

## Protocol (all integers little-endian)

```text
request  := "PTG1" u32:story_count story*
story    := str id, str url, str source, str raw_title, str publisher,
            i64 at, u32:scalar_count, u32:scalar_count scalar values
str      := u32:byte_len, byte_len * strict UTF-8 bytes
response := "PTR1" u32:group_count group*
group    := u32:member_count, u32*member_index (first is primary),
            u32:coverage_count, coverage*
coverage := str url, str source, str raw_title
```

Trailing bytes, wrong magic, truncated frames, invalid UTF-8, and non-scalar
code points are rejected. `encode_response`/`decode_response` exist so the
codec itself is unit-tested.

## Running

From the repository root:

```bash
cargo test --manifest-path benchmarks/portable-rust/Cargo.toml
python benchmarks/portable-rust/parity.py --size 64
python benchmarks/portable-rust/parity.py --size 512 --timing --repeats 5
```

`parity.py` builds the release binary with
`cargo build --release --offline` when the binary is missing or older than
`Cargo.toml`/`src/*.rs`. Use `--no-build` to forbid that, or `--rust-bin PATH`
to point at an existing binary. Diagnostics go to stderr; JSON goes to stdout;
exit code is 0 only when every check holds.

## Metrics

Without `--timing`, the printed JSON is deterministic for a given `--size` and
`--seed` (default 64 and 0). It contains:

- `checks`: `mirror_matches_production`, `exact_partitions`,
  `exact_visible_output`.
- `partitions`: SHA-256 digests of the Python reference partition and the Rust
  partition (all member indices per group, including related stories that
  production drops after the coverage cap), plus both visible production
  outputs.
- `counts` and `rules`: group counts, coverage counts, duplicate ids skipped,
  and which fixture branches fired (containment, bigrams, coverage cap, time
  window).
- `unicode_transport`: scalar counts, astral scalars before and after
  production normalization, scalar payload bytes, and a digest of every
  normalized scalar sequence.
- `transport`: one launch, one round trip, request/response/total bytes, and
  SHA-256 digests of the exact bytes exchanged.
- `digest`: SHA-256 of the canonical deterministic JSON before the `digest`
  key is added.

`--timing` appends a `timing` object with wall-clock measurements of the
production Python end-to-end call and the portable end-to-end path (Python
normalization, encoding, process launch, Rust grouping, decoding, projection).
It is non-deterministic, is excluded from `digest`, and is an observation, not
a speed claim.

## Fixture coverage

`--size N` deterministically builds families of seven synthetic stories.
Family 0 starts at the fixed epoch `2027-01-01T00:00:00Z` and each later
family is eight days earlier, so families cannot cross the 2-day window. Each
family covers the primary story, a containment variant from another publisher,
an NFKC/fullwidth/math-bold/emoji plus `美國`→`美国` headline-equivalent
variant from the same publisher brand, a bigram-only variant (neither title
contains the other), a containment variant after the two-coverage cap, an
out-of-window copy of the title, and a duplicate id. CJK Extension B and
lowercase Deseret markers survive `comparable_title`, so normalized scalar
transport includes astral values.
Titles and ids are synthetic; no network, clock, database, environment, or
private data is read.

## Reference caveat

`reference_grouping` is an instrumented copy of production's grouping loop
using production `comparable_title`, `title_pairs`, `publisher`, and `DAY`.
The harness also asserts that the instrumented result projects to exactly what
production `group_stories` returns, so visible drift is caught immediately.

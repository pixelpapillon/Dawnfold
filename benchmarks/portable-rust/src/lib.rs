//! Portable prototype for the hot title-grouping path.
//!
//! Production Python keeps ownership of Unicode normalization
//! (`patchcue.news.comparable_title`). This crate never normalizes, case-folds
//! or rewrites text. It receives each normalized title as Unicode scalar
//! values (`u32` code points, including astral ones) over a small length-
//! prefixed little-endian binary protocol and mirrors the grouping loop of
//! `patchcue.news.group_stories`.

use std::collections::HashSet;
use std::fmt;

pub const REQUEST_MAGIC: [u8; 4] = *b"PTG1";
pub const RESPONSE_MAGIC: [u8; 4] = *b"PTR1";
pub const DAY: i64 = 86_400;
pub const MIN_CONTAINMENT_SCALARS: usize = 12;
pub const MIN_BIGRAM_PAIRS: usize = 7;
pub const BIGRAM_RATIO: f64 = 0.58;
pub const MAX_COVERAGE: usize = 2;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Story {
    pub id: String,
    pub url: String,
    pub source: String,
    /// Raw publisher title, used only for coverage entries.
    pub title: String,
    /// Resolved public publisher name from production `publisher(story)`.
    pub publisher: String,
    pub at: i64,
    /// Output of production `comparable_title(title)` as scalar values.
    pub normalized: Vec<char>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Coverage {
    pub url: String,
    pub source: String,
    pub title: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Group {
    /// Input indices of every story in this group; the first is the primary.
    pub members: Vec<usize>,
    pub coverage: Vec<Coverage>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Error {
    UnexpectedEof,
    BadMagic,
    InvalidUtf8,
    NonScalar(u32),
    TrailingBytes,
    TooLarge,
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::UnexpectedEof => write!(f, "truncated input"),
            Self::BadMagic => write!(f, "bad magic"),
            Self::InvalidUtf8 => write!(f, "invalid UTF-8 string"),
            Self::NonScalar(value) => write!(f, "non-scalar code point U+{:04X}", value),
            Self::TrailingBytes => write!(f, "trailing bytes after payload"),
            Self::TooLarge => write!(f, "length exceeds u32 framing"),
        }
    }
}

impl std::error::Error for Error {}

/// Distinct adjacent scalar pairs, sorted so intersections are exact.
pub fn title_bigrams(title: &[char]) -> Vec<u64> {
    let mut pairs: Vec<u64> = title
        .windows(2)
        .map(|pair| (u64::from(pair[0] as u32) << 32) | u64::from(pair[1] as u32))
        .collect();
    pairs.sort_unstable();
    pairs.dedup();
    pairs
}

fn overlap_count(left: &[u64], right: &[u64]) -> usize {
    let (mut i, mut j, mut count) = (0usize, 0usize, 0usize);
    while i < left.len() && j < right.len() {
        match left[i].cmp(&right[j]) {
            std::cmp::Ordering::Less => i += 1,
            std::cmp::Ordering::Greater => j += 1,
            std::cmp::Ordering::Equal => {
                count += 1;
                i += 1;
                j += 1;
            }
        }
    }
    count
}

fn contains_scalars(longer: &[char], shorter: &[char]) -> bool {
    !shorter.is_empty()
        && shorter.len() <= longer.len()
        && longer.windows(shorter.len()).any(|window| window == shorter)
}

/// Mirrors `overlap >= 0.58 * union` with Python's IEEE-754 double arithmetic.
fn bigrams_related(pair_count: usize, other_count: usize, overlap: usize) -> bool {
    let union = pair_count + other_count - overlap;
    overlap as f64 >= BIGRAM_RATIO * union as f64
}

fn related(
    title: &[char],
    pairs: &[u64],
    primary_title: &[char],
    primary_pairs: &[u64],
    primary_at: i64,
    at: i64,
) -> bool {
    let gap = (i128::from(primary_at) - i128::from(at)).abs();
    if gap > 2 * i128::from(DAY) {
        return false;
    }
    let (shorter, longer) = if title.len() <= primary_title.len() {
        (title, primary_title)
    } else {
        (primary_title, title)
    };
    if shorter.len() >= MIN_CONTAINMENT_SCALARS && contains_scalars(longer, shorter) {
        return true;
    }
    if pairs.len() >= MIN_BIGRAM_PAIRS {
        let overlap = overlap_count(pairs, primary_pairs);
        return bigrams_related(pairs.len(), primary_pairs.len(), overlap);
    }
    false
}

struct OpenGroup {
    primary: usize,
    pairs: Vec<u64>,
    coverage: Vec<Coverage>,
    members: Vec<usize>,
}

/// Mirrors `patchcue.news.group_stories` over already-normalized titles.
pub fn group_stories(stories: &[Story]) -> Vec<Group> {
    let mut groups: Vec<OpenGroup> = Vec::new();
    let mut seen: HashSet<&str> = HashSet::new();
    for (index, story) in stories.iter().enumerate() {
        if !seen.insert(story.id.as_str()) {
            continue;
        }
        let pairs = title_bigrams(&story.normalized);
        let mut matched = false;
        for group in &mut groups {
            let primary = &stories[group.primary];
            if !related(
                &story.normalized,
                &pairs,
                &primary.normalized,
                &group.pairs,
                primary.at,
                story.at,
            ) {
                continue;
            }
            if primary.publisher != story.publisher && group.coverage.len() < MAX_COVERAGE {
                group.coverage.push(Coverage {
                    url: story.url.clone(),
                    source: story.source.clone(),
                    title: story.title.clone(),
                });
            }
            group.members.push(index);
            matched = true;
            break;
        }
        if !matched {
            groups.push(OpenGroup {
                primary: index,
                pairs,
                coverage: Vec::new(),
                members: vec![index],
            });
        }
    }
    groups
        .into_iter()
        .map(|group| Group {
            members: group.members,
            coverage: group.coverage,
        })
        .collect()
}

fn push_u32(out: &mut Vec<u8>, value: u32) {
    out.extend_from_slice(&value.to_le_bytes());
}

fn push_len(out: &mut Vec<u8>, len: usize) -> Result<(), Error> {
    let value = u32::try_from(len).map_err(|_| Error::TooLarge)?;
    push_u32(out, value);
    Ok(())
}

fn push_string(out: &mut Vec<u8>, value: &str) -> Result<(), Error> {
    push_len(out, value.len())?;
    out.extend_from_slice(value.as_bytes());
    Ok(())
}

fn push_scalars(out: &mut Vec<u8>, scalars: &[char]) -> Result<(), Error> {
    push_len(out, scalars.len())?;
    for &scalar in scalars {
        push_u32(out, scalar as u32);
    }
    Ok(())
}

pub fn encode_request(stories: &[Story]) -> Result<Vec<u8>, Error> {
    let mut out = Vec::new();
    out.extend_from_slice(&REQUEST_MAGIC);
    push_len(&mut out, stories.len())?;
    for story in stories {
        push_string(&mut out, &story.id)?;
        push_string(&mut out, &story.url)?;
        push_string(&mut out, &story.source)?;
        push_string(&mut out, &story.title)?;
        push_string(&mut out, &story.publisher)?;
        out.extend_from_slice(&story.at.to_le_bytes());
        push_scalars(&mut out, &story.normalized)?;
    }
    Ok(out)
}

pub fn encode_response(groups: &[Group]) -> Result<Vec<u8>, Error> {
    let mut out = Vec::new();
    out.extend_from_slice(&RESPONSE_MAGIC);
    push_len(&mut out, groups.len())?;
    for group in groups {
        push_len(&mut out, group.members.len())?;
        for &member in &group.members {
            let value = u32::try_from(member).map_err(|_| Error::TooLarge)?;
            push_u32(&mut out, value);
        }
        push_len(&mut out, group.coverage.len())?;
        for coverage in &group.coverage {
            push_string(&mut out, &coverage.url)?;
            push_string(&mut out, &coverage.source)?;
            push_string(&mut out, &coverage.title)?;
        }
    }
    Ok(out)
}

struct Reader<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> Reader<'a> {
    fn new(data: &'a [u8]) -> Self {
        Self { data, pos: 0 }
    }

    fn remaining(&self) -> usize {
        self.data.len() - self.pos
    }

    fn take(&mut self, len: usize) -> Result<&'a [u8], Error> {
        let end = self.pos.checked_add(len).ok_or(Error::TooLarge)?;
        let bytes = self.data.get(self.pos..end).ok_or(Error::UnexpectedEof)?;
        self.pos = end;
        Ok(bytes)
    }

    fn magic(&mut self, expected: [u8; 4]) -> Result<(), Error> {
        if self.take(4)? != &expected[..] {
            return Err(Error::BadMagic);
        }
        Ok(())
    }

    fn u32(&mut self) -> Result<u32, Error> {
        let bytes = self.take(4)?;
        Ok(u32::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]))
    }

    fn i64(&mut self) -> Result<i64, Error> {
        let bytes = self.take(8)?;
        let mut array = [0u8; 8];
        array.copy_from_slice(bytes);
        Ok(i64::from_le_bytes(array))
    }

    fn string(&mut self) -> Result<String, Error> {
        let len = self.u32()? as usize;
        let bytes = self.take(len)?;
        String::from_utf8(bytes.to_vec()).map_err(|_| Error::InvalidUtf8)
    }

    /// Reads a vector of Unicode scalar values. Surrogate code points fail
    /// instead of being replaced, so astral and BMP text stays lossless.
    fn scalars(&mut self) -> Result<Vec<char>, Error> {
        let len = self.u32()? as usize;
        let bytes = len.checked_mul(4).ok_or(Error::TooLarge)?;
        if bytes > self.remaining() {
            return Err(Error::UnexpectedEof);
        }
        let mut scalars = Vec::with_capacity(len);
        for _ in 0..len {
            let value = self.u32()?;
            scalars.push(char::from_u32(value).ok_or(Error::NonScalar(value))?);
        }
        Ok(scalars)
    }

    fn finish(&self) -> Result<(), Error> {
        if self.pos == self.data.len() {
            Ok(())
        } else {
            Err(Error::TrailingBytes)
        }
    }
}

pub fn decode_request(data: &[u8]) -> Result<Vec<Story>, Error> {
    let mut reader = Reader::new(data);
    reader.magic(REQUEST_MAGIC)?;
    let count = reader.u32()? as usize;
    let mut stories = Vec::with_capacity(count.min(reader.remaining() / 32));
    for _ in 0..count {
        let id = reader.string()?;
        let url = reader.string()?;
        let source = reader.string()?;
        let title = reader.string()?;
        let publisher = reader.string()?;
        let at = reader.i64()?;
        let normalized = reader.scalars()?;
        stories.push(Story {
            id,
            url,
            source,
            title,
            publisher,
            at,
            normalized,
        });
    }
    reader.finish()?;
    Ok(stories)
}

pub fn decode_response(data: &[u8]) -> Result<Vec<Group>, Error> {
    let mut reader = Reader::new(data);
    reader.magic(RESPONSE_MAGIC)?;
    let count = reader.u32()? as usize;
    let mut groups = Vec::with_capacity(count.min(reader.remaining() / 8));
    for _ in 0..count {
        let member_count = reader.u32()? as usize;
        let mut members = Vec::with_capacity(member_count.min(reader.remaining() / 4));
        for _ in 0..member_count {
            members.push(reader.u32()? as usize);
        }
        let coverage_count = reader.u32()? as usize;
        let mut coverage = Vec::with_capacity(coverage_count.min(reader.remaining() / 12));
        for _ in 0..coverage_count {
            let url = reader.string()?;
            let source = reader.string()?;
            let title = reader.string()?;
            coverage.push(Coverage { url, source, title });
        }
        groups.push(Group { members, coverage });
    }
    reader.finish()?;
    Ok(groups)
}

#[cfg(test)]
mod tests {
    use super::*;

    const T0: i64 = 1_798_761_600;

    fn chars(text: &str) -> Vec<char> {
        text.chars().collect()
    }

    fn make_story(
        id: &str,
        title: &str,
        normalized: &str,
        publisher: &str,
        source: &str,
        at: i64,
    ) -> Story {
        Story {
            id: id.to_string(),
            url: format!("https://example.invalid/{}", id),
            source: source.to_string(),
            title: title.to_string(),
            publisher: publisher.to_string(),
            at,
            normalized: chars(normalized),
        }
    }

    #[test]
    fn bigrams_are_exact_scalar_pairs_including_astral() {
        let astral = '\u{10428}';
        let pairs = title_bigrams(&[astral, 'a', astral, 'a']);
        let forward = (u64::from(astral as u32) << 32) | u64::from('a' as u32);
        let backward = (u64::from('a' as u32) << 32) | u64::from(astral as u32);
        assert_eq!(pairs.len(), 2);
        assert!(pairs.contains(&forward));
        assert!(pairs.contains(&backward));
        assert_eq!(title_bigrams(&[]), Vec::<u64>::new());
        assert_eq!(title_bigrams(&['a']), Vec::<u64>::new());
        assert_ne!(
            title_bigrams(&['\u{20000}', 'a']),
            title_bigrams(&['\u{20001}', 'a'])
        );
        assert_eq!(title_bigrams(&['a', 'b', 'a', 'b']).len(), 2);
    }

    #[test]
    fn containment_is_over_scalar_slices() {
        let longer = chars("ab\u{20000}cd");
        let shorter = chars("b\u{20000}c");
        assert!(contains_scalars(&longer, &shorter));
        assert!(contains_scalars(&longer, &chars("ab\u{20000}")));
        assert!(contains_scalars(&chars("abc"), &chars("bc")));
        assert!(!contains_scalars(&chars("abc"), &chars("ac")));
        assert!(!contains_scalars(&chars("abc"), &chars("abcd")));
        assert!(!contains_scalars(&chars("abc"), &[]));
    }

    #[test]
    fn containment_needs_twelve_scalars_and_beats_weak_bigram_overlap() {
        let primary_title = chars("abcdefghijkl extra words");
        let primary_pairs = title_bigrams(&primary_title);
        let shorter_ok = chars("abcdefghijkl");
        let shorter_short = chars("abcdefghijk");
        assert!(related(
            &shorter_ok,
            &title_bigrams(&shorter_ok),
            &primary_title,
            &primary_pairs,
            T0,
            T0
        ));
        assert!(!related(
            &shorter_short,
            &title_bigrams(&shorter_short),
            &primary_title,
            &primary_pairs,
            T0,
            T0
        ));
    }

    #[test]
    fn bigram_gate_threshold_and_python_float_boundary() {
        let six = chars("abcdefg");
        let seven = chars("abcdefgh");
        // Same short titles: six pairs is below the >= 7 gate, seven pairs passes.
        assert!(!related(
            &six,
            &title_bigrams(&six),
            &six,
            &title_bigrams(&six),
            T0,
            T0
        ));
        assert!(related(
            &seven,
            &title_bigrams(&seven),
            &seven,
            &title_bigrams(&seven),
            T0,
            T0
        ));

        // union = pair_count + other_count - overlap.
        assert!(bigrams_related(29, 50, 29)); // 29 >= 0.58 * 50 == 28.999999999999996
        assert!(!bigrams_related(28, 50, 28));
        assert!(bigrams_related(58, 100, 58)); // 58 >= 0.58 * 100 == 57.99999999999999
        assert!(!bigrams_related(57, 100, 57));
    }

    #[test]
    fn time_window_is_absolute_two_days() {
        let title = chars("abcdefghijklmnop");
        let pairs = title_bigrams(&title);
        assert!(related(&title, &pairs, &title, &pairs, 10 * DAY, 8 * DAY));
        assert!(!related(
            &title,
            &pairs,
            &title,
            &pairs,
            10 * DAY,
            8 * DAY - 1
        ));
        assert!(related(&title, &pairs, &title, &pairs, 8 * DAY, 10 * DAY));
        assert!(!related(
            &title,
            &pairs,
            &title,
            &pairs,
            8 * DAY - 1,
            10 * DAY
        ));
        assert!(!related(
            &title,
            &pairs,
            &title,
            &pairs,
            i64::MAX,
            i64::MIN
        ));
    }

    #[test]
    fn grouping_preserves_order_dedupes_and_caps_coverage() {
        let base = "harbor authority approves revised ferry schedule";
        let stories = vec![
            make_story(
                "a",
                "Harbor authority approves revised ferry schedule",
                base,
                "BBC News",
                "bbc",
                T0,
            ),
            make_story(
                "b",
                "Harbor authority approves revised ferry schedule update",
                &format!("{} update", base),
                "DW",
                "dw",
                T0 - 60,
            ),
            make_story(
                "c",
                "Harbor authority approves revised ferry schedule!",
                base,
                "BBC News",
                "bbc-business",
                T0 - 60,
            ),
            make_story(
                "d",
                "Harbor authority approves revised ferry schedule tonight",
                base,
                "Quanta Magazine",
                "quanta",
                T0 - 120,
            ),
            make_story(
                "e",
                "Harbor authority approves revised ferry schedule recap",
                base,
                "Ars Technica",
                "ars",
                T0 - 180,
            ),
            make_story(
                "a",
                "Harbor authority approves revised ferry schedule duplicate",
                base,
                "Smithsonian Magazine",
                "smithsonian",
                T0 - 30,
            ),
            make_story(
                "f",
                "Harbor authority approves revised ferry schedule late",
                base,
                "DW",
                "dw",
                T0 - 2 * DAY - 1,
            ),
            make_story(
                "g",
                "Coastal telescope captures rare comet passage",
                "coastal telescope captures rare comet passage",
                "Quanta Magazine",
                "quanta",
                T0 - 200,
            ),
        ];
        let groups = group_stories(&stories);
        assert_eq!(groups.len(), 3);
        assert_eq!(groups[0].members, vec![0, 1, 2, 3, 4]);
        assert_eq!(groups[0].coverage.len(), 2);
        assert_eq!(groups[0].coverage[0].source, "dw");
        assert_eq!(
            groups[0].coverage[0].title,
            "Harbor authority approves revised ferry schedule update"
        );
        assert_eq!(groups[0].coverage[1].source, "quanta");
        assert_eq!(groups[1].members, vec![6]);
        assert!(groups[1].coverage.is_empty());
        assert_eq!(groups[2].members, vec![7]);
    }

    #[test]
    fn bigram_overlap_groups_astral_text_without_containment() {
        let base = "harbor authority approves revised ferry schedule \u{20000} edition 3";
        let variant = "report harbor authority approves revised ferry schedule \u{20000} roundup 3";
        let base_chars = chars(base);
        let variant_chars = chars(variant);
        assert!(!contains_scalars(&variant_chars, &base_chars));
        assert!(!contains_scalars(&base_chars, &variant_chars));
        let stories = vec![
            make_story(
                "x",
                "Harbor authority approves revised ferry schedule \u{20000} edition 3",
                base,
                "BBC News",
                "bbc",
                T0,
            ),
            make_story(
                "y",
                "Report: harbor authority approves revised ferry schedule \u{20000} roundup 3 \u{1F680}",
                variant,
                "DW",
                "dw",
                T0 - 120,
            ),
        ];
        let groups = group_stories(&stories);
        assert_eq!(groups.len(), 1);
        assert_eq!(groups[0].members, vec![0, 1]);
        assert_eq!(groups[0].coverage.len(), 1);
        assert_eq!(
            groups[0].coverage[0].title,
            "Report: harbor authority approves revised ferry schedule \u{20000} roundup 3 \u{1F680}"
        );
    }

    #[test]
    fn grouping_follows_input_order_not_timestamp_order() {
        let stories = vec![
            make_story(
                "z",
                "Coastal telescope captures rare comet passage",
                "coastal telescope captures rare comet passage",
                "BBC News",
                "bbc",
                T0 - 500,
            ),
            make_story(
                "a",
                "Harbor authority approves revised ferry schedule",
                "harbor authority approves revised ferry schedule",
                "DW",
                "dw",
                T0,
            ),
            make_story(
                "m",
                "Coastal telescope captures rare comet passage!",
                "coastal telescope captures rare comet passage",
                "Quanta Magazine",
                "quanta",
                T0 + 100,
            ),
        ];
        let groups = group_stories(&stories);
        assert_eq!(groups.len(), 2);
        // First group stays first even though its primary is older than story 1.
        assert_eq!(groups[0].members, vec![0, 2]);
        assert_eq!(groups[0].coverage.len(), 1);
        assert_eq!(groups[0].coverage[0].source, "quanta");
        assert_eq!(groups[1].members, vec![1]);
    }

    #[test]
    fn protocol_roundtrip_is_lossless_for_astral_scalars() {
        let stories = vec![
            make_story(
                "id-one",
                "Title \u{1F680} \u{20000}",
                "title\u{20000}",
                "DW",
                "dw",
                T0,
            ),
            make_story(
                "id-two",
                "Deseret \u{10428}\u{10429}",
                "deseret\u{10428}\u{10429}",
                "BBC News",
                "bbc",
                T0 - 90,
            ),
        ];
        let request = encode_request(&stories).expect("encode request");
        assert_eq!(&request[..4], &REQUEST_MAGIC[..]);
        // U+20000 is one little-endian u32 scalar, not a UTF-16 surrogate pair.
        assert!(request
            .windows(4)
            .any(|window| window == &[0x00u8, 0x00, 0x02, 0x00][..]));
        let decoded = decode_request(&request).expect("decode request");
        assert_eq!(decoded, stories);
        let groups = group_stories(&decoded);
        let response = encode_response(&groups).expect("encode response");
        assert_eq!(&response[..4], &RESPONSE_MAGIC[..]);
        assert_eq!(decode_response(&response).expect("decode response"), groups);
    }

    #[test]
    fn protocol_rejects_bad_frames_and_non_scalar_values() {
        fn raw_request(normalized_code: u32) -> Vec<u8> {
            let mut out = Vec::new();
            out.extend_from_slice(&REQUEST_MAGIC);
            push_len(&mut out, 1).unwrap();
            for value in ["id", "u", "s", "t", "p"] {
                push_string(&mut out, value).unwrap();
            }
            out.extend_from_slice(&0i64.to_le_bytes());
            push_len(&mut out, 1).unwrap();
            push_u32(&mut out, normalized_code);
            out
        }

        assert!(decode_request(&raw_request(0x20000)).is_ok());
        assert_eq!(
            decode_request(&raw_request(0xD800)),
            Err(Error::NonScalar(0xD800))
        );
        assert_eq!(
            decode_request(&raw_request(0x110000)),
            Err(Error::NonScalar(0x110000))
        );

        let mut bad_magic = raw_request(0x20000);
        bad_magic[0] = b'X';
        assert_eq!(decode_request(&bad_magic), Err(Error::BadMagic));

        let mut truncated = raw_request(0x20000);
        truncated.pop();
        assert_eq!(decode_request(&truncated), Err(Error::UnexpectedEof));

        let mut trailing = raw_request(0x20000);
        trailing.push(0);
        assert_eq!(decode_request(&trailing), Err(Error::TrailingBytes));

        let mut invalid_utf8 = raw_request(0x20000);
        invalid_utf8[12] = 0xFF; // first byte of the first string payload ("id")
        assert_eq!(decode_request(&invalid_utf8), Err(Error::InvalidUtf8));
    }

    #[test]
    fn empty_input_roundtrips_as_empty_groups() {
        let request = encode_request(&[]).unwrap();
        assert_eq!(request.len(), 8);
        assert_eq!(decode_request(&request).unwrap(), Vec::<Story>::new());
        let groups = group_stories(&[]);
        assert!(groups.is_empty());
        let response = encode_response(&groups).unwrap();
        assert_eq!(response.len(), 8);
        assert!(decode_response(&response).unwrap().is_empty());
    }
}

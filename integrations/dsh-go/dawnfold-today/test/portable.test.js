import test from 'node:test';
import assert from 'node:assert/strict';

import {
  EditionError,
  LIMITS,
  MAX_EDITION_BYTES,
  MAX_STORIES,
  buildRows,
  cleanText,
  formatDay,
  isValidDay,
  parseEditionText,
  parsePortableEdition,
  safeUrl,
} from '../lib/portable.js';
import { DAY, STORIES, makeEdition, makeStory } from './fixtures/edition.js';

function fails(code, fragment) {
  return (error) => {
    assert.ok(error instanceof EditionError, `expected EditionError, got ${error}`);
    assert.equal(error.code, code);
    if (fragment) assert.ok(error.message.includes(fragment), `missing "${fragment}" in "${error.message}"`);
    return true;
  };
}

test('a valid portable edition v1 keeps exactly its public fields', () => {
  const parsed = parsePortableEdition(makeEdition());
  assert.deepEqual(parsed, { schema: 1, day: DAY, stories: STORIES, skipped: 0 });
});

test('text input accepts a BOM, surrounding whitespace and bytes', () => {
  const json = JSON.stringify(makeEdition());
  assert.deepEqual(parseEditionText(`\uFEFF\n  ${json}  \n`), {
    schema: 1, day: DAY, stories: STORIES, skipped: 0,
  });
  const bytes = Buffer.from(json, 'utf8');
  assert.equal(parseEditionText(bytes).stories.length, 6);
});

test('unsupported or missing schema versions are refused cleanly', () => {
  assert.throws(
    () => parsePortableEdition(makeEdition({ schema: 2 })),
    fails('unsupported-schema', 'schema 2'),
  );
  assert.throws(
    () => parsePortableEdition(makeEdition({ schema: 0 })),
    fails('unsupported-schema', 'schema 0'),
  );
  assert.throws(
    () => parsePortableEdition(makeEdition({ schema: '1' })),
    fails('unsupported-schema', 'schema 1'),
  );
  const missing = makeEdition();
  delete missing.schema;
  assert.throws(() => parsePortableEdition(missing), fails('unsupported-schema', 'schema 1'));
});

test('broken envelopes are refused with fixed messages', () => {
  for (const value of [null, undefined, 'text', 7, [], [makeEdition()]]) {
    assert.throws(() => parsePortableEdition(value), fails('invalid-edition', 'unexpected shape'));
  }
  for (const day of ['2026-02-30', '2026-13-01', '2026-00-10', '2026-1-01', '20260101', '', 20260101, null]) {
    assert.throws(() => parsePortableEdition(makeEdition({ day })), fails('invalid-day', 'YYYY-MM-DD'));
  }
  for (const stories of [{}, 'none', null, undefined]) {
    assert.throws(() => parsePortableEdition(makeEdition({ stories })), fails('invalid-stories', 'story list'));
  }
});

test('empty output, bad JSON and oversized output are distinct failures', () => {
  assert.throws(() => parseEditionText(''), fails('empty', 'empty edition'));
  assert.throws(() => parseEditionText('   \n\t  '), fails('empty', 'empty edition'));
  assert.throws(() => parseEditionText('  \uFEFF  '), fails('empty', 'empty edition'));
  assert.throws(() => parseEditionText('{"schema":1,'), fails('invalid-json', 'could not read'));
  assert.throws(() => parseEditionText('[]'), fails('invalid-edition', 'unexpected shape'));
  const huge = `"${'x'.repeat(MAX_EDITION_BYTES)}"`;
  assert.throws(() => parseEditionText(huge), fails('too-large', 'larger'));
  assert.throws(() => parseEditionText(42), fails('invalid-edition', 'unexpected shape'));
});

test('invalid stories are skipped and counted, not fatal', () => {
  const edition = makeEdition({
    stories: [
      makeStory({ id: 'kept-1' }),
      makeStory({ title: '   ' }),
      makeStory({ id: '' }),
      makeStory({ url: 'http://news.example.org/insecure' }),
      makeStory({ url: 'javascript:alert(1)' }),
      makeStory({ url: 'data:text/html,<script>alert(1)</script>' }),
      makeStory({ url: 'https://user:secret@news.example.org/private' }),
      makeStory({ url: 'https://news.example.org/has space' }),
      makeStory({ url: 'https://news.example.org/' + 'a'.repeat(LIMITS.url) }),
      null,
      'not an object',
      [],
      makeStory({ id: 'kept-2', url: 'https://news.example.org/second' }),
    ],
  });
  const parsed = parsePortableEdition(edition);
  assert.deepEqual(parsed.stories.map((story) => story.id), ['kept-1', 'kept-2']);
  assert.equal(parsed.skipped, 11);
});

test('more than the story cap keeps the first stories and counts the rest', () => {
  const stories = Array.from({ length: MAX_STORIES + 6 }, (_, index) => makeStory({ id: `story-${index}` }));
  const parsed = parsePortableEdition(makeEdition({ stories }));
  assert.equal(parsed.stories.length, MAX_STORIES);
  assert.equal(parsed.skipped, 6);
  assert.equal(parsed.stories[0].id, 'story-0');
  assert.equal(parsed.stories.at(-1).id, `story-${MAX_STORIES - 1}`);
});

test('older stories with missing optional fields still render sensibly', () => {
  const legacy = {
    id: 'legacy-story',
    title: 'An older cached story',
    url: 'https://news.example.org/legacy',
  };
  const parsed = parsePortableEdition(makeEdition({ stories: [legacy] }));
  assert.deepEqual(parsed.stories, [{
    id: 'legacy-story',
    title: 'An older cached story',
    summary: '',
    url: 'https://news.example.org/legacy',
    source: 'Unknown source',
    at: null,
    kind: 'article',
  }]);
  assert.equal(parsed.skipped, 0);
});

test('kinds are normalized and unknown kinds fall back to article', () => {
  const parsed = parsePortableEdition(makeEdition({
    stories: [
      makeStory({ id: 'a', kind: 'Video' }),
      makeStory({ id: 'b', kind: 'podcast' }),
      makeStory({ id: 'c', kind: '../../bin/sh' }),
      makeStory({ id: 'd', kind: 7 }),
      makeStory({ id: 'e', kind: null }),
    ],
  }));
  assert.deepEqual(parsed.stories.map((story) => story.kind), ['video', 'podcast', 'article', 'article', 'article']);
});

test('timestamps are kept only when they are non-negative safe integers', () => {
  const values = [
    [1798416000, 1798416000],
    [0, 0],
    [-1, null],
    [1.5, null],
    ['1798416000', null],
    [undefined, null],
    [Number.MAX_SAFE_INTEGER + 1, null],
  ];
  const stories = values.map(([at], index) => makeStory({ id: `time-${index}`, at }));
  const parsed = parsePortableEdition(makeEdition({ stories }));
  assert.deepEqual(parsed.stories.map((story) => story.at), values.map(([, expected]) => expected));
});

test('unknown and private-looking fields never survive parsing', () => {
  const raw = makeEdition({
    notes: 'PRIVATE_NOTE_TOKEN',
    keywords: ['PRIVATE_KEYWORD_TOKEN'],
    reason: 'PRIVATE_REASON_TOKEN',
    path: 'C:\\FixtureRoot\\private\\PROFILE_TOKEN',
  });
  raw.stories[0] = {
    ...raw.stories[0],
    reason: 'PRIVATE_STORY_REASON_TOKEN',
    notes: 'PRIVATE_STORY_NOTE_TOKEN',
    private: true,
  };
  const parsed = parsePortableEdition(raw);
  const text = JSON.stringify(parsed);
  for (const secret of ['PRIVATE_NOTE_TOKEN', 'PRIVATE_KEYWORD_TOKEN', 'PRIVATE_REASON_TOKEN', 'PROFILE_TOKEN', 'PRIVATE_STORY_REASON_TOKEN', 'PRIVATE_STORY_NOTE_TOKEN']) {
    assert.ok(!text.includes(secret), `leaked ${secret}`);
  }
  assert.deepEqual(Object.keys(parsed), ['schema', 'day', 'stories', 'skipped']);
  assert.deepEqual(Object.keys(parsed.stories[0]), ['id', 'title', 'summary', 'url', 'source', 'at', 'kind']);
});

test('cleanText strips controls and bidi marks, keeps markup literal and caps by code point', () => {
  assert.equal(
    cleanText('  Line one\nline two\t **bold** <script>alert(1)</script>  ', 200),
    'Line one line two **bold** <script>alert(1)</script>',
  );
  assert.equal(cleanText('Safe\u202Ename\u200B\u0000here', 200), 'Safe name here');
  assert.equal(cleanText('a\r\nb', 200), 'a b');
  assert.equal(cleanText('😀'.repeat(10), 5), '😀😀😀😀…');
  assert.equal(cleanText('😀'.repeat(10), 1), '😀');
  assert.equal(cleanText('abc', 10), 'abc');
  assert.equal(cleanText('abc', 0), '');
  assert.equal(cleanText(123, 10), '');
  assert.equal(cleanText(null, 10), '');
  assert.equal(cleanText('  hello   world  ', 200), 'hello world');
});

test('safeUrl accepts only credential-free https addresses within bounds', () => {
  assert.equal(safeUrl('https://news.example.org/a?b=1#c'), 'https://news.example.org/a?b=1#c');
  assert.equal(safeUrl('  https://news.example.org/a  '), 'https://news.example.org/a');
  for (const bad of [
    'http://news.example.org/a',
    'javascript:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    'file:///etc/passwd',
    'https://user:pass@news.example.org/',
    'https://user@news.example.org/',
    'https://news.example.org/has space',
    'https://news.example.org/a\nb',
    'https://',
    'not a url',
    '',
    null,
    42,
    'https://news.example.org/' + 'a'.repeat(LIMITS.url),
  ]) {
    assert.equal(safeUrl(bad), '', `expected rejection for ${String(bad)}`);
  }
});

test('days are validated as real calendar dates and formatted in English', () => {
  assert.equal(isValidDay('2026-12-28'), true);
  assert.equal(isValidDay('2024-02-29'), true);
  assert.equal(isValidDay('2025-02-29'), false);
  assert.equal(isValidDay('2026-04-31'), false);
  assert.equal(formatDay('2026-12-28'), 'Monday, December 28, 2026');
  assert.equal(formatDay('2024-02-29'), 'Thursday, February 29, 2024');
  assert.equal(formatDay('2026-01-01'), 'Thursday, January 1, 2026');
  assert.equal(formatDay('not-a-day'), 'Today');
});

test('buildRows produces aligned rows, links and open actions', () => {
  const parsed = parsePortableEdition(makeEdition());
  const { rows, links, dropped } = buildRows(parsed.stories);
  assert.equal(dropped, 0);
  assert.equal(rows.length, 6);
  assert.deepEqual(links, parsed.stories.map((story) => story.url));
  assert.deepEqual(rows[5], {
    title: STORIES[5].title,
    subtitle: `${STORIES[5].source} · ${STORIES[5].summary}`,
    trailing: 'Video',
    icon: 'video',
    action: { id: 'open', args: { index: 5 } },
  });
  assert.equal(rows[0].trailing, 'Article');
  assert.equal(rows[0].icon, 'article');
  rows.forEach((row, index) => assert.deepEqual(row.action, { id: 'open', args: { index } }));
  assert.deepEqual(buildRows([]), { rows: [], links: [], dropped: 0 });
});

test('buildRows keeps the six-story case inside the data budget even with worst-case text', () => {
  const stress = makeStory({
    id: 'x'.repeat(500),
    title: '😀'.repeat(500),
    summary: '😀'.repeat(1000),
    source: '😀'.repeat(500),
    url: 'https://news.example.org/' + 'a'.repeat(1900),
  });
  const parsed = parsePortableEdition(makeEdition({
    stories: Array.from({ length: 6 }, (_, index) => ({ ...stress, id: `stress-${index}` })),
  }));
  const { rows, links, dropped } = buildRows(parsed.stories);
  assert.equal(dropped, 0);
  assert.equal(rows.length, 6);
  assert.equal(links.length, 6);
  assert.ok(Buffer.byteLength(JSON.stringify(rows), 'utf8') <= LIMITS.rowsBytes);
  for (const row of rows) {
    assert.ok([...row.title].length <= LIMITS.title);
    assert.ok([...row.subtitle].length <= LIMITS.source + 3 + LIMITS.summary);
  }
});

test('buildRows stays under budget and keeps links aligned when the list cannot fit', () => {
  const stress = makeStory({
    title: '😀'.repeat(300),
    summary: '😀'.repeat(600),
    source: '😀'.repeat(300),
  });
  const stories = Array.from({ length: 30 }, (_, index) => ({
    ...parsePortableEdition(makeEdition({ stories: [{ ...stress, id: `s-${index}` }] })).stories[0],
    id: `s-${index}`,
  }));
  const { rows, links, dropped } = buildRows(stories);
  assert.ok(rows.length >= 1 && rows.length < stories.length);
  assert.equal(dropped, stories.length - rows.length);
  assert.equal(links.length, rows.length);
  assert.ok(Buffer.byteLength(JSON.stringify(rows), 'utf8') <= LIMITS.rowsBytes);
  rows.forEach((row, index) => {
    assert.deepEqual(row.action, { id: 'open', args: { index } });
    assert.equal(links[index], stories[index].url);
  });
});

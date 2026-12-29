// Portable edition v1 for Dawnfold. The plugin reads only the documented
// public fields; anything else the producer sends is ignored and never emitted.
//
// Shape: { schema: 1, day: "YYYY-MM-DD", stories: [{ id, title, summary, url,
//          source, at, kind }] }

export const PORTABLE_SCHEMA = 1;
export const MAX_EDITION_BYTES = 256 * 1024;
export const MAX_STORIES = 24;
export const LIMITS = Object.freeze({
  id: 96,
  title: 160,
  summary: 280,
  source: 64,
  url: 2048,
  rowsBytes: 24 * 1024,
});

/**
 * Expected failure with a fixed, user-presentable English message. Messages
 * never embed CLI stdout, stderr, argv or paths.
 */
export class EditionError extends Error {
  constructor(code, message) {
    super(message);
    this.name = 'EditionError';
    this.code = code;
  }
}

// C0/C1 controls, bidi overrides and invisible separators that could spoof the
// receipt. Everything else, including "<" and "&", stays literal text.
const UNSAFE_TEXT = /[\u0000-\u001f\u007f-\u009f\u200b\u200e\u200f\u202a-\u202e\u2060-\u2069\ufeff]/g;
const DAY_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const KIND_RE = /^[a-z][a-z0-9_-]{0,23}$/;
const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const MONTHS = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
];

/** Collapse whitespace/control characters and cap by Unicode code points. */
export function cleanText(value, max) {
  if (typeof value !== 'string') return '';
  const text = value.replace(UNSAFE_TEXT, ' ').replace(/\s+/g, ' ').trim();
  const chars = Array.from(text);
  if (chars.length <= max) return text;
  if (max <= 1) return chars.slice(0, Math.max(0, max)).join('');
  return chars.slice(0, max - 1).join('').trimEnd() + '…';
}

/** Only absolute, credential-free https URLs survive. */
export function safeUrl(value) {
  if (typeof value !== 'string') return '';
  const raw = value.trim();
  if (!raw || raw.length > LIMITS.url || /[\s\u0000-\u001f\u007f]/.test(raw)) return '';
  let url;
  try {
    url = new URL(raw);
  } catch {
    return '';
  }
  if (url.protocol !== 'https:' || !url.hostname || url.username || url.password) return '';
  return url.href.length <= LIMITS.url ? url.href : '';
}

function utcDate(year, month, day) {
  const date = new Date(0);
  date.setUTCHours(0, 0, 0, 0);
  date.setUTCFullYear(year, month - 1, day);
  return date;
}

export function isValidDay(value) {
  if (typeof value !== 'string') return false;
  const match = DAY_RE.exec(value);
  if (!match) return false;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (month < 1 || month > 12 || day < 1 || day > 31) return false;
  const date = utcDate(year, month, day);
  return date.getUTCFullYear() === year
    && date.getUTCMonth() === month - 1
    && date.getUTCDate() === day;
}

export function formatDay(day) {
  if (!isValidDay(day)) return 'Today';
  const [year, month, date] = day.split('-').map(Number);
  const value = utcDate(year, month, date);
  return `${WEEKDAYS[value.getUTCDay()]}, ${MONTHS[month - 1]} ${date}, ${String(year).padStart(4, '0')}`;
}

/**
 * Validate and normalize a parsed portable edition v1 object. Invalid stories
 * are skipped and counted; a broken envelope is refused with an EditionError.
 */
export function parsePortableEdition(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new EditionError('invalid-edition', 'Dawnfold returned an edition in an unexpected shape.');
  }
  if (value.schema !== PORTABLE_SCHEMA) {
    if (Number.isInteger(value.schema)) {
      throw new EditionError(
        'unsupported-schema',
        `Portable edition schema ${value.schema} is not supported; this panel reads schema 1.`,
      );
    }
    throw new EditionError('unsupported-schema', 'This panel reads portable edition schema 1.');
  }
  if (!isValidDay(value.day)) {
    throw new EditionError('invalid-day', 'The edition date is missing or not a valid YYYY-MM-DD day.');
  }
  if (!Array.isArray(value.stories)) {
    throw new EditionError('invalid-stories', 'The edition has no story list.');
  }

  const limit = Math.min(value.stories.length, MAX_STORIES);
  let skipped = value.stories.length - limit;
  const stories = [];
  for (let index = 0; index < limit; index += 1) {
    const raw = value.stories[index];
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
      skipped += 1;
      continue;
    }
    const id = cleanText(raw.id, LIMITS.id);
    const title = cleanText(raw.title, LIMITS.title);
    const url = safeUrl(raw.url);
    if (!id || !title || !url) {
      skipped += 1;
      continue;
    }
    const summary = cleanText(raw.summary, LIMITS.summary);
    const source = cleanText(raw.source, LIMITS.source) || 'Unknown source';
    let kind = typeof raw.kind === 'string' ? raw.kind.trim().toLowerCase() : '';
    if (!KIND_RE.test(kind)) kind = 'article';
    const at = Number.isSafeInteger(raw.at) && raw.at >= 0 ? raw.at : null;
    stories.push({ id, title, summary, url, source, at, kind });
  }
  return { schema: PORTABLE_SCHEMA, day: value.day, stories, skipped };
}

/** Parse the CLI's stdout text (string or bytes) as a portable edition v1. */
export function parseEditionText(input) {
  let text;
  if (typeof input === 'string') text = input;
  else if (input instanceof Uint8Array) text = Buffer.from(input).toString('utf8');
  else throw new EditionError('invalid-edition', 'Dawnfold returned an edition in an unexpected shape.');

  if (Buffer.byteLength(text, 'utf8') > MAX_EDITION_BYTES) {
    throw new EditionError('too-large', "Dawnfold's edition is larger than this panel accepts.");
  }
  const trimmed = text.trim().replace(/^\uFEFF/, '').trim();
  if (!trimmed) throw new EditionError('empty', 'Dawnfold returned an empty edition.');
  let parsed;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    throw new EditionError('invalid-json', 'Dawnfold returned an edition this panel could not read.');
  }
  return parsePortableEdition(parsed);
}

function rowFor(story, index, summaryLimit) {
  const summary = summaryLimit > 0 && story.summary ? cleanText(story.summary, summaryLimit) : '';
  const video = story.kind === 'video';
  return {
    title: story.title,
    subtitle: summary ? `${story.source} · ${summary}` : story.source,
    trailing: video ? 'Video' : 'Article',
    icon: video ? 'video' : 'article',
    action: { id: 'open', args: { index } },
  };
}

/**
 * Build the list rows and the parallel link table for the panel's data model.
 * `links[i]` is always the URL belonging to `rows[i]`. Rows stay inside the
 * 24 KiB data-push budget; anything dropped is counted in `dropped`.
 */
export function buildRows(stories) {
  let summaryLimit = LIMITS.summary;
  for (;;) {
    const rows = stories.map((story, index) => rowFor(story, index, summaryLimit));
    if (Buffer.byteLength(JSON.stringify(rows), 'utf8') <= LIMITS.rowsBytes) {
      return { rows, links: stories.map((story) => story.url), dropped: 0 };
    }
    if (summaryLimit > 0) {
      summaryLimit = Math.max(0, Math.min(summaryLimit - 20, Math.floor(summaryLimit / 2)));
      continue;
    }
    const kept = [];
    for (const row of rows) {
      if (Buffer.byteLength(JSON.stringify([...kept, row]), 'utf8') > LIMITS.rowsBytes) break;
      kept.push(row);
    }
    return {
      rows: kept,
      links: stories.slice(0, kept.length).map((story) => story.url),
      dropped: stories.length - kept.length,
    };
  }
}

// Synthetic portable edition v1 fixtures. Every title, source and URL below is
// invented for tests; nothing here comes from a real edition or private state.

export const DAY = '2026-12-28';
export const BASE_TIME = 1798416000; // 2026-12-28T00:00:00Z

export const STORIES = [
  {
    id: 'story-flood-warning',
    title: 'Coastal cities agree on shared flood warning system',
    summary: 'Six ports will exchange tide and rainfall readings through one public feed.',
    url: 'https://news.example.org/world/flood-warning',
    source: 'Example World News',
    at: BASE_TIME,
    kind: 'article',
  },
  {
    id: 'story-rail-link',
    title: 'Regional rail link opens after four years of repairs',
    summary: 'The first trains carried passengers between two inland towns on Monday morning.',
    url: 'https://daily.example.org/transport/rail-link',
    source: 'Example Daily',
    at: BASE_TIME + 3600,
    kind: 'article',
  },
  {
    id: 'story-library-hours',
    title: 'Public libraries expand evening hours for students',
    summary: 'Three branches will stay open until 22:00 during the winter exam period.',
    url: 'https://city.example.org/library-hours',
    source: 'Example City Desk',
    at: BASE_TIME + 7200,
    kind: 'article',
  },
  {
    id: 'story-tree-cover',
    title: 'Researchers publish open dataset on urban tree cover',
    summary: 'The release covers 120 neighbourhoods and four years of street-level surveys.',
    url: 'https://science.example.org/tree-cover-dataset',
    source: 'Example Science',
    at: BASE_TIME + 10800,
    kind: 'article',
  },
  {
    id: 'story-map-collection',
    title: 'Museum restores 19th-century map collection',
    summary: 'Conservators repaired 40 folded sheets and digitised them for public viewing.',
    url: 'https://culture.example.org/map-collection',
    source: 'Example Culture',
    at: BASE_TIME + 14400,
    kind: 'article',
  },
  {
    id: 'story-weather-station',
    title: 'Explainer: How a community weather station works',
    summary: 'A short video walks through the sensors a neighbourhood group built and shares.',
    url: 'https://video.example.org/watch/weather-station',
    source: 'Example Video',
    at: BASE_TIME + 18000,
    kind: 'video',
  },
];

export function makeStory(overrides = {}) {
  return { ...STORIES[0], ...overrides };
}

export function makeEdition(overrides = {}) {
  return {
    schema: 1,
    day: DAY,
    stories: STORIES.map((story) => ({ ...story })),
    ...overrides,
  };
}

export function normalizedEdition(overrides = {}) {
  return {
    schema: 1,
    day: DAY,
    stories: STORIES.map((story) => ({ ...story })),
    skipped: 0,
    ...overrides,
  };
}

/** Wait one macrotask so queued microtasks and emits have all run. */
export function flush() {
  return new Promise((resolve) => {
    setImmediate(resolve);
  });
}

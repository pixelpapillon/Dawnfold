import test from 'node:test';
import assert from 'node:assert/strict';

import { FRESH_MS, createTodayService } from '../lib/service.js';
import { EditionError, parsePortableEdition } from '../lib/portable.js';
import { DAY, STORIES, flush, makeEdition, makeStory, normalizedEdition } from './fixtures/edition.js';

function makeFakeRunner() {
  const calls = [];
  return {
    calls,
    run(options = {}) {
      let resolve;
      let reject;
      const promise = new Promise((res, rej) => {
        resolve = res;
        reject = rej;
      });
      const call = { options, promise, resolve, reject, cancelled: false };
      if (options && typeof options.registerCancel === 'function') {
        options.registerCancel(() => {
          call.cancelled = true;
        });
      }
      calls.push(call);
      return promise;
    },
  };
}

test('the first subscriber gets loading data, then the six-story edition', async () => {
  const runner = makeFakeRunner();
  const service = createTodayService({ runner, now: () => 1000 });
  const updates = [];
  const stop = service.subscribe((data) => updates.push(data));

  assert.equal(runner.calls.length, 1);
  assert.equal(typeof runner.calls[0].options.registerCancel, 'function');
  assert.deepEqual(updates, [{ heading: 'Dawnfold Today', status: "Loading today's edition...", rows: [] }]);

  runner.calls[0].resolve(normalizedEdition());
  await flush();

  assert.equal(updates.length, 2);
  assert.equal(updates[1].heading, 'Dawnfold Today · Monday, December 28, 2026');
  assert.equal(updates[1].status, '6 stories · Cached');
  assert.equal(updates[1].rows.length, 6);
  assert.equal(updates[1].rows[0].title, STORIES[0].title);
  assert.equal(updates[1].rows[5].icon, 'video');
  stop();
});

test('subscribers inside the freshness window reuse the loaded edition', async () => {
  let clock = 1000;
  const runner = makeFakeRunner();
  const service = createTodayService({ runner, now: () => clock });

  const first = [];
  service.subscribe((data) => first.push(data));
  runner.calls[0].resolve(normalizedEdition());
  await flush();

  const second = [];
  service.subscribe((data) => second.push(data));
  assert.equal(runner.calls.length, 1);
  assert.equal(second.length, 1);
  assert.equal(second[0].rows.length, 6);
  assert.equal(second[0].status, '6 stories · Cached');

  clock += FRESH_MS + 1;
  const third = [];
  service.subscribe((data) => third.push(data));
  assert.equal(runner.calls.length, 2);
  assert.equal(third.length, 1);
  assert.equal(third[0].status, '6 stories · Cached · Refreshing...');
  assert.equal(third[0].rows.length, 6);

  runner.calls[1].resolve(normalizedEdition({ skipped: 1 }));
  await flush();
  assert.equal(third.at(-1).status, '6 stories · 1 skipped · Cached');
});

test('refresh is single-flight, shows refreshing state and updates the day', async () => {
  const runner = makeFakeRunner();
  const service = createTodayService({ runner, now: () => 1000 });
  const updates = [];
  service.subscribe((data) => updates.push(data));
  runner.calls[0].resolve(normalizedEdition());
  await flush();

  const pending = service.refresh();
  await flush();
  assert.equal(runner.calls.length, 2);
  assert.equal(updates.at(-1).status, '6 stories · Cached · Refreshing...');
  assert.equal(updates.at(-1).rows.length, 6);

  assert.equal(service.refresh(), pending);
  service.refresh();
  assert.equal(runner.calls.length, 2);

  runner.calls[1].resolve(normalizedEdition({ day: '2026-12-29' }));
  await pending;
  await flush();

  assert.equal(updates.at(-1).heading, 'Dawnfold Today · Tuesday, December 29, 2026');
  assert.equal(updates.at(-1).status, '6 stories · Cached');
});

test('a failure before any edition shows a safe message and refresh retries', async () => {
  const runner = makeFakeRunner();
  const service = createTodayService({ runner, now: () => 1000 });
  const updates = [];
  service.subscribe((data) => updates.push(data));

  const note = 'Dawnfold was not found on this host. Install Dawnfold on the same host, or point DAWNFOLD_BIN at its executable.';
  runner.calls[0].reject(new EditionError('not-installed', note));
  await flush();

  assert.equal(updates.at(-1).status, `${note} Tap Refresh to retry.`);
  assert.deepEqual(updates.at(-1).rows, []);
  assert.equal(updates.at(-1).heading, 'Dawnfold Today');

  const retry = service.refresh();
  await flush();
  assert.equal(runner.calls.length, 2);
  assert.equal(updates.at(-1).status, "Loading today's edition...");

  runner.calls[1].resolve(normalizedEdition());
  await retry;
  await flush();
  assert.equal(updates.at(-1).status, '6 stories · Cached');
  assert.equal(updates.at(-1).rows.length, 6);
});

test('a failure after an edition keeps the last edition and clears the notice on success', async () => {
  const runner = makeFakeRunner();
  const service = createTodayService({ runner, now: () => 1000 });
  const updates = [];
  service.subscribe((data) => updates.push(data));
  runner.calls[0].resolve(normalizedEdition());
  await flush();

  const pending = service.refresh();
  await flush();
  runner.calls[1].reject(new EditionError('timeout', 'Dawnfold did not answer in time.'));
  await pending;
  await flush();

  const stale = updates.at(-1);
  assert.equal(stale.heading, 'Dawnfold Today · Monday, December 28, 2026');
  assert.equal(stale.rows.length, 6);
  assert.equal(stale.status, '6 stories · Cached · Stale · Dawnfold did not answer in time. Tap Refresh to retry.');

  const again = service.refresh();
  await flush();
  runner.calls[2].resolve(normalizedEdition({ skipped: 1 }));
  await again;
  await flush();
  assert.equal(updates.at(-1).status, '6 stories · 1 skipped · Cached');
  assert.equal(updates.at(-1).rows.length, 6);
});

test('unsubscribing stops delivery and a throwing listener does not block others', async () => {
  const runner = makeFakeRunner();
  const service = createTodayService({ runner, now: () => 1000 });
  const a = [];
  const b = [];

  service.subscribe(() => {
    throw new Error('listener bug');
  });
  service.subscribe((data) => b.push(data));
  const stopA = service.subscribe((data) => a.push(data));

  assert.equal(a.length, 1);
  assert.equal(b.length, 1);
  runner.calls[0].resolve(normalizedEdition());
  await flush();
  assert.equal(a.length, 2);
  assert.equal(b.length, 2);

  stopA();
  const pending = service.refresh();
  await flush();
  assert.equal(a.length, 2);
  assert.equal(b.length, 3);
  assert.equal(b.at(-1).status, '6 stories · Cached · Refreshing...');

  runner.calls[1].resolve(normalizedEdition());
  await pending;
  await flush();
  assert.equal(a.length, 2);
  assert.equal(b.length, 4);
  assert.equal(b.at(-1).status, '6 stories · Cached');
});

test('dispose cancels the in-flight run and ignores everything after it', async () => {
  const runner = makeFakeRunner();
  const service = createTodayService({ runner, now: () => 1000 });
  const updates = [];
  service.subscribe((data) => updates.push(data));
  assert.equal(updates.length, 1);
  assert.equal(runner.calls.length, 1);

  service.dispose();
  assert.equal(runner.calls[0].cancelled, true);

  runner.calls[0].resolve(normalizedEdition());
  await flush();
  assert.equal(updates.length, 1);

  const late = service.subscribe((data) => updates.push(data));
  assert.equal(typeof late, 'function');
  late();
  await service.refresh();
  await flush();
  assert.equal(runner.calls.length, 1);
  assert.equal(updates.length, 1);
  assert.equal(service.linkFor({ index: 0 }), undefined);
});

test('linkFor only trusts an integer index into the shown rows', async () => {
  const runner = makeFakeRunner();
  const service = createTodayService({ runner, now: () => 1000 });
  service.subscribe(() => {});
  assert.equal(service.linkFor({ index: 0 }), undefined);

  runner.calls[0].resolve(normalizedEdition());
  await flush();

  assert.deepEqual(service.linkFor({ index: 2 }), { type: 'link', url: STORIES[2].url });
  assert.deepEqual(
    service.linkFor({ index: 2, url: 'https://evil.example/', command: 'whoami', args: ['--json'] }),
    { type: 'link', url: STORIES[2].url },
  );
  for (const bad of [null, undefined, '0', 2, [], {}, { index: 6 }, { index: -1 }, { index: '0' }, { index: 1.5 }, { index: null }]) {
    assert.equal(service.linkFor(bad), undefined, `accepted ${JSON.stringify(bad)}`);
  }
});

test('status lines are honest for skipped, empty and one-story editions', async () => {
  const cases = [
    [normalizedEdition({ skipped: 2 }), '6 stories · 2 skipped · Cached'],
    [{ schema: 1, day: DAY, stories: [], skipped: 0 }, "No stories in today's edition. Refresh to retry."],
    [{ schema: 1, day: DAY, stories: [], skipped: 3 }, "No readable stories in today's edition (3 skipped). Refresh to retry."],
    [{ schema: 1, day: DAY, stories: [STORIES[0]], skipped: 0 }, '1 story · Cached'],
  ];
  for (const [edition, expected] of cases) {
    const runner = makeFakeRunner();
    const service = createTodayService({ runner, now: () => 1000 });
    const updates = [];
    service.subscribe((data) => updates.push(data));
    runner.calls[0].resolve(edition);
    await flush();
    assert.equal(updates.at(-1).status, expected);
  }
});

test('rows dropped for the data budget are reported and cannot be linked', async () => {
  const rawStress = makeStory({
    title: '😀'.repeat(300),
    summary: '😀'.repeat(600),
    source: '😀'.repeat(300),
  });
  const stories = Array.from({ length: 30 }, (_, index) => ({
    ...parsePortableEdition(makeEdition({ stories: [{ ...rawStress, id: `s-${index}` }] })).stories[0],
    id: `s-${index}`,
  }));
  const runner = makeFakeRunner();
  const service = createTodayService({ runner, now: () => 1000 });
  const updates = [];
  service.subscribe((data) => updates.push(data));
  runner.calls[0].resolve({ schema: 1, day: DAY, stories, skipped: 0 });
  await flush();

  const last = updates.at(-1);
  assert.ok(last.rows.length >= 1 && last.rows.length < stories.length);
  const dropped = stories.length - last.rows.length;
  const noun = last.rows.length === 1 ? 'story' : 'stories';
  assert.equal(last.status, `${last.rows.length} ${noun} · ${dropped} skipped · Cached`);
  assert.equal(service.linkFor({ index: last.rows.length - 1 }).url, stories[last.rows.length - 1].url);
  assert.equal(service.linkFor({ index: last.rows.length }), undefined);
});

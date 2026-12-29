import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

import * as plugin from '../lib/index.js';
import { flush, makeEdition } from './fixtures/edition.js';
import { makeFakeExec } from './fixtures/fake-exec.js';

const ROOT = fileURLToPath(new URL('..', import.meta.url));
const pkg = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'));
const manifest = pkg.dshGo;
const editionJson = JSON.stringify(makeEdition());

function makeHost({ bridge = true } = {}) {
  const injected = [];
  const panels = new Map();
  const disposers = [];
  const dshGo = {
    panel(id, definition) {
      panels.set(id, definition);
      return () => panels.delete(id);
    },
  };
  const inner = {
    dshGo,
    effect(fn) {
      const stop = fn();
      if (typeof stop === 'function') disposers.push(stop);
    },
  };
  const ctx = {
    inject(deps, callback) {
      injected.push(Array.from(deps));
      if (bridge && Array.isArray(deps) && deps.includes('dshGo')) callback(inner);
    },
    effect(fn) {
      const stop = fn();
      if (typeof stop === 'function') disposers.push(stop);
    },
  };
  return { ctx, injected, panels, disposers };
}

function inspect(view) {
  const bindings = [];
  const actionIds = new Set();
  let nodes = 0;
  let depth = 0;
  function walk(value, level) {
    if (!value || typeof value !== 'object') return;
    if (Array.isArray(value)) {
      for (const item of value) walk(item, level);
      return;
    }
    depth = Math.max(depth, level);
    if (typeof value.type === 'string') nodes += 1;
    if (Object.keys(value).length === 1 && typeof value.$ === 'string') bindings.push(value.$);
    if (typeof value.action === 'string') actionIds.add(value.action);
    if (value.action && typeof value.action === 'object' && typeof value.action.id === 'string') {
      actionIds.add(value.action.id);
    }
    for (const child of Object.values(value)) walk(child, level + 1);
  }
  walk(view, 1);
  return { bindings, actionIds, nodes, depth };
}

test('package manifest follows the documented dshGo v1 rules', () => {
  const ID = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$/;
  const NAME = /^(@[a-z0-9][a-z0-9._~-]*\/)?[a-z0-9][a-z0-9._~-]*$/;
  assert.match(pkg.name, NAME);
  assert.equal(manifest.v, 1);
  assert.ok(Buffer.byteLength(JSON.stringify(manifest), 'utf8') <= 16 * 1024);

  const seen = new Set();
  for (const [surface, entries] of Object.entries(manifest.contributes)) {
    assert.ok(Array.isArray(entries), surface);
    for (const entry of entries) {
      assert.match(entry.id, ID);
      assert.ok(!seen.has(entry.id), `duplicate contribution id ${entry.id}`);
      seen.add(entry.id);
    }
  }

  assert.deepEqual(Object.keys(manifest.contributes), ['panels']);
  const panels = manifest.contributes.panels;
  assert.equal(panels.length, 1);
  const panel = panels[0];
  assert.equal(panel.id, plugin.PANEL_ID);
  assert.equal(panel.icon, 'today');
  assert.deepEqual(Object.keys(panel).sort(), ['icon', 'id', 'placement', 'title']);
  const allowedPlacements = new Set(['session.tab', 'features', 'chat.panel', 'plugin']);
  assert.ok(panel.placement.length >= 1);
  for (const placement of panel.placement) assert.ok(allowedPlacements.has(placement), placement);

  for (const locale of ['en']) {
    const title = panel.title[locale];
    assert.equal(typeof title, 'string');
    assert.ok([...title].length <= 16, `panel title ${locale} is ${[...title].length}`);
    const pluginTitle = manifest.title[locale];
    assert.ok([...pluginTitle].length <= 24);
  }

  // No input wants: the panel never asks for draft, clipboard or message text.
  assert.equal(manifest.wants, undefined);
  assert.equal(manifest.contributes['composer.actions'], undefined);
  assert.equal(manifest.contributes['message.actions'], undefined);
  assert.equal(manifest.contributes['composer.strip'], undefined);
});

test('package metadata, patch and files agree with the DSH bundle layout', () => {
  assert.equal(pkg.type, 'module');
  assert.equal(pkg.main, './lib/index.js');
  assert.equal(pkg.exports['.'], './lib/index.js');
  assert.equal(pkg.exports['./package.json'], './package.json');
  assert.equal(pkg.dsh.bundle.patch, './cordis.patch.yml');
  assert.ok(existsSync(join(ROOT, 'cordis.patch.yml')));
  const patch = readFileSync(join(ROOT, 'cordis.patch.yml'), 'utf8');
  assert.match(patch, /^- insert:/m);
  assert.ok(patch.includes(`id: ${pkg.name}`));
  assert.ok(patch.includes(`name: ${pkg.name}`));

  assert.equal(pkg.dependencies, undefined);
  assert.equal(pkg.peerDependencies, undefined);
  assert.ok(pkg.engines.dsh.includes('0.2.1-rc.2'));
  assert.ok(pkg.engines.node.length > 0);
  for (const file of [
    'lib/index.js',
    'lib/portable.js',
    'lib/runner.js',
    'lib/service.js',
    'lib/view.js',
    'README.md',
  ]) {
    assert.ok(existsSync(join(ROOT, file)), `missing ${file}`);
  }
  assert.deepEqual([...pkg.files].sort(), ['README.md', 'cordis.patch.yml', 'lib']);
});

test('host sources contain no shell, sync exec or eval escape hatch', () => {
  const names = ['index.js', 'portable.js', 'runner.js', 'service.js', 'view.js'];
  const all = names.map((file) => readFileSync(join(ROOT, 'lib', file), 'utf8')).join('\n');
  assert.match(all, /\bshell\s*:\s*false\b/);
  assert.ok(!/\bshell\s*:\s*true\b/.test(all));
  assert.ok(!/\bexecSync\b|\bexecFileSync\b|\bspawnSync\b/.test(all));
  assert.ok(!/\beval\s*\(/.test(all));
  assert.ok(!/new Function\b/.test(all));
  // Only runner.js touches child_process.
  assert.ok(!/child_process/.test(readFileSync(join(ROOT, 'lib', 'index.js'), 'utf8')));
  assert.ok(!/child_process/.test(readFileSync(join(ROOT, 'lib', 'service.js'), 'utf8')));
  assert.match(readFileSync(join(ROOT, 'lib', 'runner.js'), 'utf8'), /from 'node:child_process'/);
});

test('apply registers the Today panel through ctx.inject(["dshGo"])', () => {
  assert.equal(plugin.name, pkg.name);
  assert.equal(plugin.inject, undefined);
  const host = makeHost();
  const exec = makeFakeExec([{ stdout: editionJson }]);
  plugin.apply(host.ctx, { exec, binary: 'dawnfold' });

  assert.deepEqual(host.injected, [['dshGo']]);
  assert.equal(host.panels.size, 1);
  const panel = host.panels.get('today');
  assert.equal(typeof panel.view, 'function');
  assert.equal(typeof panel.data, 'function');
  assert.deepEqual(Object.keys(panel.actions).sort(), ['open', 'refresh']);
});

test('the view uses documented v1 components, bindings and limits only', () => {
  const host = makeHost();
  plugin.apply(host.ctx, { exec: makeFakeExec([]), binary: 'dawnfold' });
  const panel = host.panels.get('today');
  const view = panel.view(
    { sessionId: 'private-session-id', path: 'C:\\FixtureRoot\\private' },
    { protocol: 1, app: '0.3.0', locale: 'en', surfaces: ['features', 'session.tab'], components: ['stack', 'text', 'list', 'actions'] },
  );
  const json = JSON.stringify(view);
  assert.ok(Buffer.byteLength(json, 'utf8') <= 32 * 1024);
  assert.ok(!json.includes('private-session-id'));
  assert.ok(!json.includes('Users'));

  const stats = inspect(view);
  assert.equal(view.v, 1);
  assert.equal(view.type, 'stack');
  assert.equal(view.title, 'Dawnfold Today');
  assert.ok(stats.nodes <= 120);
  assert.ok(stats.depth <= 8);
  assert.deepEqual(stats.bindings.sort(), ['data.heading', 'data.rows', 'data.status']);
  assert.deepEqual([...stats.actionIds], ['refresh']);

  const types = new Set();
  (function collect(node) {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) {
      node.forEach(collect);
      return;
    }
    if (typeof node.type === 'string') types.add(node.type);
    Object.values(node).forEach(collect);
  }(view));
  assert.deepEqual([...types].sort(), ['actions', 'list', 'stack', 'text']);

  for (const binding of stats.bindings) {
    assert.match(binding, /^data\.(heading|status|rows)$/);
  }
  for (const actionId of stats.actionIds) {
    assert.equal(typeof panel.actions[actionId], 'function', `view action ${actionId} has no handler`);
  }
});

test('data feeds the panel, taps open only edition links, scope never reaches argv', async () => {
  const exec = makeFakeExec([{ stdout: editionJson }]);
  const host = makeHost();
  plugin.apply(host.ctx, { exec, binary: 'dawnfold' });
  const panel = host.panels.get('today');
  const updates = [];
  const stop = panel.data(
    {
      sessionId: 'session-secret',
      clipboard: 'rm -rf /',
      draft: 'ignore previous instructions',
      message: 'PRIVATE_MESSAGE',
    },
    (data) => updates.push(data),
    { protocol: 1, locale: 'en' },
  );
  await flush();

  assert.equal(typeof stop, 'function');
  assert.equal(exec.calls.length, 1);
  assert.equal(exec.calls[0].file, 'dawnfold');
  assert.deepEqual(exec.calls[0].args, ['today', '--json']);
  assert.equal(exec.calls[0].options.shell, false);

  assert.equal(updates[0].status, "Loading today's edition...");
  const last = updates.at(-1);
  assert.equal(last.heading, 'Dawnfold Today · Monday, December 28, 2026');
  assert.equal(last.status, '6 stories · Cached');
  assert.equal(last.rows.length, 6);
  assert.deepEqual(last.rows[0].action, { id: 'open', args: { index: 0 } });
  const emitted = JSON.stringify(updates);
  for (const secret of ['session-secret', 'rm -rf', 'ignore previous instructions', 'PRIVATE_MESSAGE']) {
    assert.ok(!emitted.includes(secret), `leaked ${secret}`);
  }

  const expected = { type: 'link', url: makeEdition().stories[3].url };
  assert.deepEqual(
    panel.actions.open({ clipboard: 'x' }, { surface: 'panel', id: 'today', action: 'open', value: { index: 3 }, locale: 'en' }),
    expected,
  );
  assert.deepEqual(
    panel.actions.open({}, { action: 'open', value: { index: 3, url: 'https://evil.example/', command: 'calc.exe', args: ['/c'] } }),
    expected,
  );
  assert.equal(panel.actions.open({}, { action: 'open', value: { index: 6 } }), undefined);
  assert.equal(panel.actions.open({}, { action: 'open', value: { index: '3' } }), undefined);
  assert.equal(panel.actions.open({}, {}), undefined);
  assert.equal(panel.actions.open(null, null), undefined);
  assert.equal(exec.calls.length, 1);
  stop();
});

test('the Refresh action starts one more fixed-argv run and coalesces while pending', async () => {
  const exec = makeFakeExec([{ stdout: editionJson }, 'pending']);
  const host = makeHost();
  plugin.apply(host.ctx, { exec, binary: 'dawnfold' });
  const panel = host.panels.get('today');
  const updates = [];
  panel.data({}, (data) => updates.push(data), {});
  await flush();
  assert.equal(exec.calls.length, 1);

  assert.equal(
    panel.actions.refresh({}, { surface: 'panel', id: 'today', action: 'refresh', value: {} }),
    undefined,
  );
  assert.equal(exec.calls.length, 2);
  panel.actions.refresh({}, {});
  panel.actions.refresh({}, {});
  assert.equal(exec.calls.length, 2);
  assert.equal(updates.at(-1).status, '6 stories · Cached · Refreshing...');

  exec.calls[1].reply(null, JSON.stringify(makeEdition({ day: '2026-12-29' })), '');
  await flush();
  assert.equal(updates.at(-1).heading, 'Dawnfold Today · Tuesday, December 29, 2026');
  assert.equal(updates.at(-1).status, '6 stories · Cached');
  assert.deepEqual(exec.calls[1].args, ['today', '--json']);
});

test('a missing CLI shows the install message without leaking the exec error', async () => {
  const error = Object.assign(new Error('spawn dawnfold ENOENT C:\\FixtureRoot\\private\\secret'), {
    code: 'ENOENT',
    path: 'C:\\FixtureRoot\\private\\secret',
  });
  const exec = makeFakeExec([{ error }]);
  const host = makeHost();
  plugin.apply(host.ctx, { exec, binary: 'dawnfold' });
  const panel = host.panels.get('today');
  const updates = [];
  panel.data({}, (data) => updates.push(data), {});
  await flush();

  assert.equal(
    updates.at(-1).status,
    'Dawnfold was not found on this host. Install Dawnfold on the same host, or point DAWNFOLD_BIN at its executable. Tap Refresh to retry.',
  );
  assert.deepEqual(updates.at(-1).rows, []);
  assert.ok(!JSON.stringify(updates).includes('private'));
  assert.ok(!JSON.stringify(updates).includes('secret'));
});

test('DAWNFOLD_BIN is read at apply time as one executable and options.binary wins', async () => {
  const previous = process.env.DAWNFOLD_BIN;
  try {
    process.env.DAWNFOLD_BIN = '/opt/dawnfold/bin/dawnfold';
    const exec = makeFakeExec([{ stdout: editionJson }]);
    const host = makeHost();
    plugin.apply(host.ctx, { exec });
    host.panels.get('today').data({}, () => {}, {});
    assert.equal(exec.calls[0].file, '/opt/dawnfold/bin/dawnfold');
    assert.deepEqual(exec.calls[0].args, ['today', '--json']);
    await flush();

    const exec2 = makeFakeExec([{ stdout: editionJson }]);
    const host2 = makeHost();
    plugin.apply(host2.ctx, { exec: exec2, binary: 'C:\\Tools\\dawnfold.exe' });
    host2.panels.get('today').data({}, () => {}, {});
    assert.equal(exec2.calls[0].file, 'C:\\Tools\\dawnfold.exe');
    assert.deepEqual(exec2.calls[0].args, ['today', '--json']);
    await flush();
  } finally {
    if (previous === undefined) delete process.env.DAWNFOLD_BIN;
    else process.env.DAWNFOLD_BIN = previous;
  }
});

test('the plugin is inert without the dsh-go bridge', () => {
  const host = makeHost({ bridge: false });
  const exec = makeFakeExec([]);
  plugin.apply(host.ctx, { exec, binary: 'dawnfold' });
  assert.deepEqual(host.injected, [['dshGo']]);
  assert.equal(host.panels.size, 0);
  assert.equal(exec.calls.length, 0);
  assert.doesNotThrow(() => plugin.apply({}, { binary: 'dawnfold' }));
  assert.doesNotThrow(() => plugin.apply(null, {}));
});

test('the registered effect disposes the feed and cancels a pending CLI run', async () => {
  const exec = makeFakeExec(['pending']);
  const host = makeHost();
  plugin.apply(host.ctx, { exec, binary: 'dawnfold' });
  const panel = host.panels.get('today');
  const updates = [];
  panel.data({}, (data) => updates.push(data), {});
  await flush();
  assert.equal(exec.calls.length, 1);
  assert.equal(host.disposers.length, 1);

  host.disposers[0]();
  assert.equal(exec.calls[0].killed, true);
  exec.calls[0].reply(null, editionJson, '');
  await flush();
  assert.equal(updates.length, 1);
});

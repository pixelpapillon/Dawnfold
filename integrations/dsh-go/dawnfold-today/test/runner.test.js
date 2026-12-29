import test from 'node:test';
import assert from 'node:assert/strict';

import {
  COMMAND_TIMEOUT_MS,
  DEFAULT_BINARY,
  EXEC_OPTIONS,
  FIXED_ARGS,
  MAX_STDOUT_BYTES,
  createRunner,
  resolveBinary,
  toEditionError,
} from '../lib/runner.js';
import { EditionError, MAX_EDITION_BYTES } from '../lib/portable.js';
import { makeEdition } from './fixtures/edition.js';
import { makeFakeExec } from './fixtures/fake-exec.js';

const editionJson = JSON.stringify(makeEdition());

function flush() {
  return new Promise((resolve) => setImmediate(resolve));
}

test('the runner always calls execFile with one fixed argv and no shell', async () => {
  const exec = makeFakeExec([editionJson]);
  const runner = createRunner({ exec });

  const parsed = await runner.run();

  assert.equal(parsed.schema, 1);
  assert.equal(parsed.day, '2026-12-28');
  assert.equal(parsed.stories.length, 6);
  assert.equal(exec.calls.length, 1);
  const call = exec.calls[0];
  assert.equal(call.file, 'dawnfold');
  assert.equal(call.file, DEFAULT_BINARY);
  assert.deepEqual(call.args, ['today', '--json']);
  assert.deepEqual(call.options, {
    shell: false,
    windowsHide: true,
    encoding: 'utf8',
    timeout: COMMAND_TIMEOUT_MS,
    maxBuffer: MAX_STDOUT_BYTES,
  });
  assert.ok(Object.isFrozen(FIXED_ARGS));
  assert.ok(Object.isFrozen(EXEC_OPTIONS));
  assert.deepEqual(runner.args, ['today', '--json']);
});

test('a configured binary is one path, never a split command line', async () => {
  const exec = makeFakeExec([editionJson]);
  const runner = createRunner({ binary: 'dawnfold today --json', exec });

  await runner.run();

  assert.equal(exec.calls[0].file, 'dawnfold today --json');
  assert.deepEqual(exec.calls[0].args, ['today', '--json']);

  assert.equal(resolveBinary(undefined), 'dawnfold');
  assert.equal(resolveBinary(''), 'dawnfold');
  assert.equal(resolveBinary('  /opt/dawnfold/bin/dawnfold  '), '/opt/dawnfold/bin/dawnfold');
  assert.throws(() => resolveBinary('   '), TypeError);
  assert.throws(() => resolveBinary('dawnfold\u0000--json'), TypeError);
  assert.throws(() => resolveBinary(42), TypeError);
});

test('runner timeout and buffer settings can be injected for tests', async () => {
  const exec = makeFakeExec([editionJson]);
  const runner = createRunner({ exec, timeoutMs: 1234, maxBuffer: 2048 });

  await runner.run();

  assert.equal(exec.calls[0].options.timeout, 1234);
  assert.equal(exec.calls[0].options.maxBuffer, 2048);
  assert.equal(exec.calls[0].options.shell, false);
});

test('child_process failures map to safe messages without private paths', async () => {
  const cases = [
    [{ code: 'ENOENT', message: 'spawn dawnfold ENOENT C:\\FixtureRoot\\private\\secret', path: 'C:\\FixtureRoot\\private\\secret' }, 'not-installed', 'DAWNFOLD_BIN'],
    [{ code: 'EACCES', message: 'spawn /fixture/private/dawnfold EACCES' }, 'permission-denied', 'not executable'],
    [{ code: 'ERR_CHILD_PROCESS_STDIO_MAXBUFFER', killed: true }, 'too-large', 'larger'],
    [{ killed: true, signal: 'SIGTERM', code: null }, 'timeout', 'did not answer in time'],
    [{ code: 3, message: 'Command failed: dawnfold today --json C:\\FixtureRoot\\private\\secret' }, 'exit', 'code 3'],
    [{ message: 'spawn /fixture/private/dawnfold failed' }, 'failed', "could not prepare today's edition"],
  ];
  for (const [error, code, fragment] of cases) {
    const exec = makeFakeExec([{ error }]);
    const runner = createRunner({ exec });
    await assert.rejects(runner.run(), (thrown) => {
      assert.ok(thrown instanceof EditionError);
      assert.equal(thrown.code, code);
      assert.ok(thrown.message.includes(fragment), thrown.message);
      assert.ok(!thrown.message.includes('private'));
      assert.ok(!thrown.message.includes('secret'));
      assert.ok(!thrown.message.includes('dawnfold today --json'));
      return true;
    });
  }
});

test('a synchronous execFile throw rejects instead of escaping', async () => {
  const exec = () => {
    throw Object.assign(new Error('boom at C:\\FixtureRoot\\private'), { code: 'EACCES' });
  };
  const runner = createRunner({ exec });
  await assert.rejects(
    runner.run(),
    (thrown) => thrown instanceof EditionError && thrown.code === 'permission-denied' && !thrown.message.includes('private'),
  );
});

test('unreadable stdout maps to parser errors and bytes are accepted', async () => {
  const cases = [
    [{ stdout: '' }, 'empty'],
    [{ stdout: 'not json' }, 'invalid-json'],
    [{ stdout: JSON.stringify(makeEdition({ schema: 2 })) }, 'unsupported-schema'],
    [{ stdout: JSON.stringify({ schema: 1, day: '2026-12-28', stories: 'none' }) }, 'invalid-stories'],
    [{ stdout: 'x'.repeat(MAX_STDOUT_BYTES + 1) }, 'too-large'],
  ];
  for (const [step, code] of cases) {
    const exec = makeFakeExec([step]);
    const runner = createRunner({ exec });
    await assert.rejects(runner.run(), (thrown) => thrown instanceof EditionError && thrown.code === code);
  }

  const exec = makeFakeExec([{ stdout: Buffer.from(editionJson, 'utf8') }]);
  const runner = createRunner({ exec });
  const parsed = await runner.run();
  assert.equal(parsed.stories.length, 6);
  assert.equal(MAX_STDOUT_BYTES, MAX_EDITION_BYTES);
});

test('cancelling rejects once, kills the child and ignores the late callback', async () => {
  const exec = makeFakeExec(['pending']);
  const runner = createRunner({ exec });
  let cancel;
  const pending = runner.run({ registerCancel: (fn) => { cancel = fn; } });

  assert.equal(exec.calls.length, 1);
  assert.equal(typeof cancel, 'function');
  cancel();

  await assert.rejects(pending, (thrown) => thrown instanceof EditionError && thrown.code === 'cancelled');
  assert.equal(exec.calls[0].killed, true);

  // A late callback from the killed child is ignored; the promise stays settled.
  exec.calls[0].reply(null, editionJson, '');
  await flush();
  assert.equal(exec.calls[0].killed, true);
});

test('toEditionError passes existing EditionErrors through unchanged', () => {
  const original = new EditionError('empty', 'Dawnfold returned an empty edition.');
  assert.equal(toEditionError(original), original);
  assert.equal(toEditionError(null).code, 'failed');
});

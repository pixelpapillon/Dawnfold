import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { createPortableFileRunner, resolveEditionFile } from '../lib/local.js';
import { EditionError, MAX_EDITION_BYTES } from '../lib/portable.js';
import { makeEdition } from './fixtures/edition.js';

test('the configured portable file is read without scanning or subprocesses', async () => {
  const calls = [];
  const runner = createPortableFileRunner({
    file: ' /approved/portable/2026-12-27.json ',
    read: async (file, options) => {
      calls.push({ file, options });
      return JSON.stringify(makeEdition({ day: '2026-12-27' }));
    },
  });
  const edition = await runner.run();
  assert.equal(edition.day, '2026-12-27');
  assert.deepEqual(calls, [{
    file: '/approved/portable/2026-12-27.json',
    options: { encoding: 'utf8' },
  }]);
  assert.deepEqual(runner.args, []);
});

test('portable file errors are fixed and never expose the path', async () => {
  const runner = createPortableFileRunner({
    file: '/private/user/history.json',
    read: async () => {
      throw Object.assign(new Error('EACCES /private/user/history.json'), { code: 'EACCES' });
    },
  });
  await assert.rejects(runner.run(), (error) => (
    error instanceof EditionError
      && error.code === 'edition-permission'
      && !error.message.includes('private')
  ));
});

test('edition file configuration rejects command-like and empty values', () => {
  assert.equal(resolveEditionFile(undefined), '');
  assert.equal(resolveEditionFile('  /tmp/edition.json  '), '/tmp/edition.json');
  assert.equal(resolveEditionFile(''), '');
  assert.equal(resolveEditionFile('python -m patchcue today --json'), 'python -m patchcue today --json');
  assert.throws(() => resolveEditionFile('/tmp/a\0b'), TypeError);
});

test('the real file reader accepts valid UTF-8 and rejects directories and oversized files', async (t) => {
  const directory = await mkdtemp(join(tmpdir(), 'dawnfold-portable-'));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const file = join(directory, 'edition.json');
  const runner = createPortableFileRunner({ file });
  await writeFile(file, JSON.stringify(makeEdition({ day: '2026-12-27' })));
  assert.equal((await runner.run()).day, '2026-12-27');
  await assert.rejects(createPortableFileRunner({ file: directory }).run(), { code: 'edition-file-type' });
  await writeFile(file, Buffer.alloc(MAX_EDITION_BYTES + 1));
  await assert.rejects(runner.run(), { code: 'too-large' });
  await writeFile(file, Buffer.from([0xf0, 0x80]));
  await assert.rejects(runner.run(), { code: 'invalid-encoding' });
});

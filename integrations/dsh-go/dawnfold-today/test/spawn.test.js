import test from 'node:test';
import assert from 'node:assert/strict';
import { chmodSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { createRunner } from '../lib/runner.js';
import { makeEdition } from './fixtures/edition.js';

// On Windows a shebang script is not executable through execFile without a
// shell, and this plugin deliberately never uses one. The offline tests cover
// the runner contract everywhere; this one adds a real child process on POSIX.
test(
  'real execFile runs a dawnfold-named executable with the fixed argv and no shell',
  {
    skip: process.platform === 'win32'
      ? 'POSIX shebang fixture; Windows cannot execute a script through execFile without a shell'
      : false,
  },
  async (t) => {
    const dir = mkdtempSync(join(tmpdir(), 'dawnfold-today-'));
    t.after(() => rmSync(dir, { recursive: true, force: true }));
    const script = join(dir, 'dawnfold');
    const payload = JSON.stringify(makeEdition());
    const source = [
      '#!/usr/bin/env node',
      'const args = process.argv.slice(2);',
      'if (args.length !== 2 || args[0] !== "today" || args[1] !== "--json") {',
      '  process.stderr.write("unexpected argv: " + JSON.stringify(args));',
      '  process.exit(2);',
      '}',
      `process.stdout.write(${JSON.stringify(payload)});`,
      '',
    ].join('\n');
    writeFileSync(script, source, 'utf8');
    chmodSync(script, 0o755);

    const runner = createRunner({ binary: script });
    const parsed = await runner.run();

    assert.equal(parsed.schema, 1);
    assert.equal(parsed.day, '2026-12-28');
    assert.equal(parsed.stories.length, 6);
    assert.equal(parsed.skipped, 0);
  },
);

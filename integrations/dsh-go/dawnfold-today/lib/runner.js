// Runs the same-host Dawnfold CLI with one fixed argv and no shell. Nothing from
// chat text, clipboard, scope, events or capabilities can reach this call.

import { execFile } from 'node:child_process';
import { EditionError, MAX_EDITION_BYTES, parseEditionText } from './portable.js';

export const DEFAULT_BINARY = 'dawnfold';
export const FIXED_ARGS = Object.freeze(['today', '--json']);
export const COMMAND_TIMEOUT_MS = 10_000;
export const MAX_STDOUT_BYTES = MAX_EDITION_BYTES;

export const EXEC_OPTIONS = Object.freeze({
  shell: false,
  windowsHide: true,
  encoding: 'utf8',
  timeout: COMMAND_TIMEOUT_MS,
  maxBuffer: MAX_STDOUT_BYTES,
});

/**
 * The configured value is one executable name or path, never a command line.
 * It is passed to execFile as argv[0] with shell disabled.
 */
export function resolveBinary(value) {
  if (value === undefined || value === null || value === '') return DEFAULT_BINARY;
  if (typeof value !== 'string') {
    throw new TypeError('Dawnfold binary must be one executable name or absolute path.');
  }
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > 1024 || /[\u0000-\u001f\u007f]/.test(trimmed)) {
    throw new TypeError('Dawnfold binary must be one executable name or absolute path.');
  }
  return trimmed;
}

/** Map a child_process or parser failure to a fixed message with no private text. */
export function toEditionError(error) {
  if (error instanceof EditionError) return error;
  const code = error && error.code;
  if (code === 'ENOENT' || code === 'ENOTDIR') {
    return new EditionError(
      'not-installed',
      'Dawnfold was not found on this host. Install Dawnfold on the same host, or point DAWNFOLD_BIN at its executable.',
    );
  }
  if (code === 'EACCES' || code === 'EPERM') {
    return new EditionError('permission-denied', 'Dawnfold is not executable on this host.');
  }
  if (code === 'ERR_CHILD_PROCESS_STDIO_MAXBUFFER') {
    return new EditionError('too-large', "Dawnfold's answer was larger than this panel accepts.");
  }
  if (code === 'ETIMEDOUT' || (error && error.killed === true)) {
    return new EditionError('timeout', 'Dawnfold did not answer in time.');
  }
  if (typeof code === 'number') {
    return new EditionError('exit', `Dawnfold exited with code ${code}.`);
  }
  return new EditionError('failed', "Dawnfold could not prepare today's edition.");
}

/**
 * @param {object} [config]
 * @param {string} [config.binary] executable name or path; default "dawnfold"
 * @param {Function} [config.exec] execFile-compatible function (tests)
 */
export function createRunner({
  binary,
  exec = execFile,
  timeoutMs = COMMAND_TIMEOUT_MS,
  maxBuffer = MAX_STDOUT_BYTES,
} = {}) {
  const file = resolveBinary(binary);
  const args = Object.freeze([...FIXED_ARGS]);

  async function run({ registerCancel } = {}) {
    return await new Promise((resolve, reject) => {
      let settled = false;
      let child = null;

      const cancel = () => {
        if (settled) return;
        settled = true;
        try {
          if (child && typeof child.kill === 'function') child.kill();
        } catch {
          // The child is already gone; the rejection below is what matters.
        }
        reject(new EditionError('cancelled', 'Cancelled.'));
      };

      if (typeof registerCancel === 'function') registerCancel(cancel);

      const options = { ...EXEC_OPTIONS, timeout: timeoutMs, maxBuffer };
      try {
        child = exec(file, [...args], options, (error, stdout) => {
          if (settled) return;
          settled = true;
          if (error) {
            reject(toEditionError(error));
            return;
          }
          try {
            resolve(parseEditionText(stdout));
          } catch (parseError) {
            reject(toEditionError(parseError));
          }
        });
      } catch (error) {
        if (!settled) {
          settled = true;
          reject(toEditionError(error));
        }
      }
    });
  }

  return Object.freeze({ file, args, run });
}

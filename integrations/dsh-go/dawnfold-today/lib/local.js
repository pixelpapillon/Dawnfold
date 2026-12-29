// Read one explicitly configured portable edition file. The plugin never scans
// directories or guesses a history location: a path is opt-in and is read as
// plain JSON only.

import { constants } from 'node:fs';
import { open } from 'node:fs/promises';
import { EditionError, MAX_EDITION_BYTES, parseEditionText } from './portable.js';

export const DEFAULT_EDITION_FILE_ENV = 'DAWNFOLD_EDITION_FILE';

export function resolveEditionFile(value) {
  if (value === undefined || value === null || value === '') return '';
  if (typeof value !== 'string') {
    throw new TypeError('Dawnfold edition file must be one file path.');
  }
  const path = value.trim();
  if (!path || path.length > 4096 || /[\u0000-\u001f\u007f]/.test(path)) {
    throw new TypeError('Dawnfold edition file must be one file path.');
  }
  return path;
}

function safeFileError(error) {
  if (error && (error.code === 'ENOENT' || error.code === 'ENOTDIR')) {
    return new EditionError(
      'edition-not-found',
      'The configured portable edition file was not found. Check DAWNFOLD_EDITION_FILE.',
    );
  }
  if (error && (error.code === 'EACCES' || error.code === 'EPERM')) {
    return new EditionError('edition-permission', 'The configured portable edition file is not readable.');
  }
  return new EditionError('edition-read-failed', 'The configured portable edition file could not be read.');
}

async function readPortableFile(path) {
  const handle = await open(path, constants.O_RDONLY | (constants.O_NONBLOCK ?? 0));
  try {
    const stat = await handle.stat();
    if (!stat.isFile()) {
      throw new EditionError('edition-file-type', 'Choose a regular portable edition JSON file.');
    }
    const tooLarge = () => new EditionError('too-large', 'The portable edition exceeds 256 KB.');
    if (stat.size > MAX_EDITION_BYTES) throw tooLarge();
    const buffer = Buffer.alloc(MAX_EDITION_BYTES + 1);
    let size = 0;
    while (size < buffer.length) {
      const { bytesRead } = await handle.read(buffer, size, buffer.length - size, size);
      if (!bytesRead) break;
      size += bytesRead;
    }
    if (size > MAX_EDITION_BYTES) throw tooLarge();
    try {
      return new TextDecoder('utf-8', { fatal: true }).decode(buffer.subarray(0, size));
    } catch {
      throw new EditionError('invalid-encoding', 'The portable edition is not UTF-8 text.');
    }
  } finally {
    await handle.close();
  }
}

export function createPortableFileRunner({ file, read = readPortableFile } = {}) {
  const path = resolveEditionFile(file);
  if (!path) throw new TypeError('Dawnfold edition file must be one file path.');

  async function run({ registerCancel } = {}) {
    let cancelled = false;
    const cancel = () => {
      cancelled = true;
    };
    if (typeof registerCancel === 'function') registerCancel(cancel);
    try {
      const text = await read(path, { encoding: 'utf8' });
      if (cancelled) throw new EditionError('cancelled', 'Cancelled.');
      return parseEditionText(text);
    } catch (error) {
      if (error instanceof EditionError) throw error;
      throw safeFileError(error);
    }
  }

  return Object.freeze({ file: path, args: Object.freeze([]), run });
}

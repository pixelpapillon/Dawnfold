// One shared Today feed for every open panel. Each subscription receives the
// complete data model; refresh is single-flight and keeps the last good edition
// when the CLI cannot answer, so the panel still works offline on cache.

import { EditionError, buildRows, formatDay, safeUrl } from './portable.js';

export const FRESH_MS = 30_000;

const LOADING = "Loading today's edition...";
const NO_STORIES = "No stories in today's edition. Refresh to retry.";
const FALLBACK_MESSAGE = "Dawnfold could not prepare today's edition.";

function countLine(edition, rows, dropped) {
  const skipped = (edition.skipped || 0) + dropped;
  if (rows.length === 0) {
    if (skipped > 0) return `No readable stories in today's edition (${skipped} skipped). Refresh to retry.`;
    return NO_STORIES;
  }
  const base = `${rows.length} ${rows.length === 1 ? 'story' : 'stories'}`;
  return skipped > 0 ? `${base} · ${skipped} skipped · Cached` : `${base} · Cached`;
}

function safeMessage(error) {
  if (error instanceof EditionError) {
    const message = typeof error.message === 'string' ? error.message : '';
    if (message && message.length <= 300) return message;
  }
  return FALLBACK_MESSAGE;
}

export function createTodayService({ runner, now = Date.now, freshMs = FRESH_MS } = {}) {
  let snapshot = {
    edition: null,
    rows: [],
    links: [],
    dropped: 0,
    notice: '',
    loading: false,
  };
  let inflight = null;
  let cancelRun = null;
  let disposed = false;
  let lastAttemptAt = -Infinity;
  const listeners = new Set();

  function dataOf() {
    const heading = snapshot.edition
      ? `Dawnfold Today · ${formatDay(snapshot.edition.day)}`
      : 'Dawnfold Today';
    let status;
    if (snapshot.loading) {
      status = snapshot.edition
        ? `${countLine(snapshot.edition, snapshot.rows, snapshot.dropped)} · Refreshing...`
        : LOADING;
    } else if (snapshot.edition) {
      const base = countLine(snapshot.edition, snapshot.rows, snapshot.dropped);
      status = snapshot.notice
        ? `${base} · Stale · ${snapshot.notice} Tap Refresh to retry.`
        : base;
    } else {
      status = snapshot.notice
        ? `${snapshot.notice} Tap Refresh to retry.`
        : LOADING;
    }
    return { heading, status, rows: snapshot.rows };
  }

  function emitAll() {
    if (disposed) return;
    const data = dataOf();
    for (const emit of [...listeners]) {
      try {
        emit(data);
      } catch {
        // A failing feed must not starve the other subscribers.
      }
    }
  }

  function start() {
    if (disposed) return Promise.resolve();
    if (inflight) return inflight;

    lastAttemptAt = now();
    snapshot = { ...snapshot, loading: true };
    emitAll();

    let pending;
    try {
      pending = Promise.resolve(runner.run({
        registerCancel: (fn) => {
          cancelRun = fn;
          if (disposed && typeof fn === 'function') fn();
        },
      }));
    } catch (error) {
      pending = Promise.reject(error);
    }

    const promise = (async () => {
      try {
        const edition = await pending;
        if (disposed || inflight !== promise) return;
        const built = buildRows(edition.stories);
        snapshot = {
          edition,
          rows: built.rows,
          links: built.links,
          dropped: built.dropped,
          notice: '',
          loading: false,
        };
      } catch (error) {
        if (disposed || inflight !== promise) return;
        snapshot = {
          ...snapshot,
          loading: false,
          notice: safeMessage(error),
        };
      } finally {
        if (inflight === promise) {
          inflight = null;
          cancelRun = null;
          emitAll();
        }
      }
    })();

    inflight = promise;
    return promise;
  }

  function subscribe(emit) {
    if (disposed || typeof emit !== 'function') return () => {};
    listeners.add(emit);
    if (!inflight && now() - lastAttemptAt >= freshMs) {
      start();
    } else {
      emit(dataOf());
    }
    return () => {
      listeners.delete(emit);
    };
  }

  function refresh() {
    if (disposed) return Promise.resolve();
    if (inflight) return inflight;
    lastAttemptAt = -Infinity;
    return start();
  }

  function linkFor(value) {
    if (disposed) return undefined;
    if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
    const index = value.index;
    if (!Number.isInteger(index) || index < 0 || index >= snapshot.links.length) return undefined;
    const url = safeUrl(snapshot.links[index]);
    return url ? { type: 'link', url } : undefined;
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    listeners.clear();
    const cancel = cancelRun;
    cancelRun = null;
    inflight = null;
    if (typeof cancel === 'function') {
      try {
        cancel();
      } catch {
        // Cancellation is best effort; the run is already detached.
      }
    }
  }

  return { subscribe, refresh, linkFor, dispose };
}

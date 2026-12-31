"""In-memory ownership for editor model runs.

A Newsroom owns one ``Registry`` and calls these methods while holding its room
lock.  A prepared request is reserved with a single-use, expiring token tied to
the caller's context (edition/model generation and public inputs).  Claiming a
token makes exactly one run active; ``accept`` consumes that run exactly once.
Only one claimed run may be active at a time.

Public API:
    registry = Registry(clock=..., ttl=...)
    token = registry.reserve(context, prepared_request, whitelist, preview)
    reservation = registry.claim(token, context)
    accepted = registry.accept(reservation, context)
    registry.cancel(token)
    registry.invalidate()

The module also exposes default-registry wrappers with the same names.
"""

from __future__ import annotations

import copy
import secrets
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

from .core import Invalid

TTL = 120.0


def _copy(value, message):
    try:
        return copy.deepcopy(value)
    except Exception as error:
        raise Invalid(message) from error


def _same(left, right):
    try:
        return bool(left == right)
    except Exception:
        return False


@dataclass(frozen=True)
class Reservation:
    """Opaque claimed run returned by ``claim``; pass it back to ``accept``."""

    token: str
    context: object
    request: object
    whitelist: dict
    preview: list
    expires: float
    _nonce: object = field(default_factory=object, repr=False, compare=False)

    @property
    def prepared_request(self):
        return self.request

    @property
    def prepared(self):
        return self.request

    def __getitem__(self, key):
        if key in {"request", "prepared_request", "prepared"}:
            return self.request
        if key == "whitelist":
            return self.whitelist
        if key == "preview":
            return self.preview
        if key == "context":
            return self.context
        if key == "token":
            return self.token
        raise KeyError(key)

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default


class Registry:
    """Single-flight token and reservation registry for one Newsroom."""

    def __init__(self, *, clock=time.monotonic, ttl=None, token_factory=None):
        self._clock = clock
        self._ttl = ttl
        self._token_factory = token_factory or (lambda: secrets.token_urlsafe(24))
        self._lock = threading.RLock()
        self._pending = None
        self._active = None

    def _ttl_value(self):
        return TTL if self._ttl is None else self._ttl

    def _expire(self, now):
        if self._pending is not None and self._pending["expires"] <= now:
            self._pending = None
        if self._active is not None and self._active.expires <= now:
            self._active = None

    def reserve(self, context, prepared_request, whitelist, preview):
        if prepared_request is None:
            raise Invalid("Prepare the evidence request before starting a run.")
        if not isinstance(whitelist, Mapping) or not whitelist:
            raise Invalid("No source evidence is available for this comparison.")
        safe_whitelist = {}
        for key, value in whitelist.items():
            if not isinstance(key, str) or not isinstance(value, str) or not value.strip():
                raise Invalid("Invalid source evidence for this comparison.")
            safe_whitelist[key] = value
        if not isinstance(preview, (list, tuple)) or not preview:
            raise Invalid("No source preview is available for confirmation.")
        safe_preview = []
        for item in preview:
            if not isinstance(item, Mapping):
                raise Invalid("Invalid source preview for this comparison.")
            ident, title, excerpt = item.get("id"), item.get("title"), item.get("excerpt")
            if not all(isinstance(part, str) for part in (ident, title, excerpt)):
                raise Invalid("Invalid source preview for this comparison.")
            safe_preview.append({"id": ident, "title": title, "excerpt": excerpt})
        copied_context = _copy(context, "Invalid task context.")
        with self._lock:
            now = self._clock()
            self._expire(now)
            if self._active is not None:
                raise Invalid("A model request is already running. Try again when it finishes.")
            # A fresh preview replaces an unclaimed stale token; the old token
            # cannot be claimed afterwards.
            token = self._token_factory()
            if not isinstance(token, str) or not token:
                raise Invalid("Could not prepare a comparison token.")
            self._pending = {
                "token": token,
                "context": copied_context,
                "request": prepared_request,
                "whitelist": safe_whitelist,
                "preview": safe_preview,
                "expires": now + self._ttl_value(),
            }
            return token

    def claim(self, token, context):
        with self._lock:
            now = self._clock()
            self._expire(now)
            pending = self._pending
            if pending is None or not isinstance(token, str) or token != pending["token"]:
                raise Invalid("This comparison has expired. Compare the current stories again.")
            supplied = _copy(context, "Invalid task context.")
            if not _same(pending["context"], supplied):
                raise Invalid("The edition or model changed. Compare the current stories again.")
            if self._active is not None:
                raise Invalid("A model request is already running. Try again when it finishes.")
            self._pending = None
            reservation = Reservation(
                token=pending["token"],
                context=pending["context"],
                request=pending["request"],
                whitelist=copy.deepcopy(pending["whitelist"]),
                preview=copy.deepcopy(pending["preview"]),
                expires=now + self._ttl_value(),
            )
            self._active = reservation
            return reservation

    def accept(self, reservation, context):
        """Consume the active run; return True only for its matching context."""
        with self._lock:
            now = self._clock()
            self._expire(now)
            if reservation is None or self._active is None or reservation is not self._active:
                return False
            stored = self._active
            self._active = None
            supplied = _copy(context, "Invalid task context.")
            return _same(stored.context, supplied)

    def cancel(self, token):
        with self._lock:
            now = self._clock()
            self._expire(now)
            if self._pending is not None and token == self._pending["token"]:
                self._pending = None
                return True
            if self._active is not None and token == self._active.token:
                self._active = None
                return True
            return False

    def invalidate(self):
        with self._lock:
            self._pending = None
            self._active = None

    def clear(self):
        return self.invalidate()


EditorTasks = Registry
TaskRegistry = Registry
EditorTaskRegistry = Registry

_default = Registry()


def reserve(context, prepared_request, whitelist, preview):
    return _default.reserve(context, prepared_request, whitelist, preview)


def claim(token, context):
    return _default.claim(token, context)


def accept(reservation, context):
    return _default.accept(reservation, context)


def cancel(token):
    return _default.cancel(token)


def invalidate():
    return _default.invalidate()


def clear():
    return _default.invalidate()

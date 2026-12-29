"""Retry scheduling helpers (Python standard library only).

Server ``Retry-After`` headers (delta-seconds or an HTTP date, matched
case-insensitively by :class:`patchcue.news.FeedFailure`) can extend but never
shorten the exponential backoff (5 minutes doubling to 6 hours) and are capped
at 24 hours. Invalid, negative, or non-finite values fall back to the backoff.
Only transient failures schedule a retry; hard failures clear the deadline and
wait for the next day's edition or an explicit refresh.
"""
import math
import socket
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException, InvalidURL
from urllib.error import HTTPError, URLError

MIN_DELAY, MAX_DELAY, MAX_RETRY_AFTER = 300, 6 * 3600, 24 * 3600


def _retry_after_seconds(value, now):
    if value is None or isinstance(value, bool):
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        try:
            when = parsedate_to_datetime(str(value).strip())
            if when is None:
                return None
        except (TypeError, ValueError, OverflowError):
            return None
        now = datetime.now(timezone.utc) if now is None else now
        if isinstance(now, (int, float)):
            now = datetime.fromtimestamp(now, timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        seconds = (when - now).total_seconds()
    if not math.isfinite(seconds):
        return None
    return min(MAX_RETRY_AFTER, max(0.0, seconds))


def retry_delay(failures, retry_after=None, now=None):
    """Return seconds until the next attempt (5 min, doubling, max 6 h)."""
    try:
        exponent = min(max(int(failures) - 1, 0), 7)
    except (TypeError, ValueError, OverflowError):
        exponent = 0
    delay = min(MAX_DELAY, MIN_DELAY * 2 ** exponent)
    extra = _retry_after_seconds(retry_after, now)
    return math.ceil(max(delay, extra) if extra is not None else delay)


def is_transient(error):
    """Return True for retryable HTTP, URL, DNS, protocol, and timeout errors."""
    if isinstance(error, (TimeoutError, URLError, socket.gaierror, ConnectionError)) and not isinstance(error, HTTPError):
        return True
    if isinstance(error, HTTPException) and not isinstance(error, InvalidURL):
        return True
    code = error if isinstance(error, int) else getattr(error, "code", None)
    return isinstance(code, int) and (code in (408, 429) or 500 <= code <= 599)

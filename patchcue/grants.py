"""Durable local folder grants kept outside the SQLite database.

The database is copied into backups and can be restored, so folder access is
bound to this separate, owner-only file.  A missing file means no grants; a
present but corrupt or unsafe file fails closed.
"""

import json
import os
import re
import tempfile
from copy import deepcopy
from pathlib import Path

from .core import Invalid

HOSTS = frozenset({"opencode", "codex", "claude"})
MAX_BYTES = 1024 * 1024
MAX_ENTRIES = 64
_CONNECTION_FIELDS = frozenset({"id", "project", "host", "root", "label", "nonce"})
_META_FIELDS = frozenset({
    "paused", "pending", "pendingRestore", "pending_restore", "activated", "activatedAt",
})
_ALLOWED_FLAT = _CONNECTION_FIELDS | _META_FIELDS
_REQUIRED = ("id", "project", "host", "root")
_SAFE_NONCE = re.compile(r"[A-Za-z0-9_.:-]{4,160}")


def _reject_constant(value):
    raise Invalid("The local permission file is unreadable.")


def _validate_connection(value, expected_id=None, allowed=_CONNECTION_FIELDS):
    if not isinstance(value, dict):
        raise Invalid("The local permission file is unreadable.")
    unknown = set(value) - allowed
    if unknown:
        raise Invalid("The local permission file contains unsupported fields.")
    for field in _REQUIRED:
        if field not in value:
            raise Invalid("The local permission file is incomplete.")
    ident = value.get("id")
    if not isinstance(ident, str) or not 0 < len(ident) <= 128 or not ident.isprintable():
        raise Invalid("The local permission file contains an invalid connection.")
    if expected_id is not None and ident != expected_id:
        raise Invalid("The local permission file contains an invalid connection.")
    project = value.get("project")
    if not isinstance(project, str) or not 0 < len(project) <= 128:
        raise Invalid("The local permission file contains an invalid connection.")
    host = value.get("host")
    if not isinstance(host, str) or host not in HOSTS:
        raise Invalid("The local permission file contains an unsupported assistant.")
    root = value.get("root")
    if (not isinstance(root, str) or not 0 < len(root) <= 1000
            or "\x00" in root or not root.strip() or root != root.strip()):
        raise Invalid("The local permission file contains an invalid folder.")
    drive = len(root) >= 3 and root[1] == ":" and root[2] in "\\/"
    if not (Path(root).is_absolute() or drive):
        raise Invalid("The local permission file contains an invalid folder.")
    if "label" in value and (not isinstance(value["label"], str) or len(value["label"]) > 80):
        raise Invalid("The local permission file contains an invalid connection.")
    if "nonce" in value:
        nonce = value["nonce"]
        if not isinstance(nonce, str) or not _SAFE_NONCE.fullmatch(nonce):
            raise Invalid("The local permission file contains an invalid connection.")
    return ident


def _validate_entry(key, entry):
    if not isinstance(key, str) or not 0 < len(key) <= 128 or not key.isprintable():
        raise Invalid("The local permission file contains an invalid connection.")
    if not isinstance(entry, dict):
        raise Invalid("The local permission file is unreadable.")
    if "connection" in entry:
        unknown = set(entry) - {"connection", "paused", "nonce", "pending",
                                "pendingRestore", "pending_restore",
                                "activated", "activatedAt"}
        if unknown:
            raise Invalid("The local permission file contains unsupported fields.")
        _validate_connection(entry["connection"], expected_id=key)
        for field in ("paused", "pending", "pendingRestore", "pending_restore",
                      "activated"):
            if field in entry and type(entry[field]) is not bool:
                raise Invalid("The local permission file contains invalid fields.")
        if "activatedAt" in entry and (
                isinstance(entry["activatedAt"], bool)
                or not isinstance(entry["activatedAt"], (int, float))):
            raise Invalid("The local permission file contains invalid fields.")
        if "nonce" in entry and (
                not isinstance(entry["nonce"], str)
                or not _SAFE_NONCE.fullmatch(entry["nonce"])):
            raise Invalid("The local permission file contains an invalid connection.")
        return
    unknown = set(entry) - _ALLOWED_FLAT
    if unknown:
        raise Invalid("The local permission file contains unsupported fields.")
    _validate_connection(entry, expected_id=key, allowed=_ALLOWED_FLAT)
    for field in ("paused", "pending", "pendingRestore", "pending_restore",
                  "activated"):
        if field in entry and type(entry[field]) is not bool:
            raise Invalid("The local permission file contains invalid fields.")
    if "activatedAt" in entry and (
            isinstance(entry["activatedAt"], bool)
            or not isinstance(entry["activatedAt"], (int, float))):
        raise Invalid("The local permission file contains invalid fields.")


def _validate_entries(entries):
    if not isinstance(entries, dict) or len(entries) > MAX_ENTRIES:
        raise Invalid("The local permission file is unreadable.")
    clean = {}
    for key, entry in entries.items():
        _validate_entry(key, entry)
        clean[key] = deepcopy(entry)
    return clean


def _unwrap(document):
    if not isinstance(document, dict):
        raise Invalid("The local permission file is unreadable.")
    if "connections" in document or "grants" in document:
        allowed = {"version", "connections", "grants"}
        if set(document) - allowed:
            raise Invalid("The local permission file is unreadable.")
        if "version" in document and document["version"] != 1:
            raise Invalid("This local permission file version is not supported.")
        if "connections" in document and isinstance(document["connections"], dict):
            return document["connections"]
        if "grants" in document and isinstance(document["grants"], dict):
            return document["grants"]
        raise Invalid("The local permission file is unreadable.")
    return document


def load(path):
    """Load grants by connection id; absent is empty, corrupt fails closed."""
    path = Path(path)
    if path.is_symlink():
        raise Invalid("The local permission file is not safe.")
    try:
        if not path.exists():
            return {}
    except OSError as exc:
        raise Invalid("Dawnfold couldn't read the local permission file.") from exc
    if not path.is_file():
        raise Invalid("The local permission file is not a regular file.")
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
    except OSError as exc:
        raise Invalid("Dawnfold couldn't read the local permission file.") from exc
    if len(data) > MAX_BYTES or not data.strip():
        raise Invalid("The local permission file is unreadable.")
    try:
        document = json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise Invalid("The local permission file is unreadable.") from exc
    return _validate_entries(_unwrap(document))


def save(path, entries):
    """Atomically replace the owner-only permission file."""
    clean = _validate_entries(entries)
    path = Path(path)
    if path.is_symlink():
        raise Invalid("The local permission file is not safe.")
    parent = path.parent
    try:
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise Invalid("Dawnfold couldn't write the local permission file.") from exc
    try:
        if path.exists() and not path.is_file():
            raise Invalid("The local permission file is not a regular file.")
    except OSError as exc:
        raise Invalid("Dawnfold couldn't write the local permission file.") from exc
    payload = json.dumps(clean, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    fd, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(parent),
    )
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        else:
            os.chmod(temporary, 0o600)
        with os.fdopen(fd, "wb") as stream:
            fd = None
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
        try:
            if hasattr(os, "O_DIRECTORY"):
                dir_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
        except OSError:
            pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass
    return clean


def _entry_connection(entry):
    connection = entry.get("connection")
    return connection if isinstance(connection, dict) else entry


def entry_matches(entry, connection):
    """Return True when a stored grant exactly matches a connection record."""
    if not isinstance(entry, dict) or not isinstance(connection, dict):
        return False
    stored = _entry_connection(entry)
    for field in ("id", "project", "host", "root"):
        if stored.get(field) != connection.get(field):
            return False
    stored_nonce = entry.get("nonce", stored.get("nonce"))
    current_nonce = connection.get("nonce")
    if stored_nonce is not None or current_nonce is not None:
        if not isinstance(stored_nonce, str) or stored_nonce != current_nonce:
            return False
    stored_root = stored.get("root")
    current_root = connection.get("root")
    if not isinstance(stored_root, str) or not isinstance(current_root, str):
        return False
    return os.path.normcase(stored_root) == os.path.normcase(current_root)


def authorized(entries, connection, *, paused=False):
    """Check existence, exact connection identity, nonce, pause and pending flags."""
    if not isinstance(entries, dict) or not isinstance(connection, dict):
        return False
    ident = connection.get("id")
    entry = entries.get(ident)
    if not isinstance(entry, dict) or not entry_matches(entry, connection):
        return False
    if bool(entry.get("paused", False)) != bool(paused):
        return False
    if entry.get("pending") or entry.get("pendingRestore") or entry.get("pending_restore"):
        return False
    return True

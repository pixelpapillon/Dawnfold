"""Read recent human turns from approved local assistant project folders."""

import json
import os
import platform
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from urllib.parse import quote, urlencode

from . import __version__
from .activity import KEEP_DAYS, same_folder
from .core import DAY, Invalid, timestamp


SESSION_LIMIT = 12
TURN_LIMIT = 60
TIMEOUT = 7
OPENCODE_SYNC_BUDGET = 47  # Per-sync wall-clock cap, including timeout cleanup.
OPENCODE_CLEANUP = 4  # taskkill timeout (3 s) plus one bounded post-kill wait (1 s).
TASKKILL_TIMEOUT = 3
OPENCODE_MESSAGE_LIMIT = 200
OPENCODE_RESPONSE_LIMIT = 8 * 1024 * 1024  # In-memory bytes read per CLI response.
CODEX_DEADLINE = 21
CODEX_CLIENT = {"name": "patchcue", "title": "Dawnfold", "version": __version__}
FILE_TAIL = 2 * 1024 * 1024
CREATE_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CLAUDE_PROJECT_LIMIT, CLAUDE_PREFIX_CANDIDATES, CLAUDE_PREFIX_FILES = 200, 32, SESSION_LIMIT


def _opencode_executable():
    override = os.environ.get("PATCHCUE_OPENCODE")
    if override:
        return override
    roaming = os.environ.get("APPDATA")
    if roaming:
        bundled = Path(roaming) / "rune-opencode.stable" / "cli"
        candidates = list(bundled.glob("*/opencode-cli.exe"))
        if candidates:
            return str(max(candidates, key=lambda path: path.stat().st_mtime))
    return shutil.which("opencode")


def _taskkill(pid):
    if type(pid) is not int or pid <= 0:
        return False
    try:
        completed = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=TASKKILL_TIMEOUT, check=False, creationflags=CREATE_FLAGS)
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0


def _stop_opencode(process):
    if os.name == "nt":
        _taskkill(getattr(process, "pid", None))
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (OSError, AttributeError):
            pass
    try:
        process.kill()
    except (AttributeError, OSError, subprocess.SubprocessError):
        pass
    try:
        process.wait(timeout=1)
    except (OSError, subprocess.SubprocessError):
        pass


def _opencode_drain(stream, sink, overflow):
    size = 0
    with stream:
        try:
            while chunk := stream.read(65536):
                size += len(chunk)
                if size > OPENCODE_RESPONSE_LIMIT:
                    overflow.set()
                    break
                sink.extend(chunk)
        except (OSError, ValueError):
            pass


def _opencode_api(executable, root, route, timeout=None):
    limit = TIMEOUT if timeout is None else timeout
    command = [executable, "api", "GET", route]
    spawn = {"creationflags": CREATE_FLAGS} if os.name == "nt" else {"start_new_session": True}
    process = subprocess.Popen(
        command, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, bufsize=0, **spawn)
    output, errors, overflow = bytearray(), bytearray(), threading.Event()
    readers = [threading.Thread(target=_opencode_drain, args=(stream, sink, overflow), daemon=True)
               for stream, sink in ((process.stdout, output), (process.stderr, errors))]
    for reader in readers:
        reader.start()
    deadline = time.monotonic() + limit
    try:
        while True:
            if overflow.is_set():
                raise Invalid("OpenCode returned an unexpected response.")
            returncode = process.poll()
            if returncode is not None:
                end = min(deadline, time.monotonic() + 0.25)
                for reader in readers:
                    reader.join(max(0.0, end - time.monotonic()))
                if overflow.is_set():
                    raise Invalid("OpenCode returned an unexpected response.")
                if any(reader.is_alive() for reader in readers):
                    raise subprocess.TimeoutExpired(command, limit)
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, limit)
            time.sleep(min(0.01, remaining))
    except BaseException:
        _stop_opencode(process)
        raise
    if returncode:
        raise subprocess.CalledProcessError(
            returncode, command, output=bytes(output), stderr=bytes(errors))
    try:
        document = json.loads(output.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise Invalid("OpenCode returned an unexpected response.") from None
    if not isinstance(document, dict) or not isinstance(document.get("data"), list):
        raise Invalid("OpenCode returned an unexpected response.")
    return document


def _opencode_get(executable, root, route, deadline):
    limit = min(TIMEOUT, deadline - time.monotonic() - OPENCODE_CLEANUP)
    if limit <= 0:
        raise subprocess.TimeoutExpired([executable, "api", "GET", route], TIMEOUT)
    return _opencode_api(executable, root, route, limit)


def opencode_messages(root, now):
    executable = _opencode_executable()
    if executable is None:
        raise Invalid("OpenCode v2 CLI is unavailable on this device.")
    deadline = time.monotonic() + OPENCODE_SYNC_BUDGET
    params = urlencode({"directory": root, "archived": "false", "parentID": "null",
                        "limit": max(1, SESSION_LIMIT), "order": "desc"})
    listing = _opencode_get(executable, root, "/api/session?" + params, deadline)
    message_limit = min(max(1, TURN_LIMIT), OPENCODE_MESSAGE_LIMIT)
    for session in listing["data"]:
        if not isinstance(session, dict):
            continue
        ident, location, times = session.get("id"), session.get("location"), session.get("time")
        if (not isinstance(ident, str) or not ident or not isinstance(location, dict)
                or not isinstance(times, dict) or session.get("parentID")
                or times.get("archived") or not same_folder(location.get("directory"), root)):
            continue
        updated = times.get("updated")
        if type(updated) is not int or updated // 1000 < now - KEEP_DAYS * DAY:
            continue
        try:
            identifier = quote(ident, safe="")
        except UnicodeError:
            continue
        route = f"/api/session/{identifier}/message?type=user&order=desc&limit={message_limit}"
        for message in _opencode_get(executable, root, route, deadline)["data"]:
            if isinstance(message, dict) and message.get("type") == "user":
                times = message.get("time")
                created = times.get("created") if isinstance(times, dict) else None
                text = message.get("text")
                if type(created) is int and isinstance(text, str):
                    yield text, created // 1000


def _npm_native(shim):
    pkg = Path(shim).parent / "node_modules" / "@openai"
    arm = platform.machine().lower() in ("arm64", "aarch64")
    folder, target = ("codex-win32-arm64", "aarch64-pc-windows-msvc") if arm else (
        "codex-win32-x64", "x86_64-pc-windows-msvc")
    for base in (pkg / "codex" / "node_modules" / "@openai" / folder, pkg / folder):
        for tail in (("bin", "codex.exe"), ("codex", "codex.exe"), ("codex.exe",)):
            if (path := base / "vendor" / target / Path(*tail)).is_file():
                return [str(path)]
    return None

def _codex_launch(windows=None):
    override = (os.environ.get("PATCHCUE_CODEX") or "").strip()
    if override:
        suffix = Path(override).suffix.lower()
        if suffix in (".cmd", ".bat") and Path(override).is_file():
            return _npm_native(override) or [override]
        return None if suffix == ".ps1" else [override]
    windows = os.name == "nt" if windows is None else windows
    names = ("codex.exe", "codex.com", "codex.cmd", "codex.bat") if windows else ("codex",)
    for name in names:
        found = shutil.which(name)
        if found and Path(found).suffix.lower() in (".cmd", ".bat"):
            return _npm_native(found) or [found]
        if found and Path(found).suffix.lower() != ".ps1":
            return [found]
    return None

class _CodexRpcError(Invalid):
    def __init__(self, error=None):
        super().__init__("Codex did not return the expected history response.")
        error = error if isinstance(error, dict) else {}
        self.code = error.get("code") if type(error.get("code")) is int else None
        self.detail = error.get("message") if isinstance(error.get("message"), str) else ""

class _CodexClient:
    def __init__(self, process, deadline=None):
        self.process = process
        self.responses = queue.SimpleQueue()
        self.next_id = 0
        self.deadline = time.monotonic() + CODEX_DEADLINE if deadline is None else deadline
        self.reader = threading.Thread(target=self.read, name="codex-activity-reader", daemon=True)
        self.reader.start()
    def read(self):
        try:
            for line in self.process.stdout:
                try:
                    message = json.loads(line)
                except (TypeError, ValueError):
                    continue
                if (isinstance(message, dict) and "id" in message and "method" not in message
                        and ("result" in message or "error" in message)):
                    self.responses.put(message)
        except (OSError, ValueError):
            pass
        finally:
            self.responses.put(None)
    def send(self, message):
        self.process.stdin.write(json.dumps(message, ensure_ascii=True).encode() + b"\n")
        self.process.stdin.flush()
    def call(self, method, params):
        self.next_id += 1
        ident = self.next_id
        self.send({"id": ident, "method": method, "params": params})
        deadline = min(self.deadline, time.monotonic() + TIMEOUT)
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                response = self.responses.get(timeout=remaining)
            except queue.Empty:
                break
            if response is None:
                raise Invalid("Codex did not return the expected history response.")
            if response.get("id") == ident:
                if "error" in response:
                    raise _CodexRpcError(response.get("error"))
                if "result" in response:
                    return response["result"]
                raise Invalid("Codex did not return the expected history response.")
        raise Invalid("Codex history request timed out.")

def _stop_process(process, reader=None, windows=None):
    with suppress(AttributeError, OSError, ValueError):
        process.stdin.close()
    if process.poll() is None:
        with suppress(OSError, subprocess.SubprocessError):
            process.terminate()
        try:
            process.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            with suppress(OSError, subprocess.SubprocessError):
                process.kill()
                process.wait(timeout=1)
    if reader is not None:
        reader.join(timeout=1)
        if reader.is_alive():
            return
    for stream in filter(None, (getattr(process, "stdout", None),
                                getattr(process, "stderr", None))):
        with suppress(AttributeError, OSError, ValueError):
            stream.close()

def _initialize(client):
    try:
        client.call("initialize", {"clientInfo": CODEX_CLIENT.copy(),
                                   "capabilities": {"experimentalApi": True}})
    except _CodexRpcError:
        client.call("initialize", {"clientInfo": CODEX_CLIENT.copy()})
    client.send({"method": "initialized"})

@contextmanager
def codex_client(root, deadline=None):
    command = _codex_launch()
    if not command:
        raise Invalid("The Codex CLI is unavailable on this device.")
    deadline = time.monotonic() + CODEX_DEADLINE if deadline is None else deadline
    try:
        process = subprocess.Popen([*command, "app-server", "--listen", "stdio://"], cwd=root,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, creationflags=CREATE_FLAGS)
    except OSError as exc:
        raise Invalid("The Codex CLI could not be started on this device.") from exc
    client = _CodexClient(process, deadline)
    try:
        _initialize(client)
        yield client
    finally:
        _stop_process(process, client.reader)

def _page_data(result):
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise Invalid("Codex returned an invalid history page.")
    return result["data"]

def _interactive_source(source):
    if isinstance(source, str):
        return source.lower() in ("cli", "vscode")
    return (isinstance(source, dict) and set(source) == {"custom"} and isinstance(source["custom"], str)
            and source["custom"].lower() in ("atlas", "chatgpt"))

def _ignored_thread(thread):
    if not isinstance(thread, dict):
        return True
    if any(thread.get(key) for key in ("archived", "isArchived", "ephemeral", "parentThreadId",
                                       "attachedToThreadId", "agentRole", "agentNickname")):
        return True
    if thread.get("source") is not None and not _interactive_source(thread["source"]):
        return True
    origin = thread.get("threadSource")
    origin = thread.get("thread_source") if origin is None else origin
    return origin is not None and (not isinstance(origin, str) or origin.lower() not in ("", "user"))

def _turn_messages(turn, now):
    if not isinstance(turn, dict):
        return
    at = next((turn[key] for key in ("startedAt", "completedAt")
               if type(turn.get(key)) is int and turn.get(key) > 0), None)
    items = turn.get("items")
    if at is None or not isinstance(items, list) or not now - KEEP_DAYS * DAY <= at <= now + 300:
        return
    for item in items:
        if (not isinstance(item, dict) or item.get("type") != "userMessage"
                or not isinstance(item.get("content"), list)):
            continue
        for block in item["content"]:
            if (isinstance(block, dict) and block.get("type") == "text"
                    and isinstance(block.get("text"), str)):
                yield block["text"], at

def codex_messages(root, now):
    if not isinstance(root, (str, os.PathLike)) or not root:
        raise Invalid("Dawnfold couldn't open that project folder.")
    try:
        root = str(Path(root).resolve())
    except (OSError, RuntimeError) as exc:
        raise Invalid("Dawnfold couldn't open that project folder.") from exc
    with codex_client(root) as client:
        threads = _page_data(client.call("thread/list", {
            "cwd": root, "limit": SESSION_LIMIT, "sortKey": "updated_at", "sortDirection": "desc",
            "currentAccountOnly": True, "archived": False, "modelProviders": [], "sourceKinds": []}))
        selected = []
        for thread in threads:
            if len(selected) >= SESSION_LIMIT:
                break
            if _ignored_thread(thread):
                continue
            ident, updated = thread.get("id"), thread.get("updatedAt")
            if (not isinstance(ident, str) or not ident or any(row["id"] == ident for row in selected)
                    or type(updated) is not int or updated < now - KEEP_DAYS * DAY
                    or not same_folder(thread.get("cwd"), root)):
                continue
            selected.append(thread)
        for thread in selected:
            try:
                turns = _page_data(client.call("thread/turns/list", {
                    "threadId": thread["id"], "limit": TURN_LIMIT,
                    "sortDirection": "desc", "itemsView": "summary"}))
            except _CodexRpcError as error:
                detail = error.detail.lower()
                if error.code not in (-32600, -32601) or not any(phrase in detail for phrase in (
                        "not materialized", "no rollout found", "missing source rollout",
                        "invalid paginated history", "ephemeral threads do not support",
                        "unavailable before first user message", "list_turns is not supported",
                        "failed to resolve rollout path", "thread not loaded", "thread not found",
                        "paginated_threads is not supported")):
                    raise
                continue
            for turn in turns:
                yield from _turn_messages(turn, now)

def _claude_homes():
    if config := os.environ.get("CLAUDE_CONFIG_DIR"):
        yield Path(config).expanduser() / "projects"
    else:
        try:
            yield Path.home() / ".claude" / "projects"
        except RuntimeError:
            pass
    local = os.environ.get("LOCALAPPDATA")
    try:
        yield (Path(local) if local else Path.home() / ".local" / "share") / "PatchCue/claude-deepseek/projects"
    except RuntimeError:
        pass

def _claude_name(root):
    return re.sub(r"[^a-zA-Z0-9-]", lambda char: "--" if ord(char[0]) > 0xFFFF else "-", root)
def _claude_row(row, root):
    if (not isinstance(row, dict) or row.get("type") != "user"
            or any(row.get(key) for key in ("isMeta", "isSidechain", "toolUseResult", "isCompactSummary"))
            or not same_folder(row.get("cwd"), root)):
        return None
    if (row.get("isVisibleInTranscriptOnly") or not isinstance(row.get("message"), dict)
            or (origin := row.get("origin")) is not None and (not isinstance(origin, dict) or origin.get("kind") not in (None, "human"))
            or (source := row.get("promptSource")) is not None and (not isinstance(source, str) or source not in ("typed", "sdk", "suggestion_accepted", "queued"))
            or row.get("turnOrigin") in {"task-notification", "task_notification", "peer", "coordinator"}):
        return None
    message = row.get("message", {})
    if message.get("role") != "user":
        return None
    content = message.get("content")
    if isinstance(content, list):
        if not all(isinstance(block, dict) and block.get("type") == "text"
                   and isinstance(block.get("text"), str) for block in content):
            return None
        content = "\n".join(block.get("text", "") for block in content)
    if isinstance(content, str) and row.get("timestamp"):
        return content, timestamp(row["timestamp"])
    return None

def _claude_directories(home, root, extra=()):
    names = sorted({_claude_name(root), _claude_name(root.lower()), *extra})
    prefixes = {name[:CLAUDE_PROJECT_LIMIT] for name in names if len(name) > CLAUDE_PROJECT_LIMIT}
    try:
        parent = home.resolve()
        entries = sorted(home.iterdir(), key=lambda path: path.name) if prefixes and home.is_dir() else []
    except (OSError, RuntimeError) as exc:
        return [], [], exc, bool(prefixes)
    matches = [path for path in entries if any(path.name.startswith(prefix + "-") for prefix in prefixes)]
    exact, prefixed, seen, error = [], [], set(), None
    for paths, target in (([home / name for name in names], exact), (matches[:CLAUDE_PREFIX_CANDIDATES], prefixed)):
        for path in paths:
            try:
                directory = path.resolve() if path.is_dir() else None
                if not directory or directory.parent != parent:
                    continue
                # Case-insensitive volumes can resolve two spellings to the same directory.
                stat = directory.stat()
                identity = (stat.st_dev, stat.st_ino) if stat.st_ino else directory
                if identity not in seen:
                    seen.add(identity)
                    target.append(directory)
            except (OSError, RuntimeError, ValueError) as exc:
                error = error or exc
    return exact, prefixed, error, len(matches) > CLAUDE_PREFIX_CANDIDATES

def _claude_lines(path):
    with path.open("rb") as stream:
        start = max(0, stream.seek(0, os.SEEK_END) - FILE_TAIL)
        data = (stream.seek(start), stream.read(FILE_TAIL))[1]
        if start > 0 and stream.seek(start - 1) == start - 1 and stream.read(1) != b"\n":
            data = data.partition(b"\n")[2]
    return [line for part in data.split(b"\n") if (line := part.removesuffix(b"\r"))]
def _claude_files(directory, cutoff):
    files = [(modified, path) for path in directory.iterdir()
             if (path.name.endswith(".jsonl") or ".jsonl." in path.name)
             and not path.is_symlink() and path.is_file()
             and (modified := path.stat().st_mtime) >= cutoff]
    return sorted(files, key=lambda item: (item[0], item[1].name, str(item[1])), reverse=True)
def _claude_rows(path, root):
    for line in _claude_lines(path):
        try:
            record = _claude_row(row := json.loads(line), root)
        except (ValueError, TypeError, AttributeError, RecursionError, OverflowError):
            continue
        if record:
            yield row, record

def claude_messages(root, now, stopping=None):
    # Claude stores each directory's JSONL transcripts in a single encoded folder.
    if stopping is not None and stopping.is_set():
        return
    cutoff = now - KEEP_DAYS * DAY
    seen_homes, seen_ids, seen_sessions = set(), set(), set()
    for home in map(Path, _claude_homes()):
        try:
            resolved = home.resolve()
        except (OSError, RuntimeError):
            resolved = home
        if resolved in seen_homes:
            continue
        seen_homes.add(resolved)
        exact, prefixed, error, incomplete = _claude_directories(home, root)
        verified, jobs = False, [(path, False) for directory in exact
                                 for _, path in _claude_files(directory, cutoff)[:SESSION_LIMIT]]
        candidates = []
        for directory in prefixed:
            try:
                candidates.extend(_claude_files(directory, cutoff))
            except OSError as exc:
                error = error or exc
        candidates.sort(key=lambda item: (item[0], item[1].name, str(item[1])), reverse=True)
        jobs += [(path, True) for _, path in candidates[:CLAUDE_PREFIX_FILES]]
        incomplete = incomplete or len(candidates) > CLAUDE_PREFIX_FILES
        for path, tolerant in jobs:
            if stopping is not None and stopping.is_set():
                return
            try:
                rows = list(_claude_rows(path, root)) if tolerant else _claude_rows(path, root)
            except OSError as exc:
                if not tolerant:
                    raise
                error = error or exc
                continue
            file_sessions = set()
            for row, record in rows:
                verified = True
                ident = row.get("uuid")
                if isinstance(ident, str) and ident:
                    if ident not in seen_ids:
                        seen_ids.add(ident)
                        yield record
                    continue
                session = next((row[key] for key in ("sessionId", "session_id")
                                if isinstance(row.get(key), str) and row[key]), None)
                key = (session or path.name.split(".jsonl", 1)[0].split(".orphaned-", 1)[0], record)
                if key not in seen_sessions:
                    file_sessions.add(key)
                    yield record
            seen_sessions.update(file_sessions)
        if not verified and not exact and (error is not None or incomplete):
            raise error if error is not None else Invalid("Claude Code project folder could not be verified.")


ADAPTERS = {"codex": codex_messages, "opencode": opencode_messages, "claude": claude_messages}
UNAVAILABLE = (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError,
               subprocess.SubprocessError, queue.Empty, Invalid)

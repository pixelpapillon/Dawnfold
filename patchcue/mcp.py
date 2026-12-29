"""Minimal newline-delimited stdio MCP server for the cached Dawnfold edition.

The server implements the initialize-based MCP lifecycle (revisions 2024-11-05
through 2025-11-25) with one fixed, argument-free tool. Only the Python standard
library is used. Standard output carries JSON-RPC messages only; the cached
edition reader is imported lazily on the first ``dawnfold_today`` call.
"""

import argparse
import io
import json
import re
import sys
from contextlib import redirect_stdout
from pathlib import Path

from . import __version__

SERVER_NAME = "dawnfold"
SERVER_TITLE = "Dawnfold"
SERVER_VERSION = __version__
INSTRUCTIONS = "A personal newspaper. Call dawnfold_today for today's public edition."
SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
LATEST_VERSION = SUPPORTED_VERSIONS[0]
DATE_SHAPE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
MAX_PROTOCOL_VERSION = 64
MAX_MESSAGE = 1024 * 1024
TOOL_NAME = "dawnfold_today"
STORY_FIELDS = ("id", "title", "summary", "url", "source", "at", "kind")
STRING_FIELDS = ("id", "title", "summary", "url", "source", "kind")
CLIENT_CAPABILITIES = ("roots", "sampling", "elicitation", "experimental", "tasks")

TOOL = {
    "name": TOOL_NAME,
    "title": "Dawnfold Today",
    "description": (
        "Return today's Dawnfold edition as portable edition JSON. "
        "It contains public story fields only and takes no arguments."
    ),
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
}

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
_OVERSIZED = object()


class RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def error_response(ident, code, message, data=None):
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": ident, "error": error}


def tool_error(message):
    return {"content": [{"type": "text", "text": message}], "isError": True}


def _valid_id(value):
    if value is None or isinstance(value, str):
        return True
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _reject_constant(value):
    raise ValueError("Invalid JSON constant: " + value)


def portable_edition(value):
    """Keep only public portable edition v1 fields; raise ValueError otherwise."""
    if not isinstance(value, dict) or type(value.get("schema")) is not int or value["schema"] != 1:
        raise ValueError("Unsupported edition")
    day, stories = value.get("day"), value.get("stories")
    if not isinstance(day, str) or not DATE_SHAPE.fullmatch(day) or not isinstance(stories, list):
        raise ValueError("Invalid edition")
    output = []
    for story in stories:
        if not isinstance(story, dict) or any(field not in story for field in STORY_FIELDS):
            raise ValueError("Invalid story")
        item = {field: story[field] for field in STORY_FIELDS}
        if any(not isinstance(item[field], str) for field in STRING_FIELDS):
            raise ValueError("Invalid story")
        if type(item["at"]) is not int:
            raise ValueError("Invalid story")
        output.append(item)
    return {"schema": 1, "day": day, "stories": output}


class Server:
    def __init__(self, news_db):
        self.news_db = Path(news_db)
        self.initialized = False

    def handle(self, raw):
        """Handle one JSON message (bytes or str). Return a response or None."""
        if isinstance(raw, (bytes, bytearray, memoryview)):
            try:
                text = bytes(raw).decode("utf-8")
            except UnicodeDecodeError:
                return error_response(None, PARSE_ERROR, "Parse error")
        else:
            text = raw
        try:
            message = json.loads(text, parse_constant=_reject_constant)
        except (TypeError, ValueError, RecursionError):
            return error_response(None, PARSE_ERROR, "Parse error")
        return self.dispatch(message)

    def dispatch(self, message):
        if not isinstance(message, dict):
            return error_response(None, INVALID_REQUEST, "Invalid Request")
        has_id = "id" in message
        ident = message.get("id")
        if has_id and not _valid_id(ident):
            return error_response(None, INVALID_REQUEST, "Invalid Request")
        request_id = ident if has_id else None
        method = message.get("method")
        if message.get("jsonrpc") != "2.0" or not isinstance(method, str) or not method:
            return error_response(request_id, INVALID_REQUEST, "Invalid Request")
        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            if not has_id:
                return None
            return error_response(request_id, INVALID_PARAMS, "Invalid params")
        if not has_id:
            return None  # JSON-RPC notifications never receive a response.
        try:
            result = self.request(method, params)
        except RpcError as error:
            return error_response(request_id, error.code, error.message, error.data)
        except Exception:
            return error_response(request_id, INTERNAL_ERROR, "Internal error")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def request(self, method, params):
        if method == "ping":
            return {}
        if method == "initialize":
            if self.initialized:
                raise RpcError(INVALID_REQUEST, "Invalid Request")
            result = self.initialize(params)
            self.initialized = True
            return result
        if not self.initialized:
            raise RpcError(INVALID_REQUEST, "Invalid Request")
        if method == "tools/list":
            return self.list_tools(params)
        if method == "tools/call":
            return self.call_tool(params)
        raise RpcError(METHOD_NOT_FOUND, "Method not found")

    @staticmethod
    def initialize(params):
        version = params.get("protocolVersion")
        capabilities = params.get("capabilities")
        if not isinstance(version, str) or not 0 < len(version) <= MAX_PROTOCOL_VERSION:
            raise RpcError(INVALID_PARAMS, "Invalid params")
        if not isinstance(capabilities, dict):
            raise RpcError(INVALID_PARAMS, "Invalid params")
        for key in CLIENT_CAPABILITIES:
            if key in capabilities and not isinstance(capabilities[key], dict):
                raise RpcError(INVALID_PARAMS, "Invalid params")
        if "clientInfo" in params:
            info = params["clientInfo"]
            if not isinstance(info, dict) or any(
                key in info and not isinstance(info[key], str) for key in ("name", "version")
            ):
                raise RpcError(INVALID_PARAMS, "Invalid params")
        if version in SUPPORTED_VERSIONS:
            negotiated = version
        elif DATE_SHAPE.fullmatch(version):
            negotiated = LATEST_VERSION
        else:
            raise RpcError(
                INVALID_PARAMS,
                "Unsupported protocol version",
                {"supported": list(SUPPORTED_VERSIONS), "requested": version},
            )
        return {
            "protocolVersion": negotiated,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "title": SERVER_TITLE, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }

    @staticmethod
    def list_tools(params):
        if params.get("cursor") is not None:
            raise RpcError(INVALID_PARAMS, "Invalid params")
        return {"tools": [dict(TOOL)]}

    def call_tool(self, params):
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise RpcError(INVALID_PARAMS, "Invalid params")
        if name != TOOL_NAME:
            raise RpcError(INVALID_PARAMS, "Unknown tool.")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise RpcError(INVALID_PARAMS, "Invalid params")
        if arguments:
            raise RpcError(INVALID_PARAMS, "This tool takes no arguments.")
        try:
            cached = self.load_edition()
        except Exception:
            return tool_error("The cached edition is unavailable.")
        if cached is None:
            return tool_error("No cached edition is available yet.")
        try:
            text = json.dumps(
                portable_edition(cached), ensure_ascii=False, separators=(",", ":"), allow_nan=False
            )
        except (TypeError, ValueError):
            return tool_error("The cached edition is unavailable.")
        return {"content": [{"type": "text", "text": text}], "isError": False}

    def load_edition(self):
        # Imported lazily so startup never depends on the edition reader.
        with redirect_stdout(io.StringIO()):
            from . import edition
            return edition.cached(self.news_db)


def read_line(stream, limit=MAX_MESSAGE):
    """Read one newline-delimited frame; drain and flag oversized frames."""
    line = stream.readline(limit + 2)
    if not line:
        return None
    if not line.endswith(b"\n") and len(line) > limit + 1:
        while True:
            tail = stream.readline(limit + 2)
            if not tail or tail.endswith(b"\n"):
                break
        return _OVERSIZED
    if line.endswith(b"\n"):
        line = line[:-1]
        if line.endswith(b"\r"):
            line = line[:-1]
    if len(line) > limit:
        return _OVERSIZED
    return line


def respond(outstream, message):
    data = json.dumps(message, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    outstream.write(data.encode("utf-8") + b"\n")
    outstream.flush()


def serve(instream, outstream, server):
    """Serve newline-delimited JSON-RPC from instream until it closes."""
    while True:
        line = read_line(instream)
        if line is None:
            return
        if line is _OVERSIZED:
            respond(outstream, error_response(None, PARSE_ERROR, "Parse error"))
            continue
        if not line.strip():
            continue
        response = server.handle(line)
        if response is not None:
            respond(outstream, response)


def default_news_db():
    from .sidebar import default_state_path

    return default_state_path()


def parser():
    result = argparse.ArgumentParser(
        prog="python -m patchcue.mcp",
        description="Serve the cached Dawnfold edition over newline-delimited stdio MCP.",
    )
    result.add_argument(
        "--news-db", metavar="PATH", help="use a dedicated Dawnfold news database file"
    )
    return result


def main(argv=None):
    argument_parser = parser()
    args = argument_parser.parse_args(argv)
    if args.news_db is not None and not args.news_db.strip():
        argument_parser.error("--news-db must not be empty")
    path = Path(args.news_db) if args.news_db is not None else default_news_db()
    try:
        serve(sys.stdin.buffer, sys.stdout.buffer, Server(path))
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

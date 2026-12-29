from concurrent.futures import ThreadPoolExecutor

import configparser
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from patchcue.sidebar import DEFAULTS, Newsroom

REPO = Path(__file__).resolve().parents[1]
LINUX = REPO / "platforms" / "linux"
LAUNCHER = LINUX / "patchcue-news"
DESKTOP = LINUX / "patchcue-news.desktop"
README = LINUX / "README.md"
PANEL_HTML = REPO / "patchcue" / "panel" / "index.html"


def source_panel_title():
    """Return the <title> rendered by the shared panel asset.

    The UI brand rename lives in the source asset and lands separately, so the
    launcher test follows that asset instead of pinning either brand here.
    """
    match = re.search(r"<title>(.*?)</title>", PANEL_HTML.read_text(encoding="utf-8"),
                      re.IGNORECASE | re.DOTALL)
    if not match:
        raise AssertionError("patchcue/panel/index.html has no <title>")
    return match.group(1).strip()


def load_launcher():
    name = "patchcue_news_launcher_under_test"
    loader = importlib.machinery.SourceFileLoader(name, str(LAUNCHER))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def decode_desktop_exec(value):
    """Decode a Desktop Entry Exec value according to the freedesktop rules."""
    unescaped = []
    index = 0
    escapes = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}
    while index < len(value):
        char = value[index]
        if char == "\\":
            index += 1
            if index >= len(value):
                raise ValueError("trailing key-file escape")
            unescaped.append(escapes.get(value[index], value[index]))
        else:
            unescaped.append(char)
        index += 1
    text = "".join(unescaped)
    args = []
    index = 0
    while index < len(text):
        while index < len(text) and text[index] in " \t":
            index += 1
        if index >= len(text):
            break
        if text[index] == '"':
            index += 1
            chars = []
            while index < len(text) and text[index] != '"':
                if text[index] == "\\":
                    index += 1
                    if index >= len(text):
                        raise ValueError("dangling Exec escape")
                    chars.append(text[index])
                else:
                    chars.append(text[index])
                index += 1
            if index >= len(text):
                raise ValueError("unterminated Exec quote")
            index += 1
            arg = "".join(chars)
        else:
            chars = []
            while index < len(text) and text[index] not in " \t":
                if text[index] == "\\":
                    index += 1
                    if index >= len(text):
                        raise ValueError("dangling Exec escape")
                    chars.append(text[index])
                else:
                    chars.append(text[index])
                index += 1
            arg = "".join(chars)
        args.append(arg.replace("%%", "%"))
    return args


def state_of(proc):
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if not lines or not lines[0].startswith("patchcue-news: "):
        return ""
    return lines[0][len("patchcue-news: "):]


def make_env(root, **extra):
    root = Path(root)
    data, state, config, home = root / "data", root / "state", root / "config", root / "home"
    for folder in (data, state, config, home):
        folder.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "XDG_DATA_HOME": str(data),
        "XDG_STATE_HOME": str(state),
        "XDG_CONFIG_HOME": str(config),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PATCHCUE_PYTHON": sys.executable,
    }
    for key, value in extra.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = str(value)
    return env


def run_launcher(*args, env, launcher=LAUNCHER, timeout=30):
    return subprocess.run(
        [sys.executable, "-B", str(launcher), *map(str, args)],
        cwd=str(REPO), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, check=False,
    )


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def port_accepts(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def wait_until(predicate, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def http_json(port, path, timeout=4):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}{path}", timeout=timeout) as response:
        return response.status, json.load(response)


def http_text(port, path, timeout=4):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}{path}", timeout=timeout) as response:
        return response.status, response.read().decode("utf-8", "replace")


def http_post_json(port, path, payload, timeout=4):
    root = f"http://127.0.0.1:{port}"
    request = urllib.request.Request(
        root + path, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Origin": root, "Content-Type": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        return response.status, json.load(response)


def wait_for_health(port, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            status, data = http_json(port, "/api/health", timeout=0.5)
        except Exception:
            status, data = 0, None
        if status == 200 and isinstance(data, dict) and data.get("service") == "patchcue-news":
            return data
        time.sleep(0.05)
    return None


def process_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.exists():
        try:
            data = stat_path.read_text(encoding="ascii", errors="replace")
        except OSError:
            return True
        close = data.rfind(")")
        if close != -1 and data[close + 1:].lstrip()[:1] == "Z":
            return False
    return True


def terminate_process(proc):
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def kill_pid_file(path):
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def write_script(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def write_fake_cmdline(proc_root, pid, argv):
    proc_dir = proc_root / str(pid)
    proc_dir.mkdir(parents=True, exist_ok=True)
    payload = b"\0".join(os.fsencode(arg) for arg in argv) + b"\0"
    (proc_dir / "cmdline").write_bytes(payload)


def write_fake_proc(proc_root, pid, argv, start, boot="boot-test", state="S"):
    boot_path = proc_root / "sys" / "kernel" / "random" / "boot_id"
    boot_path.parent.mkdir(parents=True, exist_ok=True)
    boot_path.write_text(boot + "\n", encoding="ascii")
    proc_dir = proc_root / str(pid)
    proc_dir.mkdir(parents=True, exist_ok=True)
    fields = [state] + ["0"] * 18 + [str(start)]
    (proc_dir / "stat").write_text(
        f"{pid} (synthetic (proc)) " + " ".join(fields) + "\n", encoding="ascii")
    write_fake_cmdline(proc_root, pid, argv)


class StaticContract(unittest.TestCase):
    def test_desktop_template_is_valid_application_entry(self):
        self.assertTrue(DESKTOP.is_file())
        text = DESKTOP.read_text(encoding="utf-8")
        parser = configparser.RawConfigParser(interpolation=None, strict=True)
        parser.optionxform = str
        parser.read_string(text)
        self.assertEqual(parser.sections(), ["Desktop Entry"])
        entry = parser["Desktop Entry"]
        self.assertEqual(entry["Type"], "Application")
        self.assertEqual(entry["Name"], "Dawnfold")
        self.assertEqual(entry["GenericName"], "A personal newspaper")
        self.assertIn("Dawnfold", entry["Comment"])
        self.assertNotIn("PatchCue", entry["Comment"])
        keywords = [item for item in entry["Keywords"].split(";") if item]
        self.assertIn("dawnfold", keywords)
        self.assertNotIn("patchcue", keywords)
        self.assertEqual(DESKTOP.name, "patchcue-news.desktop")
        argv = decode_desktop_exec(entry["Exec"])
        self.assertEqual(len(argv), 2)
        self.assertEqual(argv[0], "python3")
        self.assertTrue(argv[1].startswith("/path/to/patchcue/"))
        self.assertTrue(argv[1].endswith("/platforms/linux/patchcue-news"))
        self.assertNotIn("=", argv[0])
        self.assertEqual(entry["Terminal"], "false")
        self.assertEqual(entry["Icon"], "applications-internet")
        self.assertIn("Version", entry)
        for absent in ("TryExec", "Path", "OnlyShowIn", "NotShowIn"):
            self.assertNotIn(absent, entry)
        self.assertEqual(entry.get("Hidden", "false"), "false")
        categories = [item for item in entry["Categories"].split(";") if item]
        self.assertIn("Network", categories)
        self.assertIn("Feed", categories)
        self.assertTrue(text.endswith("\n"))

    def test_launcher_static_safety_and_contract(self):
        text = LAUNCHER.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/usr/bin/env python3\n"))
        compile(text, str(LAUNCHER), "exec")
        for banned in ("shell=True", "os.system", "pkexec", "systemctl"):
            self.assertNotIn(banned, text)
        self.assertNotIn("sudo", text.lower())
        for token in (
            "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR",
            "PATCHCUE_INSTANCE", "PATCHCUE_PYTHON", "127.0.0.1", "start_new_session",
            "create_server", "--serve", "PROC_ROOT", "proc_start_identity",
            "pidfd_open", "pidfd_send_signal", "proc_start", "boot_id",
            "FAILURE_REPORT_STATES", "report_file_for", "write_report", "remove_report",
            "update_report", "os.replace",
        ):
            self.assertIn(token, text)

    def test_launcher_human_prose_uses_dawnfold_and_keeps_machine_identifiers(self):
        text = LAUNCHER.read_text(encoding="utf-8")
        self.assertNotIn("PatchCue News", text)
        for stale in (
            "PatchCue source package", "PatchCue health JSON", "Another PatchCue",
            "managed PatchCue", "PatchCue left", "PatchCue did not", "PatchCue service",
            "PatchCue News", "PatchCue was starting",
        ):
            self.assertNotIn(stale, text)
        for phrase in (
            "Dawnfold reader", "Dawnfold source package", "Dawnfold health JSON",
            "Dawnfold is already running", "Another Dawnfold service",
            "The managed Dawnfold service", "Dawnfold left it untouched",
            "dawnfold sidebar", "python3 -m patchcue sidebar",
            "local Dawnfold loopback service",
        ):
            self.assertIn(phrase, text, phrase)
        for machine in (
            'APP = "patchcue-news"',
            'DESKTOP_NAME = "patchcue-news.desktop"',
            'MANAGED_MARKER = "X-PatchCue-Managed=true"',
            'SERVICE_NAME = "patchcue-news"',
            'xdg_data_home() / "PatchCue" / "news.sqlite3"',
            "PATCHCUE_PYTHON", "PATCHCUE_INSTANCE", '"/api/health"',
            'finish_existing("already-running"', 'finish_existing("ready"',
            'emit("browser-failed"', 'emit("stopped"',
        ):
            self.assertIn(machine, text, machine)
        description = "Start or reuse the local Dawnfold loopback service"
        self.assertIn(description, text)

    def test_help_runs_without_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env.update({
                "HOME": tmp, "USERPROFILE": tmp,
                "XDG_DATA_HOME": str(Path(tmp) / "data"),
                "XDG_STATE_HOME": str(Path(tmp) / "state"),
                "XDG_CONFIG_HOME": str(Path(tmp) / "config"),
                "PYTHONDONTWRITEBYTECODE": "1",
            })
            proc = subprocess.run(
                [sys.executable, "-B", str(LAUNCHER), "--help"], cwd=str(REPO), env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", timeout=20, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            help_text = " ".join(proc.stdout.split())
            self.assertIn("usage: patchcue-news", proc.stdout)
            self.assertIn("Start or reuse the local Dawnfold loopback service", help_text)
            self.assertIn("default: $XDG_DATA_HOME/PatchCue/news.sqlite3", help_text)
            self.assertNotIn("PatchCue News", proc.stdout)
            for flag in ("--port", "--news-db", "--timeout", "--no-open", "--status",
                         "--stop", "--install-desktop", "--uninstall-desktop"):
                self.assertIn(flag, proc.stdout)
            default_http = run_launcher("--port", "80", "--status", env=env)
            self.assertEqual(default_http.returncode, 2)
            self.assertIn("Choose a port other than 80", default_http.stderr)
            self.assertFalse((Path(tmp) / "state").exists())
            self.assertFalse((Path(tmp) / "data").exists())

    def test_xdg_paths_and_desktop_quoting(self):
        module = load_launcher()
        with patch.dict(os.environ, {
            "HOME": "/home/synthetic user",
            "XDG_DATA_HOME": "/data/with space",
            "XDG_STATE_HOME": "",
            "XDG_CONFIG_HOME": "relative/config",
        }, clear=True):
            self.assertEqual(module.xdg_data_home(), Path("/data/with space"))
            self.assertEqual(module.data_database_path(),
                             Path("/data/with space") / "PatchCue" / "news.sqlite3")
            self.assertEqual(module.xdg_state_home(),
                             Path("/home/synthetic user") / ".local" / "state")
            self.assertEqual(module.xdg_config_home(), Path("/home/synthetic user") / ".config")
            self.assertIsNone(module.xdg_runtime_dir())
        with tempfile.TemporaryDirectory() as tmp:
            for value, expected in (("relative/run", None), (tmp, Path(tmp))):
                with patch.dict(os.environ, {"XDG_RUNTIME_DIR": value}, clear=True):
                    self.assertEqual(module.xdg_runtime_dir(), expected)
        with patch.dict(os.environ, {"HOME": "/home/x"}, clear=True):
            default_path = Path("/home/x") / ".local" / "share" / "PatchCue" / "news.sqlite3"
            self.assertEqual(module.resolve_database(None),
                             Path(os.path.abspath(str(default_path))))
        for raw in ("/opt/custom news.sqlite3", "relative news.sqlite3", "~/news.sqlite3"):
            expanded = os.path.expanduser(raw)
            if not os.path.isabs(expanded):
                expanded = os.path.abspath(expanded)
            self.assertEqual(module.resolve_database(raw), Path(expanded))
        for raw, expected in (
            ("/opt/patchcue/patchcue-news", "/opt/patchcue/patchcue-news"),
            ("/opt/Patch Cue/patchcue-news", '"/opt/Patch Cue/patchcue-news"'),
            ("/opt/a%b/patchcue-news", "/opt/a%%b/patchcue-news"),
            ("/opt/a'b/patchcue-news", '"/opt/a\'b/patchcue-news"'),
            ("/opt/a=b/patchcue-news", "/opt/a=b/patchcue-news"),
        ):
            encoded = module.desktop_exec_arg(raw)
            self.assertEqual(encoded, expected)
            self.assertEqual(decode_desktop_exec(encoded), [raw])
        for raw in ("/opt/Patch Cue/patchcue-news", "/opt/a$b/patchcue-news",
                    "/opt/a`b/patchcue-news", '/opt/a"b/patchcue-news',
                    "/opt/a\\b/patchcue-news", "/opt/a%b c/patchcue-news",
                    "/opt/caf\u00e9/patchcue-news"):
            self.assertEqual(decode_desktop_exec(module.desktop_exec_arg(raw)), [raw])
        for bad in ("/opt/bad\npath", ""):
            with self.assertRaises(ValueError):
                module.desktop_exec_arg(bad)
        with self.assertRaises(ValueError):
            module.desktop_exec_arg("/opt/venv=311/bin/python", executable=True)
        self.assertEqual(decode_desktop_exec(module.desktop_exec_arg("/opt/a=b/patchcue-news")),
                         ["/opt/a=b/patchcue-news"])

    def test_install_desktop_uses_selected_python_and_selects_311(self):
        module = load_launcher()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_python = str(root / "py311" / "python3")
            env = {
                "HOME": str(root / "home"), "XDG_DATA_HOME": str(root / "data"),
                "XDG_STATE_HOME": str(root / "state"), "XDG_CONFIG_HOME": str(root / "config"),
                "PATCHCUE_PYTHON": fake_python,
            }
            output = io.StringIO()
            with patch.dict(os.environ, env, clear=True), patch.object(
                module, "select_python", return_value=(fake_python, None)
            ), contextlib.redirect_stdout(output):
                code = module.command_install_desktop()
            self.assertEqual(code, 0, output.getvalue())
            self.assertIn("patchcue-news: desktop-installed", output.getvalue())
            target = root / "data" / "applications" / "patchcue-news.desktop"
            lines = [line for line in target.read_text(encoding="utf-8").splitlines()
                     if line.startswith("Exec=")]
            self.assertEqual(len(lines), 1)
            argv = decode_desktop_exec(lines[0][len("Exec="):])
            self.assertEqual(argv, [fake_python, str(LAUNCHER.resolve())])
            content = target.read_text(encoding="utf-8")
            self.assertIn("Name=Dawnfold\n", content)
            self.assertIn("GenericName=A personal newspaper\n", content)
            self.assertIn("X-PatchCue-Managed=true", content)
            self.assertNotIn("PatchCue News", content)
            target.unlink()
            output = io.StringIO()
            with patch.dict(os.environ, env, clear=True), patch.object(
                module, "select_python", return_value=(None, "Python 3.11 or newer was not found.")
            ), contextlib.redirect_stdout(output):
                code = module.command_install_desktop()
            self.assertEqual(code, 1, output.getvalue())
            self.assertIn("patchcue-news: not-installed", output.getvalue())
            self.assertFalse(target.exists())

        fake_sys = types.SimpleNamespace(version_info=(3, 10, 0), executable="/usr/bin/python3.10")
        with patch.object(module, "sys", fake_sys), patch.object(
            module, "_python_works", return_value=False
        ), patch.object(module.shutil, "which",
                        side_effect=lambda name: "/usr/bin/python3" if name == "python3" else None
                        ), patch.dict(os.environ, {"PATCHCUE_PYTHON": ""}, clear=True):
            selected, error = module.select_python()
        self.assertIsNone(selected)
        self.assertIn("3.11", error)
        with patch.object(module, "sys", fake_sys), patch.object(
            module, "_python_works", side_effect=lambda c: c == "/opt/bin/python3.11"
        ), patch.object(module.shutil, "which",
                        side_effect=lambda name: "/opt/bin/python3.11" if name == "python3.11" else None
                        ), patch.dict(os.environ, {"PATCHCUE_PYTHON": ""}, clear=True):
            self.assertEqual(module.select_python(), ("/opt/bin/python3.11", None))
        with patch.object(module, "sys", fake_sys), patch.object(
            module, "_python_works", return_value=True
        ), patch.dict(os.environ, {"PATCHCUE_PYTHON": fake_python}, clear=True):
            self.assertEqual(module.select_python(), (fake_python, None))

    def test_install_desktop_upgrades_legacy_managed_entry_in_place(self):
        module = load_launcher()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_python = str(root / "bin" / "python3.11")
            env = {
                "HOME": str(root / "home"), "XDG_DATA_HOME": str(root / "data"),
                "XDG_STATE_HOME": str(root / "state"), "XDG_CONFIG_HOME": str(root / "config"),
                "PATCHCUE_PYTHON": fake_python,
            }
            target = root / "data" / "applications" / "patchcue-news.desktop"
            target.parent.mkdir(parents=True)
            legacy = (
                "[Desktop Entry]\nType=Application\nName=PatchCue News\n"
                "Comment=Start the local PatchCue News service and open the browser reader\n"
                "Exec=python3 /old/path/platforms/linux/patchcue-news\n"
                "Terminal=false\nX-PatchCue-Managed=true\n"
            )
            target.write_text(legacy, encoding="utf-8")
            output = io.StringIO()
            with patch.dict(os.environ, env, clear=True), patch.object(
                module, "select_python", return_value=(fake_python, None)
            ), contextlib.redirect_stdout(output):
                code = module.command_install_desktop()
            self.assertEqual(code, 0, output.getvalue())
            content = target.read_text(encoding="utf-8")
            self.assertIn("Name=Dawnfold\n", content)
            self.assertIn("GenericName=A personal newspaper\n", content)
            self.assertIn("Comment=Start the local Dawnfold news service and open the browser reader\n", content)
            self.assertNotIn("PatchCue News", content)
            self.assertIn("X-PatchCue-Managed=true", content)
            self.assertEqual(content.count("X-PatchCue-Managed=true"), 1)
            self.assertEqual(target.name, "patchcue-news.desktop")
            self.assertEqual([path.name for path in target.parent.iterdir()], ["patchcue-news.desktop"])
            exec_lines = [line for line in content.splitlines() if line.startswith("Exec=")]
            self.assertEqual(len(exec_lines), 1)
            self.assertEqual(decode_desktop_exec(exec_lines[0][len("Exec="):]),
                             [fake_python, str(LAUNCHER.resolve())])

    def test_install_desktop_rejects_equal_sign_in_executable_path(self):
        module = load_launcher()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {
                "HOME": str(root / "home"), "XDG_DATA_HOME": str(root / "data"),
                "XDG_STATE_HOME": str(root / "state"), "XDG_CONFIG_HOME": str(root / "config"),
                "PATCHCUE_PYTHON": "/opt/venv=311/bin/python3",
            }
            output = io.StringIO()
            with patch.dict(os.environ, env, clear=True), patch.object(
                module, "select_python", return_value=("/opt/venv=311/bin/python3", None)
            ), contextlib.redirect_stdout(output):
                code = module.command_install_desktop()
            self.assertEqual(code, 1, output.getvalue())
            self.assertIn("patchcue-news: desktop-conflict", output.getvalue())
            self.assertIn("=", output.getvalue())
            self.assertFalse((root / "data" / "applications" / "patchcue-news.desktop").exists())

    def test_emit_utf8_under_ascii_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_home, state_home = root / "Data caf\u00e9", root / "State caf\u00e9"
            env = dict(os.environ)
            env.update({
                "HOME": str(root / "home"), "USERPROFILE": str(root / "home"),
                "XDG_DATA_HOME": str(data_home), "XDG_STATE_HOME": str(state_home),
                "XDG_CONFIG_HOME": str(root / "config"), "PATCHCUE_PYTHON": sys.executable,
                "PYTHONIOENCODING": "ascii", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0",
                "LC_ALL": "C", "LANG": "C", "PYTHONDONTWRITEBYTECODE": "1",
            })
            proc = subprocess.run(
                [sys.executable, "-B", str(LAUNCHER), "--install-desktop"], cwd=str(REPO),
                env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=30, check=False,
            )
            stdout = proc.stdout.decode("utf-8")
            self.assertEqual(proc.returncode, 0, stdout + proc.stderr.decode("utf-8", "replace"))
            self.assertIn("patchcue-news: desktop-installed", stdout)
            self.assertIn("caf\u00e9", stdout)
            self.assertTrue((data_home / "applications" / "patchcue-news.desktop").is_file())

    def test_readme_contract(self):
        text = README.read_text(encoding="utf-8").lower()
        for needle in (
            "xdg_data_home", "xdg_state_home", "xdg_config_home", "not-installed",
            "startup-failed", "port-in-use", "instance-conflict", "health-timeout",
            "browser-failed", "already-running", "stopped", "not-running", "ubuntu",
            "wsl", "unittest tests.test_linux_launcher", "--install-desktop", "--no-open",
            "no root", "create_server", "spaces", "python3 platforms/linux/patchcue-news",
            "dawnfold", "a personal newspaper", "report-<port>.json", "atomic",
            "terminal=false", "x-patchcue-managed=true", "failure reports",
        ):
            self.assertIn(needle, text, needle)
        self.assertNotIn("use it as-is", text)
        self.assertNotIn("# patchcue news on linux", text)
        self.assertNotIn("a non-patchcue listener", text)
        self.assertIn("the served `<title>` with that source asset", text)


class FailureReportContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="patchcue-report-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = {
            "HOME": str(self.root / "home"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_CONFIG_HOME": str(self.root / "config"),
        }
        self.state_dir = self.root / "state" / "patchcue-news"
        self.module = load_launcher()

    def emit(self, state, **fields):
        output = io.StringIO()
        with patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(output):
            self.module.emit(state, **fields)
        return output.getvalue()

    def report_path(self, port):
        return self.state_dir / f"report-{port}.json"

    def read_report(self, port):
        return json.loads(self.report_path(port).read_text(encoding="utf-8"))

    def test_failure_report_is_private_atomic_and_per_port(self):
        first_output = self.emit(
            "port-in-use", port=18765, detail="Synthetic conflict.\nSecond line.",
            url="http://127.0.0.1:18765/", database=str(self.root / "news.sqlite3"),
        )
        self.assertIn("patchcue-news: port-in-use", first_output)
        second_output = self.emit("startup-failed", port=18766, detail="Other port failed.")
        self.assertIn("patchcue-news: startup-failed", second_output)
        first, second = self.report_path(18765), self.report_path(18766)
        self.assertTrue(first.is_file() and second.is_file())
        self.assertEqual(sorted(path.name for path in self.state_dir.iterdir()),
                         ["report-18765.json", "report-18766.json"])
        self.assertEqual([path.name for path in self.state_dir.iterdir()
                          if path.name.endswith(".tmp")], [])
        data = json.loads(first.read_text(encoding="utf-8"))
        self.assertEqual(set(data), {"at", "database", "detail", "port", "state", "url"})
        self.assertEqual(data["state"], "port-in-use")
        self.assertEqual(data["port"], 18765)
        self.assertEqual(data["detail"], "Synthetic conflict.\nSecond line.")
        self.assertEqual(data["url"], "http://127.0.0.1:18765/")
        self.assertIsInstance(data["at"], int)
        self.assertNotIn("instance", data)
        other = json.loads(second.read_text(encoding="utf-8"))
        self.assertEqual((other["state"], other["port"]), ("startup-failed", 18766))
        self.assertEqual(json.loads(first.read_text(encoding="utf-8")), data)
        for invalid in (0, -1, 65536, "18767", True, None):
            self.emit("port-in-use", port=invalid, detail="Ignored.")
        self.emit("port-in-use", detail="Ignored.")
        self.assertEqual(sorted(path.name for path in self.state_dir.iterdir()),
                         ["report-18765.json", "report-18766.json"])
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.state_dir.stat().st_mode) & 0o077, 0)
            self.assertEqual(stat.S_IMODE(first.stat().st_mode) & 0o077, 0)
            self.assertEqual(stat.S_IMODE(second.stat().st_mode) & 0o077, 0)

    def test_report_is_cleared_only_by_resolving_states(self):
        port = 18765
        report = self.report_path(port)
        self.emit("startup-failed", port=port, detail="Synthetic startup failure.")
        self.assertTrue(report.is_file())
        self.emit("not-running", port=port, detail="No service is running.")
        self.assertTrue(report.is_file())
        self.assertEqual(self.read_report(port)["state"], "startup-failed")
        self.emit("running", port=port, url=f"http://127.0.0.1:{port}/")
        self.assertTrue(report.is_file())
        self.assertEqual(self.read_report(port)["state"], "startup-failed")
        self.emit("already-running", port=port, url=f"http://127.0.0.1:{port}/")
        self.assertFalse(report.exists())
        self.emit("browser-failed", port=port, service="running",
                  detail="Synthetic browser failure.")
        self.assertTrue(report.is_file())
        self.assertEqual(self.read_report(port)["state"], "browser-failed")
        self.emit("stopped", port=port, pid=123)
        self.assertFalse(report.exists())
        self.emit("ready", port=port, url=f"http://127.0.0.1:{port}/")
        self.assertFalse(report.exists())
        self.emit("ready", port=18766, url="http://127.0.0.1:18766/")
        self.assertFalse(self.report_path(18766).exists())

    def test_report_write_failure_does_not_mask_output_or_replace_report(self):
        port = 18765
        self.emit("port-in-use", port=port, detail="First failure.")
        report = self.report_path(port)
        before = report.read_bytes()
        with patch.dict(os.environ, self.env, clear=True), patch.object(
            self.module.os, "replace", side_effect=OSError("simulated replace failure")
        ):
            with self.assertRaises(OSError):
                self.module.write_report(port, {"state": "second", "port": port, "at": 2})
        self.assertEqual(report.read_bytes(), before)
        self.assertEqual([path.name for path in self.state_dir.iterdir()
                          if path.name.endswith(".tmp")], [])
        with patch.dict(os.environ, self.env, clear=True), patch.object(
            self.module, "write_report", side_effect=OSError("simulated disk full")
        ):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.module.emit("health-timeout", port=port, detail="Synthetic timeout.")
        text = output.getvalue()
        self.assertIn("patchcue-news: health-timeout", text)
        self.assertIn("detail=Synthetic timeout.", text)
        self.assertEqual(report.read_bytes(), before)


class OwnershipContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="patchcue-owner-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.proc = self.root / "proc"
        self.module = load_launcher()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(self.module, "PROC_ROOT", self.proc))
        # Keep report writes inside the test profile, including on Windows.
        stack.enter_context(patch.object(self.module, "state_directory", return_value=self.root))
        stack.enter_context(patch.object(self.module.os, "name", "posix"))
        self.pid = 424242
        self.port = 18765
        self.database = str(self.root / "news.sqlite3")
        self.start = 123456
        self.argv = [
            "/usr/bin/python3", "-B", str(self.module.SCRIPT_PATH),
            "--serve", str(self.port), self.database,
        ]
        write_fake_proc(self.proc, self.pid, self.argv, self.start)
        self.state = {
            "port": self.port,
            "instance": "a" * 32,
            "database": self.database,
            "url": f"http://127.0.0.1:{self.port}/",
            "pid": self.pid,
            "launcher": str(self.module.SCRIPT_PATH),
            "proc_start": self.start,
            "boot_id": "boot-test",
        }

    def test_ownership_requires_exact_argv_and_process_start_identity(self):
        module = self.module
        self.assertTrue(module.is_our_service(self.pid, self.port, self.state))
        for bad_argv in (
            ["/usr/bin/python3", "-B", "/tmp/other/patchcue-news",
             "--serve", str(self.port), self.database],
            [*self.argv, "--extra"],
            ["/usr/bin/python3", "-B", str(module.SCRIPT_PATH),
             "--serve", str(self.port + 1), self.database],
            ["/usr/bin/python3", "--serve", str(self.port),
             str(module.SCRIPT_PATH), self.database],
        ):
            write_fake_cmdline(self.proc, self.pid, bad_argv)
            self.assertFalse(module.is_our_service(self.pid, self.port, self.state), bad_argv)
        write_fake_cmdline(self.proc, self.pid, self.argv)
        for broken in (
            {key: value for key, value in self.state.items() if key != "proc_start"},
            {**self.state, "proc_start": True},
            {**self.state, "proc_start": str(self.start)},
            {**self.state, "boot_id": "other-boot"},
            {**self.state, "launcher": "/tmp/other/patchcue-news"},
        ):
            self.assertFalse(module.is_our_service(self.pid, self.port, broken))
        self.assertFalse(module.is_our_service(True, self.port, self.state))
        write_fake_proc(self.proc, self.pid, self.argv, self.start + 1)
        self.assertFalse(module.is_our_service(self.pid, self.port, self.state))

    @patch.object(signal, "SIGKILL", getattr(signal, "SIGKILL", 9), create=True)
    def test_stop_never_signals_after_pid_reuse_and_retries_via_pidfd(self):
        module = self.module
        sent = []

        def sender(fd, sig):
            sent.append((fd, sig))
            if sig == signal.SIGINT:
                write_fake_proc(self.proc, self.pid, self.argv, self.start + 1)

        with patch.object(module.os, "pidfd_open", return_value=77, create=True) as opened, \
             patch.object(module.signal, "pidfd_send_signal", side_effect=sender, create=True), \
             patch.object(module.os, "close") as closed, \
             patch.object(module.os, "kill", side_effect=AssertionError("os.kill must not run")):
            self.assertTrue(module.stop_process(self.pid, self.port, self.state))
        opened.assert_called_once_with(self.pid)
        closed.assert_called_once_with(77)
        self.assertEqual(sent, [(77, signal.SIGINT)])

        write_fake_proc(self.proc, self.pid, self.argv, self.start)
        sent.clear()
        with patch.object(module.os, "pidfd_open", return_value=88, create=True), \
             patch.object(module.signal, "pidfd_send_signal",
                          side_effect=lambda fd, sig: sent.append((fd, sig)), create=True), \
             patch.object(module.os, "close"), \
             patch.object(module.os, "kill", side_effect=AssertionError("os.kill must not run")), \
             patch.object(module, "wait_until", return_value=False):
            self.assertFalse(module.stop_process(self.pid, self.port, self.state))
        self.assertEqual([sig for _, sig in sent], [signal.SIGINT, signal.SIGTERM, signal.SIGKILL])
        self.assertTrue(all(fd == 88 for fd, _ in sent))

    def test_corrupt_or_unverifiable_ownership_sends_no_signal(self):
        module = self.module
        corrupted = {key: value for key, value in self.state.items() if key != "proc_start"}
        with patch.object(module.os, "pidfd_open", return_value=99, create=True) as opened, \
             patch.object(module.signal, "pidfd_send_signal", create=True) as sender, \
             patch.object(module.os, "close"), \
             patch.object(module.os, "kill", side_effect=AssertionError("os.kill must not run")):
            self.assertFalse(module.stop_process(self.pid, self.port, corrupted))
        opened.assert_not_called()
        sender.assert_not_called()

    def test_missing_pidfd_is_explicitly_unsupported_without_signalling(self):
        module = self.module
        output = io.StringIO()
        args = types.SimpleNamespace(port=self.port)
        with patch.object(module, "read_state", return_value=self.state), \
             patch.object(module, "classify_port", return_value=(
                 "patchcue", {"kind": "patchcue", "instance": self.state["instance"]})), \
             patch.object(module, "pid_alive", return_value=True), \
             patch.object(module, "is_our_service", return_value=True), \
             patch.object(module.os, "pidfd_open", None, create=True), \
             patch.object(module.signal, "pidfd_send_signal", None, create=True), \
             patch.object(module.os, "kill", side_effect=AssertionError("os.kill must not run")), \
             contextlib.redirect_stdout(output):
            code = module.command_stop(args)
        self.assertEqual(code, 1)
        self.assertIn("patchcue-news: stop-failed", output.getvalue())
        self.assertIn("pidfd", output.getvalue())


@unittest.skipUnless(
    sys.platform.startswith("linux") and Path("/proc/self/cmdline").is_file(),
    "dynamic launcher lifecycle checks require Linux procfs",
)
class LauncherLifecycle(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="patchcue-linux-test-")
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.env = make_env(self.root / "env")
        self.port = free_port()
        self.addCleanup(self._cleanup_port, self.port, self.env, LAUNCHER)

    def _cleanup_port(self, port, env, launcher):
        try:
            run_launcher("--port", port, "--stop", env=env, launcher=launcher, timeout=20)
        except Exception:
            pass
        state_file = Path(env["XDG_STATE_HOME"]) / "patchcue-news" / f"server-{port}.json"
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        pid = data.get("pid")
        if isinstance(pid, int) and pid > 0:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def launch(self, *args, env=None, launcher=LAUNCHER, timeout=30):
        return run_launcher(*args, env=self.env if env is None else env,
                            launcher=launcher, timeout=timeout)

    def test_start_reuse_status_stop_and_xdg_paths(self):
        proc = self.launch("--port", self.port, "--timeout", "10", "--no-open")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(state_of(proc), "ready")
        expected_db = Path(self.env["XDG_DATA_HOME"]) / "PatchCue" / "news.sqlite3"
        expected_url = f"http://127.0.0.1:{self.port}/"
        self.assertIn(f"url={expected_url}", proc.stdout)
        self.assertIn(f"database={expected_db}", proc.stdout)
        self.assertTrue(expected_db.is_file())
        self.assertEqual(stat.S_IMODE(expected_db.stat().st_mode) & 0o077, 0)
        state_dir = Path(self.env["XDG_STATE_HOME"]) / "patchcue-news"
        state_file, log_file = state_dir / f"server-{self.port}.json", state_dir / f"server-{self.port}.log"
        self.assertTrue(state_file.is_file() and log_file.is_file())
        self.assertEqual(stat.S_IMODE(state_file.stat().st_mode) & 0o077, 0)
        state = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(state["port"], self.port)
        self.assertEqual(state["database"], str(expected_db))
        self.assertEqual(state["url"], expected_url)
        self.assertGreaterEqual(len(state["instance"]), 16)
        pid = state["pid"]
        self.assertTrue(process_alive(pid))
        status, health = http_json(self.port, "/api/health")
        self.assertEqual((status, health["service"], health.get("instance")),
                         (200, "patchcue-news", state["instance"]))
        status, page = http_text(self.port, "/")
        self.assertEqual(status, 200)
        self.assertIn(f"<title>{source_panel_title()}</title>", page)

        again = self.launch("--port", self.port, "--timeout", "10", "--no-open")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(state_of(again), "already-running")
        self.assertIn(f"url={expected_url}", again.stdout)
        self.assertEqual(json.loads(state_file.read_text(encoding="utf-8"))["pid"], pid)
        status_proc = self.launch("--port", self.port, "--status")
        self.assertEqual((status_proc.returncode, state_of(status_proc)), (0, "running"))
        self.assertIn(f"database={expected_db}", status_proc.stdout)
        stop_proc = self.launch("--port", self.port, "--stop")
        self.assertEqual((stop_proc.returncode, state_of(stop_proc)), (0, "stopped"))
        self.assertFalse(state_file.exists())
        self.assertTrue(wait_until(lambda: not port_accepts(self.port), 5))
        self.assertTrue(wait_until(lambda: not process_alive(pid), 5))
        again_stop = self.launch("--port", self.port, "--stop")
        self.assertEqual((again_stop.returncode, state_of(again_stop)), (0, "not-running"))
        not_running = self.launch("--port", self.port, "--status")
        self.assertNotEqual(not_running.returncode, 0)
        self.assertEqual(state_of(not_running), "not-running")

    def test_concurrent_starts_reuse_the_winning_service(self):
        start = threading.Barrier(2)

        def launch():
            start.wait(timeout=5)
            return self.launch("--port", self.port, "--timeout", "10", "--no-open")

        with ThreadPoolExecutor(max_workers=2) as executor:
            jobs = [executor.submit(launch) for _ in range(2)]
            results = [job.result(timeout=35) for job in jobs]
        self.assertEqual(sorted((result.returncode, state_of(result)) for result in results),
                         [(0, "already-running"), (0, "ready")],
                         [(result.stdout, result.stderr) for result in results])
        self.assertEqual(state_of(self.launch("--port", self.port, "--status")), "running")
        self.assertEqual(state_of(self.launch("--port", self.port, "--stop")), "stopped")

    def test_unresponsive_service_keeps_ownership_and_can_be_stopped(self):
        proc = self.launch("--port", self.port, "--no-open")
        self.assertEqual((proc.returncode, state_of(proc)), (0, "ready"), proc.stdout)
        path = Path(self.env["XDG_STATE_HOME"]) / "patchcue-news" / f"server-{self.port}.json"
        before = path.read_bytes()
        handle = os.pidfd_open(json.loads(before)["pid"])
        try:
            signal.pidfd_send_signal(handle, signal.SIGSTOP)
            status = self.launch("--port", self.port, "--status")
            self.assertEqual((status.returncode, state_of(status)), (1, "unresponsive"), status.stdout)
            restart = self.launch("--port", self.port, "--no-open")
            self.assertEqual((restart.returncode, state_of(restart)), (1, "unresponsive"), restart.stdout)
            self.assertEqual(path.read_bytes(), before)
            stopped = self.launch("--port", self.port, "--stop")
            self.assertEqual((stopped.returncode, state_of(stopped)), (0, "stopped"), stopped.stdout)
        finally:
            try:
                signal.pidfd_send_signal(handle, signal.SIGCONT)
            except ProcessLookupError:
                pass
            os.close(handle)
        self.assertFalse(path.exists())
        self.assertFalse(port_accepts(self.port))

    def test_relative_xdg_values_fall_back_to_home(self):
        env = make_env(self.root / "relative-env", XDG_DATA_HOME="relative/data",
                       XDG_STATE_HOME="", XDG_CONFIG_HOME="relative/config")
        self.addCleanup(self._cleanup_port, self.port, env, LAUNCHER)
        proc = self.launch("--port", self.port, "--timeout", "10", "--no-open", env=env)
        self.assertEqual((proc.returncode, state_of(proc)), (0, "ready"), proc.stdout + proc.stderr)
        home = Path(env["HOME"])
        expected_db = home / ".local" / "share" / "PatchCue" / "news.sqlite3"
        state_file = home / ".local" / "state" / "patchcue-news" / f"server-{self.port}.json"
        self.assertTrue(expected_db.is_file() and state_file.is_file())
        self.assertIn(f"database={expected_db}", proc.stdout)
        self.assertFalse((REPO / "relative").exists())

    def test_missing_source_python_and_startup_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            lone = Path(tmp) / "platforms" / "linux" / "patchcue-news"
            lone.parent.mkdir(parents=True)
            shutil.copy2(LAUNCHER, lone)
            env = make_env(Path(tmp) / "lone-env")
            proc = run_launcher("--port", self.port, "--no-open", env=env, launcher=lone)
            self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(state_of(proc), "not-installed")
            self.assertIn("patchcue", proc.stdout.lower())
        missing = make_env(self.root / "missing-python",
                           PATCHCUE_PYTHON=str(self.root / "missing" / "python"))
        proc = self.launch("--port", self.port, "--no-open", env=missing)
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(state_of(proc), "not-installed")
        self.assertIn("PATCHCUE_PYTHON", proc.stdout)
        directory_db = self.root / "database-is-a-directory"
        directory_db.mkdir()
        proc = self.launch("--port", self.port, "--news-db", str(directory_db), "--no-open")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(state_of(proc), "startup-failed")
        self.assertIn("directory", proc.stdout.lower())
        failing = write_script(
            self.root / "failing-python",
            "#!/usr/bin/env python3\nimport sys\n"
            "if '-c' in sys.argv:\n    sys.exit(0)\n"
            "print('synthetic startup boom', file=sys.stderr)\nsys.exit(7)\n",
        )
        env = make_env(self.root / "failing-env", PATCHCUE_PYTHON=str(failing))
        failing_port = free_port()
        self.addCleanup(self._cleanup_port, failing_port, env, LAUNCHER)
        proc = self.launch("--port", failing_port, "--timeout", "5", "--no-open", env=env)
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(state_of(proc), "startup-failed")
        self.assertIn("code 7", proc.stdout)
        self.assertIn("synthetic startup boom", proc.stdout)
        state_file = Path(env["XDG_STATE_HOME"]) / "patchcue-news" / f"server-{failing_port}.json"
        self.assertFalse(state_file.exists())
        log_file = Path(env["XDG_STATE_HOME"]) / "patchcue-news" / f"server-{failing_port}.log"
        self.assertIn("synthetic startup boom", log_file.read_text(encoding="utf-8"))
        bad_timeout = self.launch("--port", self.port, "--timeout", "0", "--no-open")
        self.assertEqual(bad_timeout.returncode, 2)

    def test_health_timeout_is_bounded_and_cleans_child(self):
        pid_file = self.root / "slow-service.pid"
        slow = write_script(
            self.root / "slow-python",
            "#!/usr/bin/env python3\nimport os, sys, time\n"
            "if '-c' in sys.argv:\n    sys.exit(0)\n"
            f"with open({str(pid_file)!r}, 'w', encoding='utf-8') as handle:\n"
            "    handle.write(str(os.getpid()))\ntime.sleep(60)\n",
        )
        env = make_env(self.root / "slow-env", PATCHCUE_PYTHON=str(slow))
        slow_port = free_port()
        self.addCleanup(self._cleanup_port, slow_port, env, LAUNCHER)
        started = time.monotonic()
        proc = self.launch("--port", slow_port, "--timeout", "1.0", "--no-open", env=env, timeout=20)
        elapsed = time.monotonic() - started
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(state_of(proc), "health-timeout")
        self.assertIn("within 1 seconds", proc.stdout)
        self.assertLess(elapsed, 10)
        self.assertGreaterEqual(elapsed, 0.8)
        self.assertTrue(pid_file.exists())
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        self.assertTrue(wait_until(lambda: not process_alive(pid), 5))
        state_file = Path(env["XDG_STATE_HOME"]) / "patchcue-news" / f"server-{slow_port}.json"
        self.assertFalse(state_file.exists())
        self.assertFalse(port_accepts(slow_port))

    def test_failed_launch_report_is_private_atomic_and_cleared_on_success(self):
        env = make_env(self.root / "report-env")
        self.addCleanup(self._cleanup_port, self.port, env, LAUNCHER)
        db_dir = self.root / "report-db-is-directory"
        db_dir.mkdir()
        state_dir = Path(env["XDG_STATE_HOME"]) / "patchcue-news"
        report = state_dir / f"report-{self.port}.json"
        proc = self.launch("--port", self.port, "--news-db", str(db_dir), "--no-open", env=env)
        self.assertEqual((proc.returncode, state_of(proc)), (1, "startup-failed"),
                         proc.stdout + proc.stderr)
        self.assertTrue(report.is_file())
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual((data["state"], data["port"]), ("startup-failed", self.port))
        self.assertIn("directory", data["detail"])
        self.assertIsInstance(data["at"], int)
        self.assertNotIn("instance", data)
        self.assertEqual(stat.S_IMODE(state_dir.stat().st_mode) & 0o077, 0)
        self.assertEqual(stat.S_IMODE(report.stat().st_mode) & 0o077, 0)
        self.assertEqual([path.name for path in state_dir.iterdir()
                          if path.name.endswith(".tmp")], [])
        # A read-only --status that reports not-running keeps the failure report.
        status_proc = self.launch("--port", self.port, "--status", env=env)
        self.assertEqual((status_proc.returncode, state_of(status_proc)), (1, "not-running"),
                         status_proc.stdout + status_proc.stderr)
        self.assertEqual(json.loads(report.read_text(encoding="utf-8"))["state"], "startup-failed")
        # A successful launch on the same port removes the stale failure report.
        started = self.launch("--port", self.port, "--timeout", "10", "--no-open", env=env)
        self.assertEqual((started.returncode, state_of(started)), (0, "ready"),
                         started.stdout + started.stderr)
        self.assertFalse(report.exists())

    def test_foreign_listeners_are_left_untouched(self):
        class ForeignHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"service": "not-patchcue"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), ForeignHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        foreign_port = server.server_port
        env = make_env(self.root / "foreign-env")
        proc = run_launcher("--port", foreign_port, "--no-open", env=env)
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(state_of(proc), "port-in-use")
        state_file = Path(env["XDG_STATE_HOME"]) / "patchcue-news" / f"server-{foreign_port}.json"
        self.assertFalse(state_file.exists())
        status, data = http_json(foreign_port, "/api/health")
        self.assertEqual((status, data["service"]), (200, "not-patchcue"))
        stopped = run_launcher("--port", foreign_port, "--stop", env=env)
        self.assertNotEqual(stopped.returncode, 0)
        self.assertEqual(state_of(stopped), "port-in-use")
        self.assertEqual(http_json(foreign_port, "/api/health")[1]["service"], "not-patchcue")

        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        raw.bind(("127.0.0.1", 0))
        raw.listen(8)
        raw.settimeout(0.2)
        raw_port, accepted, stop_event = raw.getsockname()[1], [], threading.Event()

        def accept_loop():
            while not stop_event.is_set():
                try:
                    accepted.append(raw.accept()[0])
                except socket.timeout:
                    continue
                except OSError:
                    return

        def close_accepted():
            for connection in list(accepted):
                try:
                    connection.close()
                except OSError:
                    pass

        raw_thread = threading.Thread(target=accept_loop, daemon=True)
        raw_thread.start()
        self.addCleanup(raw_thread.join, 2)
        self.addCleanup(close_accepted)
        self.addCleanup(raw.close)
        self.addCleanup(stop_event.set)
        raw_env = make_env(self.root / "raw-env")
        started = time.monotonic()
        proc = run_launcher("--port", raw_port, "--no-open", env=raw_env, timeout=20)
        elapsed = time.monotonic() - started
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(state_of(proc), "port-in-use")
        self.assertLess(elapsed, 8)
        with socket.create_connection(("127.0.0.1", raw_port), timeout=1):
            pass

    def test_managed_and_foreign_patchcue_instances(self):
        env_a, port_a = make_env(self.root / "instance-a"), free_port()
        self.addCleanup(self._cleanup_port, port_a, env_a, LAUNCHER)
        started = run_launcher("--port", port_a, "--timeout", "10", "--no-open", env=env_a)
        self.assertEqual((started.returncode, state_of(started)), (0, "ready"), started.stdout + started.stderr)
        state_a = json.loads((Path(env_a["XDG_STATE_HOME"]) / "patchcue-news" / f"server-{port_a}.json").read_text(encoding="utf-8"))
        health_before = http_json(port_a, "/api/health")[1]
        env_b = make_env(self.root / "instance-b")
        self.addCleanup(self._cleanup_port, port_a, env_b, LAUNCHER)
        conflict = run_launcher("--port", port_a, "--no-open", env=env_b)
        self.assertEqual(state_of(conflict), "instance-conflict")
        self.assertNotEqual(conflict.returncode, 0)
        self.assertFalse((Path(env_b["XDG_STATE_HOME"]) / "patchcue-news" / f"server-{port_a}.json").exists())
        self.assertEqual(http_json(port_a, "/api/health")[1], health_before)
        other_db = self.root / "other.sqlite3"
        conflict_db = run_launcher("--port", port_a, "--news-db", str(other_db), "--no-open", env=env_a)
        self.assertEqual(state_of(conflict_db), "instance-conflict")
        self.assertFalse(other_db.exists())
        self.assertEqual(http_json(port_a, "/api/health")[1], health_before)

        manual_port = free_port()
        manual_env = dict(os.environ)
        manual_env.pop("PATCHCUE_INSTANCE", None)
        manual_env["PYTHONDONTWRITEBYTECODE"] = "1"
        manual = subprocess.Popen(
            [sys.executable, "-B", "-m", "patchcue", "sidebar", "--port", str(manual_port),
             "--news-db", str(self.root / "manual.sqlite3")],
            cwd=str(REPO), env=manual_env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(terminate_process, manual)
        health = wait_for_health(manual_port)
        self.assertIsNotNone(health)
        self.assertNotIn("instance", health)
        env_m = make_env(self.root / "manual-env")
        conflict_m = run_launcher("--port", manual_port, "--no-open", env=env_m)
        self.assertEqual(state_of(conflict_m), "instance-conflict")
        self.assertIsNone(manual.poll())
        stopped = run_launcher("--port", port_a, "--stop", env=env_a)
        self.assertEqual((stopped.returncode, state_of(stopped)), (0, "stopped"))
        self.assertIn(f"pid={state_a['pid']}", stopped.stdout)

    def test_stale_state_does_not_kill_unrelated_process(self):
        unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        self.addCleanup(terminate_process, unrelated)
        env, stale_port = make_env(self.root / "stale-env"), free_port()
        self.addCleanup(self._cleanup_port, stale_port, env, LAUNCHER)
        state_dir = Path(env["XDG_STATE_HOME"]) / "patchcue-news"
        state_dir.mkdir(parents=True, exist_ok=True)
        state_file = state_dir / f"server-{stale_port}.json"
        stale = {"port": stale_port, "instance": "0" * 32,
                 "database": str(Path(env["XDG_DATA_HOME"]) / "PatchCue" / "news.sqlite3"),
                 "url": f"http://127.0.0.1:{stale_port}/", "pid": unrelated.pid,
                 "log": str(state_dir / f"server-{stale_port}.log")}
        state_file.write_text(json.dumps(stale), encoding="utf-8")
        status_proc = run_launcher("--port", stale_port, "--status", env=env)
        self.assertNotEqual(status_proc.returncode, 0)
        self.assertEqual(state_of(status_proc), "not-running")
        self.assertIn(f"pid {unrelated.pid}", status_proc.stdout)
        self.assertTrue(state_file.exists())
        stopped = run_launcher("--port", stale_port, "--stop", env=env)
        self.assertEqual((stopped.returncode, state_of(stopped)), (0, "not-running"))
        self.assertFalse(state_file.exists())
        self.assertIsNone(unrelated.poll())

        state_file.write_text(json.dumps(stale), encoding="utf-8")
        proc = run_launcher("--port", stale_port, "--timeout", "10", "--no-open", env=env)
        self.assertEqual((proc.returncode, state_of(proc)), (0, "ready"), proc.stdout + proc.stderr)
        self.assertIsNone(unrelated.poll())
        state = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertNotEqual(state["pid"], unrelated.pid)
        stopped = run_launcher("--port", stale_port, "--stop", env=env)
        self.assertEqual((stopped.returncode, state_of(stopped)), (0, "stopped"))
        self.assertIsNone(unrelated.poll())

    def test_paths_with_spaces_and_desktop_entry(self):
        repo_copy = self.root / "Patch Cue $x 'single' \"double\" \u00fc"
        repo_copy.mkdir(parents=True)
        shutil.copytree(REPO / "patchcue", repo_copy / "patchcue",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        linux_copy = repo_copy / "platforms" / "linux"
        linux_copy.mkdir(parents=True)
        shutil.copy2(LAUNCHER, linux_copy / "patchcue-news")
        shutil.copy2(DESKTOP, linux_copy / "patchcue-news.desktop")
        launcher_copy = linux_copy / "patchcue-news"
        data_home = self.root / "Data $HOME 'q' \"d\" \u00fc"
        state_home, home = self.root / "State $x 'q'", self.root / "Home $x"
        env = make_env(self.root / "copied-env", HOME=str(home),
                       XDG_DATA_HOME=str(data_home), XDG_STATE_HOME=str(state_home))
        install = run_launcher("--install-desktop", env=env, launcher=launcher_copy)
        self.assertEqual((install.returncode, state_of(install)), (0, "desktop-installed"), install.stdout + install.stderr)
        target = data_home / "applications" / "patchcue-news.desktop"
        content = target.read_text(encoding="utf-8")
        self.assertIn("X-PatchCue-Managed=true", content)
        self.assertIn("Name=Dawnfold", content)
        self.assertIn("GenericName=A personal newspaper", content)
        self.assertNotIn("PatchCue News", content)
        self.assertNotIn("TryExec=", content)
        exec_lines = [line for line in content.splitlines() if line.startswith("Exec=")]
        self.assertEqual(len(exec_lines), 1)
        argv = decode_desktop_exec(exec_lines[0][len("Exec="):])
        self.assertEqual(len(argv), 2)
        self.assertEqual(Path(argv[0]).resolve(), Path(sys.executable).resolve())
        self.assertEqual(argv[1], str(launcher_copy.resolve()))
        validator = shutil.which("desktop-file-validate")
        if validator:
            checked = subprocess.run([validator, str(target)], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                     encoding="utf-8", errors="replace", timeout=15, check=False)
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        port = free_port()
        self.addCleanup(self._cleanup_port, port, env, launcher_copy)
        def run_exec(*extra):
            return subprocess.run(
                [*argv, "--port", str(port), "--timeout", "10", "--no-open", *extra],
                cwd=str(self.root), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                timeout=30, check=False,
            )
        started = run_exec()
        self.assertEqual((started.returncode, state_of(started)), (0, "ready"), started.stdout + started.stderr)
        expected_db = data_home / "PatchCue" / "news.sqlite3"
        self.assertTrue(expected_db.is_file())
        self.assertIn(f"database={expected_db}", started.stdout)
        self.assertTrue((state_home / "patchcue-news" / f"server-{port}.json").is_file())
        stopped = run_launcher("--port", port, "--stop", env=env, launcher=launcher_copy)
        self.assertEqual((stopped.returncode, state_of(stopped)), (0, "stopped"), stopped.stdout + stopped.stderr)
        custom_db = self.root / "custom data $x 'q' \"d\"" / "news archive.sqlite3"
        custom = run_exec("--news-db", str(custom_db))
        self.assertEqual((custom.returncode, state_of(custom)), (0, "ready"), custom.stdout + custom.stderr)
        self.assertTrue(custom_db.is_file())
        self.assertIn(f"database={custom_db}", custom.stdout)
        stopped = run_launcher("--port", port, "--stop", env=env, launcher=launcher_copy)
        self.assertEqual(state_of(stopped), "stopped")
        removed = run_launcher("--uninstall-desktop", env=env, launcher=launcher_copy)
        self.assertEqual((removed.returncode, state_of(removed)), (0, "desktop-removed"))
        self.assertFalse(target.exists())
        again = run_launcher("--uninstall-desktop", env=env, launcher=launcher_copy)
        self.assertEqual((again.returncode, state_of(again)), (0, "desktop-not-installed"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("[Desktop Entry]\nType=Application\nName=User file\n", encoding="utf-8")
        conflict = run_launcher("--install-desktop", env=env, launcher=launcher_copy)
        self.assertEqual(state_of(conflict), "desktop-conflict")
        self.assertIn("User file", target.read_text(encoding="utf-8"))
        conflict_remove = run_launcher("--uninstall-desktop", env=env, launcher=launcher_copy)
        self.assertEqual(state_of(conflict_remove), "desktop-conflict")
        self.assertTrue(target.exists())

    def test_desktop_install_selects_python_and_rejects_equal_executable(self):
        wrapper = write_script(self.root / "bin" / "python3.11-wrapper",
                               "#!/bin/sh\nexec " + shlex.quote(sys.executable) + ' "$@"\n')
        env = make_env(self.root / "install-env", PATCHCUE_PYTHON=str(wrapper))
        install = run_launcher("--install-desktop", env=env)
        self.assertEqual((install.returncode, state_of(install)), (0, "desktop-installed"), install.stdout + install.stderr)
        target = Path(env["XDG_DATA_HOME"]) / "applications" / "patchcue-news.desktop"
        exec_lines = [line for line in target.read_text(encoding="utf-8").splitlines() if line.startswith("Exec=")]
        argv = decode_desktop_exec(exec_lines[0][len("Exec="):])
        self.assertEqual(argv, [str(wrapper.resolve()), str(LAUNCHER.resolve())])
        eq_dir = self.root / "venv=311" / "bin"
        eq_dir.mkdir(parents=True)
        eq_python = eq_dir / "python"
        os.symlink(sys.executable, eq_python)
        eq_env = make_env(self.root / "equal-env", PATCHCUE_PYTHON=str(eq_python))
        eq_install = run_launcher("--install-desktop", env=eq_env)
        self.assertEqual(state_of(eq_install), "desktop-conflict")
        self.assertNotEqual(eq_install.returncode, 0)
        self.assertIn("=", eq_install.stdout)
        self.assertFalse((Path(eq_env["XDG_DATA_HOME"]) / "applications" / "patchcue-news.desktop").exists())

    def test_ascii_locale_keeps_utf8_output_for_non_ascii_paths(self):
        env = make_env(self.root / "ascii-locale-env", LC_ALL="C", LANG="C", PYTHONUTF8="0",
                       PYTHONCOERCECLOCALE="0", PYTHONIOENCODING="ascii")
        self.addCleanup(self._cleanup_port, self.port, env, LAUNCHER)
        db_path = self.root / "caf\u00e9.sqlite3"
        started = self.launch("--port", self.port, "--news-db", str(db_path), "--timeout", "10",
                              "--no-open", env=env)
        self.assertEqual((started.returncode, state_of(started)), (0, "ready"), started.stdout + started.stderr)
        self.assertIn(f"database={db_path}", started.stdout)
        self.assertTrue(db_path.is_file())
        status_proc = self.launch("--port", self.port, "--status", env=env)
        self.assertEqual((status_proc.returncode, state_of(status_proc)), (0, "running"))
        self.assertIn(f"database={db_path}", status_proc.stdout)
        stopped = self.launch("--port", self.port, "--stop", env=env)
        self.assertEqual((stopped.returncode, state_of(stopped)), (0, "stopped"))

    def test_browser_open_is_bounded_and_explicit_on_failure(self):
        capture = self.root / "opened-url.txt"
        good_bin = self.root / "good-bin"
        good_bin.mkdir()
        write_script(good_bin / "xdg-open",
                     "#!/bin/sh\nprintf '%s' \"$1\" > " + shlex.quote(str(capture)) + "\n")
        env = dict(self.env, PATH=f"{good_bin}:/usr/bin:/bin")
        proc = self.launch("--port", self.port, "--timeout", "10", env=env)
        self.assertEqual((proc.returncode, state_of(proc)), (0, "ready"), proc.stdout + proc.stderr)
        self.assertEqual(capture.read_text(encoding="utf-8"), f"http://127.0.0.1:{self.port}/")

        pid_file = self.root / "hanging-opener.pid"
        slow_bin = self.root / "slow-bin"
        slow_bin.mkdir()
        write_script(slow_bin / "xdg-open",
                     "#!/bin/sh\n" + f"echo $$ > {shlex.quote(str(pid_file))}\n" + "exec sleep 20\n")
        self.addCleanup(kill_pid_file, pid_file)
        slow_port = free_port()
        self.addCleanup(self._cleanup_port, slow_port, self.env, LAUNCHER)
        slow_env = dict(self.env, PATH=f"{slow_bin}:/usr/bin:/bin")
        started = time.monotonic()
        proc = self.launch("--port", slow_port, "--timeout", "10", env=slow_env, timeout=20)
        elapsed = time.monotonic() - started
        self.assertEqual((proc.returncode, state_of(proc)), (0, "ready"), proc.stdout + proc.stderr)
        self.assertLess(elapsed, 8)
        self.assertTrue(pid_file.exists())

        bad_bin = self.root / "bad-bin"
        bad_bin.mkdir()
        write_script(bad_bin / "xdg-open", "#!/bin/sh\nexit 3\n")
        bad_env, bad_port = dict(self.env, PATH=str(bad_bin)), free_port()
        self.addCleanup(self._cleanup_port, bad_port, self.env, LAUNCHER)
        proc = self.launch("--port", bad_port, "--timeout", "10", env=bad_env, timeout=20)
        self.assertEqual(proc.returncode, 5, proc.stdout + proc.stderr)
        self.assertEqual(state_of(proc), "browser-failed")
        self.assertIn("service=running", proc.stdout)
        self.assertIn(f"url=http://127.0.0.1:{bad_port}/", proc.stdout)
        self.assertEqual(http_json(bad_port, "/api/health")[0], 200)
        status_proc = self.launch("--port", bad_port, "--status")
        self.assertEqual((status_proc.returncode, state_of(status_proc)), (0, "running"))
        bad_report = Path(bad_env["XDG_STATE_HOME"]) / "patchcue-news" / f"report-{bad_port}.json"
        self.assertTrue(bad_report.is_file())
        bad_data = json.loads(bad_report.read_text(encoding="utf-8"))
        self.assertEqual((bad_data["state"], bad_data["port"]), ("browser-failed", bad_port))
        self.assertEqual(bad_data["service"], "running")
        self.assertIn("Could not open a browser", bad_data["detail"])
        self.assertEqual(stat.S_IMODE(bad_report.stat().st_mode) & 0o077, 0)
        # --status running does not erase the last launch failure report.
        self.assertTrue(bad_report.is_file())

    def test_offline_archive_is_served_and_survives_restart(self):
        env = make_env(self.root / "offline-env")
        db_path = Path(env["XDG_DATA_HOME"]) / "PatchCue" / "news.sqlite3"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        now = int(time.time())
        story = {"id": "0123456789abcdef01234567", "title": "Synthetic offline archive story",
                 "summary": "Saved while the network was unavailable.", "at": now - 3600,
                 "url": "https://example.invalid/offline-archive", "source": "bbc",
                 "topics": ["culture"], "kind": "article"}
        room = Newsroom(db_path)
        room.write(
            prefs=dict(DEFAULTS, sources=["bbc"]),
            cache={"bbc": {"status": "error", "at": now, "retryAt": now + 3600,
                           "failures": 1, "stories": [story]}},
            saved={story["id"]: dict(story, savedAt=now, topic="culture", reason="search", coverage=[])},
            checked=time.strftime("%Y-%m-%d", time.localtime(now)),
            checked_sources=["bbc"], articles=[story],
        )
        offline_env = dict(env, http_proxy="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9",
                           HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9",
                           ALL_PROXY="http://127.0.0.1:9", no_proxy="", NO_PROXY="")
        offline_port = free_port()
        self.addCleanup(self._cleanup_port, offline_port, offline_env, LAUNCHER)
        started = self.launch("--port", offline_port, "--timeout", "10", "--no-open", env=offline_env)
        self.assertEqual((started.returncode, state_of(started)), (0, "ready"), started.stdout + started.stderr)
        status, issue = http_json(offline_port, "/api/issue")
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in issue["issue"]], [story["id"]])
        self.assertEqual([item["id"] for item in issue["saved"]], [story["id"]])
        self.assertEqual(issue["prefs"]["sources"], ["bbc"])
        self.assertEqual(issue["health"]["bbc"]["status"], "error")
        self.assertGreater(issue["health"]["bbc"]["retryAt"], now)
        self.assertEqual(http_text(offline_port, "/")[0], 200)
        status, search = http_post_json(offline_port, "/api/search", {"query": "offline archive"})
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in search["results"]], [story["id"]])
        stopped = self.launch("--port", offline_port, "--stop", env=offline_env)
        self.assertEqual((stopped.returncode, state_of(stopped)), (0, "stopped"))
        restarted = self.launch("--port", offline_port, "--timeout", "10", "--no-open", env=offline_env)
        self.assertEqual((restarted.returncode, state_of(restarted)), (0, "ready"))
        status, issue = http_json(offline_port, "/api/issue")
        self.assertEqual([item["id"] for item in issue["issue"]], [story["id"]])
        self.assertEqual([item["id"] for item in issue["saved"]], [story["id"]])
        self.assertTrue(db_path.is_file())


if __name__ == "__main__":
    unittest.main()

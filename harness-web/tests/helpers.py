"""Shared helpers for harness-web's tests: spawn the server and the fake backend, log in, ask.

Tests run against the real server.py in a subprocess (fresh state per test, no imports of the
server module in-process), so what is checked is what ships. Style follows the repo's other
tests: stdlib unittest, `python3 -m unittest discover -s tests` from harness-web/.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.parse import urljoin

TESTS = Path(__file__).resolve().parent
APP = TESTS.parent / "app"
FAKE_BACKEND = TESTS / "fake_backend.py"
FAKE_SSH = TESTS / "fake_ssh"
FAKE_RSYNC = TESTS / "fake_rsync"
FAKE_KEYTOOLS = TESTS / "fake_keytools"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Surfaces 3xx responses instead of following them (the login redirect is part of the API)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Env:
    """A temp HARNESS_DATA, a temp workspace root and the environment for one server."""

    def __init__(self, **extra):
        self.dir = tempfile.mkdtemp(prefix="aih-test-")
        self.data = os.path.join(self.dir, "data")
        self.ws = os.path.join(self.dir, "ws")
        os.makedirs(self.ws, exist_ok=True)
        self.env = dict(os.environ)
        self.env.update({
            "HARNESS_DATA": self.data,
            "HARNESS_WORKSPACE_ROOTS": self.ws,
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        for k, v in extra.items():
            self.env[k] = str(v)
        # No login by default; a test that passes HARNESS_PASSWORD gets the login instead.
        if "HARNESS_PASSWORD" not in self.env:
            self.env["HARNESS_AUTH"] = "off"

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class Server:
    """server.py in a subprocess, with a cookie-aware HTTP client attached."""

    def __init__(self, env, port=None, expect_exit=False):
        self.port = port or free_port()
        self.base = "http://127.0.0.1:%d" % self.port
        self.proc = subprocess.Popen([sys.executable, "server.py", "--port", str(self.port)],
                                     cwd=str(APP), env=env.env,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self._wait_up(expect_exit)
        self.cookies = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))
        self.noredirect = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies), _NoRedirect())

    def _wait_up(self, expect_exit=False):
        deadline = time.time() + 15
        while time.time() < deadline:
            if self.proc.poll() is not None:
                out = self.proc.stdout.read()
                raise RuntimeError("server exited (%d):\n%s" % (self.proc.returncode, out[-2000:]))
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("server did not start within 15 s")

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    # -- HTTP --
    def request(self, method, path, body=None, headers=None, raw=False, follow_redirects=True):
        """Returns (status, headers, body). body is parsed JSON unless raw or not JSON."""
        url = urljoin(self.base, path)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        opener = self.opener if follow_redirects else self.noredirect
        try:
            resp = opener.open(req, timeout=30)
        except urllib.error.HTTPError as e:
            resp = e
        data = resp.read()
        ctype = resp.headers.get("Content-Type", "")
        parsed = data
        if not raw and "json" in ctype:
            try:
                parsed = json.loads(data or b"null")
            except ValueError:
                pass
        return resp.status, resp.headers, parsed

    def get(self, path, **kw):
        status, _, body = self.request("GET", path, **kw)
        return status, body

    def post(self, path, body=None, **kw):
        status, _, body = self.request("POST", path, body=body if body is not None else {}, **kw)
        return status, body

    def delete(self, path, **kw):
        status, _, body = self.request("DELETE", path, **kw)
        return status, body

    def login(self, password):
        return self.post("/login", {"password": password})

    def stream(self, path, body):
        """POST and yield the SSE payload lines as they arrive (bytes lines).

        Closing the generator (or abandoning it) closes the connection, which is how a test
        simulates the browser pressing Stop.
        """
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        resp = self.opener.open(req, timeout=60)
        try:
            buf = b""
            for chunk in iter(lambda: resp.read(1), b""):   # read(1) on a buffered reader: fine for tests
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    yield line
        finally:
            resp.close()


class FakeBackend:
    """tests/fake_backend.py in a subprocess."""

    def __init__(self, vision=False, strata=False, model="fake-model", port=None):
        self.port = port or free_port()
        args = [sys.executable, str(FAKE_BACKEND), "--port", str(self.port), "--model", model]
        if vision:
            args.append("--vision")
        if strata:
            args.append("--strata")
        self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.time() + 10
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("fake backend exited: " + self.proc.stdout.read()[-500:])
            try:
                with urllib.request.urlopen("http://127.0.0.1:%d/health" % self.port, timeout=0.5) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.1)
        self.url = "http://127.0.0.1:%d" % self.port

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def control(self, **kw):
        req = urllib.request.Request(self.url + "/_control", data=json.dumps(kw).encode(),
                                     method="POST")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())


def fake_ssh_env(env, no_harness=False, host_no_commit=False):
    """Point the server's ssh (and the sync paths' rsync) at the fakes, with a command log."""
    log = env.path("ssh-log")
    state = env.path("ssh-state.json")
    env.env.update({
        "HARNESS_SSH": str(FAKE_SSH),
        "FAKE_SSH_LOG": log,
        "FAKE_SSH_STATE": state,
        "FAKE_SSH_OPS": str(APP / "ops.py"),
    })
    if no_harness:
        env.env["FAKE_SSH_NO_HARNESS"] = "1"
    if host_no_commit:
        env.env["FAKE_SSH_HOST_NO_COMMIT"] = "1"
    # remote.sync and _host_has_commit call plain `ssh`/`rsync`, and the fingerprint endpoint calls
    # ssh-keyscan/ssh-keygen: shadow them all on PATH.
    bin_dir = env.path("bin")
    os.makedirs(bin_dir, exist_ok=True)
    for name, target in (("ssh", FAKE_SSH), ("rsync", FAKE_RSYNC),
                         ("ssh-keyscan", FAKE_KEYTOOLS), ("ssh-keygen", FAKE_KEYTOOLS)):
        link = os.path.join(bin_dir, name)
        if not os.path.exists(link):
            os.symlink(str(target), link)
    env.env["PATH"] = bin_dir + os.pathsep + env.env.get("PATH", "")
    env.env["FAKE_RSYNC_LOG"] = log
    return log


def ssh_log(log):
    try:
        return Path(log).read_text().splitlines()
    except OSError:
        return []

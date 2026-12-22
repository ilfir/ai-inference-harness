"""harness-ui: local web app to control the inference backend.

    python3 harness-ui/server.py [--host ai@192.168.1.49] [--port 8765] [--no-browser]

Serves the UI on http://127.0.0.1:8765 (this machine only). Host operations run harness-ui/ops.py on the
inference machine over SSH (or locally without --host). Chat and benchmarks are proxied to the backend's
OpenAI-compatible API, whichever engine serves it: the harness's llama.cpp profiles (inference/profiles) or
Strata, prepared on the host by the ai-inference-strata trial (harness-ui/strata-profiles). Standard library
only, like the CLI.
"""

import argparse
import datetime
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

UI = Path(__file__).resolve().parent
REPO = UI.parent
sys.path.insert(0, str(REPO))

from harness import bench, remote  # noqa: E402

import codemode  # noqa: E402
import filetools  # noqa: E402
import images  # noqa: E402
import skills  # noqa: E402
import strata  # noqa: E402
import webtools  # noqa: E402
from chats import MAX_CHATS, ChatStore  # noqa: E402

STATIC = UI / "static"
SETTINGS_FILE = Path(os.environ.get("AIH_UI_SETTINGS") or UI / "settings.json")
CHATS = ChatStore(os.environ.get("AIH_UI_CHATS") or SETTINGS_FILE.parent / "chats.json")
IMAGES = images.ImageStore(CHATS.path.parent / "chat-images")   # files the chats' `images` ids point to
LAYOUT_FILE = SETTINGS_FILE.parent / "ui-layout.json"   # chat panel widths; the app's port changes each launch, so not localStorage
STRATA = strata.Store(UI / "strata-profiles", SETTINGS_FILE.parent / "strata-overrides.json")
DEFAULT_STRATA_HOME = "~/ai-inference-strata"
OPS = (UI / "ops.py").read_text()
MARK = "@@AIH_JSON@@"


class State:
    def __init__(self, host, remote_home):
        saved = {}
        if SETTINGS_FILE.exists():
            try:
                saved = json.loads(SETTINGS_FILE.read_text())
            except ValueError:
                pass
        self.host = host if host is not None else saved.get("host", "")
        self.remote_home = remote_home or saved.get("remote_home", "~/ai-harness")
        self.strata_home = saved.get("strata_home") or DEFAULT_STRATA_HOME
        try:
            self.search = webtools.clean_config(dict(saved.get("search") or {},
                                                     searxng_url=saved.get("searxng_url", "")))
        except (TypeError, ValueError):   # hand-edited settings: start with the defaults
            self.search = webtools.clean_config({})
        webtools.configure(self.search)
        self.lock = threading.Lock()
        self.synced = False
        self.bench_lock = threading.Lock()

    def save(self):
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        search = {k: v for k, v in self.search.items() if k != "searxng_url"}   # that one keeps its old place
        text = json.dumps({"host": self.host, "remote_home": self.remote_home, "strata_home": self.strata_home,
                           "searxng_url": self.search["searxng_url"], "search": search}, indent=2)
        with open(os.open(SETTINGS_FILE, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
            os.fchmod(f.fileno(), 0o600)   # holds the Tavily key; also tightens a file from an older version
            f.truncate(0)
            f.write(text)

    def config_view(self):
        return {"host": self.host, "remote_home": self.remote_home, "strata_home": self.strata_home,
                "http_host": self.http_host(), "search": self.search_view()}

    def search_view(self):
        view = {k: v for k, v in self.search.items() if k != "tavily_key"}   # the key never goes back to the page
        return dict(view, tavily_key_set=bool(self.search["tavily_key"]), sources=webtools.SOURCES,
                    chrome_found=bool(webtools.pagereader.browser()))

    def http_host(self):
        return remote.http_host(self.host) if self.host else "127.0.0.1"

    def ssh_base(self):
        # Reuse one SSH connection for the frequent status polls.
        return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ControlMaster=auto",
                "-o", "ControlPath=/tmp/aih-ui-%r@%h:%p", "-o", "ControlPersist=120", self.host]


STATE = None


class OpError(Exception):
    pass


def run_op(op, args=None, timeout=60):
    payload = json.dumps(args or {})
    env = None
    if STATE.host:
        home = STATE.remote_home
        home = home.replace("~", "$HOME", 1) if home.startswith("~") else home
        shome = STATE.strata_home
        shome = shome.replace("~", "$HOME", 1) if shome.startswith("~") else shome
        inner = 'cd "%s" && AIH_HOME="%s" AIH_STRATA_HOME="%s" /usr/bin/python3 - %s %s' % (
            home, home, shome, op, "'" + payload.replace("'", "'\\''") + "'")
        cmd = STATE.ssh_base() + [inner]
        cwd = None
    else:
        cmd = [sys.executable, "-", op, payload]
        cwd = str(REPO)
        env = dict(os.environ, AIH_STRATA_HOME=os.path.expanduser(STATE.strata_home))
    try:
        p = subprocess.run(cmd, input=OPS, capture_output=True, text=True, timeout=timeout, cwd=cwd, env=env)
    except subprocess.TimeoutExpired:
        raise OpError("%s timed out" % op)
    if MARK not in p.stdout:
        raise OpError((p.stderr or p.stdout or "no output").strip()[-600:])
    result = json.loads(p.stdout.split(MARK, 1)[1])
    if not result.get("ok"):
        raise OpError(result.get("error", "failed"))
    return result["data"]


def ensure_synced(force=False):
    """Copy inference/, harness/, client/ to the host once per UI session (and before starts)."""
    if STATE.host and (force or not STATE.synced):
        remote.sync(STATE.host, STATE.remote_home)
        STATE.synced = True


def backend_url():
    """(base url, profile, engine) of whatever is serving the API right now."""
    st = run_op("status")
    b = st.get("backend")
    if not b:
        raise OpError("backend is not running")
    return "http://%s:%d" % (STATE.http_host(), b["port"]), b["profile"], b.get("engine", "llama")


_key_cache = {}


def api_key_for(profile, engine="llama"):
    key = (engine, profile)
    if key not in _key_cache:
        _key_cache[key] = run_op("api_key", {"profile": profile, "engine": engine}).get("api_key", "")
    return _key_cache[key]


def is_strata(profile):
    return STRATA.has(profile)


def start_backend(body):
    """Start a profile of either engine (preflight inside unless force)."""
    name = body.get("profile", "")
    if is_strata(name):
        return run_op("strata_start", {"profile": name, "env": STRATA.env(name), "force": bool(body.get("force"))},
                      timeout=180)
    return run_op("start", body, timeout=120)


def run_tool(name, arguments, folder, inner=None):
    """Run one web or file tool call. Returns (json string for the model, parsed dict, one-line summary).
    inner: in code mode, the names of the tools an execute_code snippet may call."""
    if name in codemode.NAMES and inner:
        result = codemode.call(arguments, lambda n, a: run_tool(n, a, folder)[1], inner)
        parsed = json.loads(result)
        return result, parsed, codemode.summary(parsed)
    if name in filetools.NAMES:
        if not folder:
            result = json.dumps({"error": "this chat has no folder access"})
        else:
            result = filetools.call(name, arguments, folder)
        parsed = json.loads(result)
        return result, parsed, filetools.summary(name, parsed)
    if name in skills.NAMES:
        result = skills.call(name, arguments)
        parsed = json.loads(result)
        return result, parsed, skills.summary(name, parsed)
    result = webtools.call(name, arguments)
    parsed = json.loads(result)
    if "error" in parsed:
        summary = parsed["error"]
    elif name in ("web_search", "image_search"):
        summary = "%d results" % len(parsed.get("results", []))
        if parsed.get("source"):
            summary += " (%s)" % webtools.SOURCES[parsed["source"]]
    else:
        summary = parsed.get("title") or parsed.get("url", "")
        if parsed.get("read_with"):
            summary += " (%s)" % parsed["read_with"]
    return result, parsed, summary


def pick_folder(start=""):
    """Native folder dialog for the browser mode (the Mac app uses its own NSOpenPanel). macOS only."""
    if sys.platform != "darwin":
        raise OpError("the folder dialog is only available on macOS; type the path instead")
    script = 'POSIX path of (choose folder with prompt "Folder the chat may read")'
    if start:
        try:
            script = 'POSIX path of (choose folder with prompt "Folder the chat may read" default location POSIX file "%s")' % filetools.check(start)
        except ValueError:
            pass
    p = subprocess.run(["osascript", "-e", "tell application \"System Events\" to activate", "-e", script],
                       capture_output=True, text=True, timeout=600)
    if p.returncode != 0:
        if "-128" in p.stderr:  # user cancelled
            return {"path": ""}
        raise OpError(p.stderr.strip()[-300:] or "folder dialog failed")
    return {"path": filetools.check(p.stdout.strip())}


class Handler(BaseHTTPRequestHandler):
    server_version = "harness-ui"

    def log_message(self, fmt, *args):  # quiet
        pass

    # -- helpers --
    def _json(self, data, code=200):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _bytes(self, data, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=31536000, immutable")   # ids are content hashes
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def _guard(self):
        # Only same-origin browser requests may drive the host (blocks cross-site POSTs).
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            self._json({"error": "cross-origin request refused"}, 403)
            return False
        return True

    def _static(self, path):
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        f = (STATIC / rel).resolve()
        if STATIC not in f.parents or not f.is_file():
            self.send_error(404)
            return
        data = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(str(f))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _route(self, method):
        url = urlparse(self.path)
        path, query = url.path, parse_qs(url.query)
        if not path.startswith("/api/"):
            if method == "GET":
                return self._static(path)
            return self.send_error(404)
        if method != "GET" and not self._guard():
            return
        try:
            if path == "/api/config" and method == "GET":
                return self._json(STATE.config_view())
            if path == "/api/config" and method == "POST":
                b = self._body()
                STATE.host = b.get("host", STATE.host).strip()
                STATE.remote_home = b.get("remote_home", STATE.remote_home).strip() or "~/ai-harness"
                STATE.strata_home = b.get("strata_home", STATE.strata_home).strip() or DEFAULT_STRATA_HOME
                STATE.synced = False
                _key_cache.clear()
                STATE.save()
                return self._json(STATE.config_view())
            if path == "/api/search" and method == "POST":   # fields left out keep their value
                try:
                    STATE.search = webtools.clean_config(dict(STATE.search, **self._body()))
                except (TypeError, ValueError) as e:
                    return self._json({"error": str(e)}, 400)
                webtools.configure(STATE.search)
                STATE.save()
                return self._json(STATE.search_view())
            if path == "/api/search/test" and method == "POST":
                return self._json({"sources": webtools.test_sources()})
            if path == "/api/status":
                return self._json(run_op("status", timeout=20))
            if path == "/api/profiles" and method == "GET":
                ensure_synced()
                return self._json({"profiles": run_op("profiles")["profiles"] + STRATA.views()})
            if path.startswith("/api/profiles/"):
                name = path.rsplit("/", 1)[1]
                _key_cache.clear()
                if is_strata(name):
                    if method == "POST":
                        return self._json(STRATA.save(name, self._body()))
                    if method == "DELETE":
                        return self._json(STRATA.reset(name))
                if method == "POST":
                    return self._json(run_op("save_settings", {"profile": name, "values": self._body()}))
                if method == "DELETE":
                    return self._json(run_op("reset_settings", {"profile": name}))
            if path == "/api/preflight":
                ensure_synced()
                b = self._body()
                if is_strata(b.get("profile", "")):
                    return self._json(run_op("strata_preflight", {"profile": b["profile"], "env": STRATA.env(b["profile"])},
                                             timeout=120))
                return self._json(run_op("preflight", b, timeout=120))
            if path == "/api/start":
                ensure_synced(force=True)
                return self._json(start_backend(self._body()))
            if path == "/api/stop":
                return self._json(run_op("stop", timeout=150))
            if path == "/api/restart":
                b = self._body()
                ensure_synced(force=True)
                # Check before stopping: if the new profile cannot start, leave what is running alone.
                if not b.get("force"):
                    if is_strata(b.get("profile", "")):
                        pf = run_op("strata_preflight", {"profile": b["profile"], "env": STRATA.env(b["profile"])}, timeout=120)
                    else:
                        pf = run_op("preflight", b, timeout=120)
                    fails = [r for r in pf["results"] if r[0] == "FAIL"]
                    if fails and not all(r[1] == "free memory" for r in fails):
                        return self._json({"started": False, "preflight": pf["results"]})
                run_op("stop", timeout=150)
                return self._json(start_backend(b))
            if path == "/api/release":
                return self._json(run_op("release_llama"))
            if path == "/api/logs":
                args = {"lines": int(query.get("lines", ["200"])[0]), "which": query.get("which", ["auto"])[0]}
                if query.get("watchdog", ["0"])[0] == "1":
                    args["which"] = "watchdog"
                return self._json(run_op("logs", args))
            if path == "/api/agent":
                ensure_synced()
                return self._json(run_op("agent", self._body(), timeout=60))
            if path == "/api/bench":
                return self._bench(self._body())
            if path == "/api/chat":
                return self._chat(self._body())
            if path == "/api/layout":
                if method == "POST":
                    b = self._body()
                    out = {k: int(b[k]) for k in ("hist", "side") if isinstance(b.get(k), (int, float)) and 50 <= b[k] <= 2000}
                    LAYOUT_FILE.parent.mkdir(parents=True, exist_ok=True)
                    LAYOUT_FILE.write_text(json.dumps(out))
                    return self._json(out)
                try:
                    return self._json(json.loads(LAYOUT_FILE.read_text()))
                except (OSError, ValueError):
                    return self._json({})
            if path == "/api/skills" and method == "GET":
                return self._json({"skills": skills.listing()})
            if path == "/api/folder/check" and method == "POST":
                return self._json({"path": filetools.check(self._body().get("path", ""))})
            if path == "/api/folder/pick" and method == "POST":
                return self._json(pick_folder(self._body().get("path", "")))
            if path == "/api/images" and method == "POST":
                return self._json({"id": IMAGES.save(self._body().get("data", ""))})
            if path.startswith("/api/images/") and method == "GET":
                image_id = path.rsplit("/", 1)[1]
                try:
                    return self._bytes(IMAGES.path(image_id).read_bytes(), IMAGES.mime(image_id))
                except KeyError:
                    return self._json({"error": "image not found"}, 404)
            if path == "/api/chats" and method == "GET":
                return self._json({"chats": CHATS.list(), "max": MAX_CHATS})
            if path.startswith("/api/chats/"):
                chat_id = path.rsplit("/", 1)[1]
                try:
                    if method == "GET":
                        return self._json(CHATS.get(chat_id))
                    if method == "POST":
                        summary, pruned = CHATS.save(chat_id, self._body())
                        IMAGES.gc(CHATS.image_ids())
                        return self._json({"chat": summary, "pruned": pruned})
                    if method == "DELETE":
                        CHATS.delete(chat_id)
                        IMAGES.gc(CHATS.image_ids())
                        return self._json({"ok": True})
                except KeyError:
                    return self._json({"error": "chat not found"}, 404)
            return self._json({"error": "not found"}, 404)
        except OpError as e:
            return self._json({"error": str(e)}, 502)
        except (ValueError, KeyError) as e:
            return self._json({"error": "bad request: %s" % e}, 400)
        except subprocess.CalledProcessError as e:
            return self._json({"error": "command failed: %s" % e}, 502)

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_DELETE(self):
        self._route("DELETE")

    # -- backend proxies --
    def _bench(self, b):
        if not STATE.bench_lock.acquire(blocking=False):
            return self._json({"error": "a benchmark is already running"}, 409)
        try:
            url, profile, engine = backend_url()
            model, rows = bench.run(url, model=None, max_tokens=int(b.get("max_tokens", 256)),
                                    fill=int(b.get("fill", 0)), temperature=b.get("temperature"),
                                    runs=int(b.get("runs", 3)), api_key=api_key_for(profile, engine) or None,
                                    log=lambda *_: None)
            return self._json({"model": model, "profile": profile, "engine": engine, "fill": int(b.get("fill", 0)),
                               "rows": rows})
        except urllib.error.URLError as e:
            return self._json({"error": "backend request failed: %s" % e}, 502)
        finally:
            STATE.bench_lock.release()

    def _upstream(self, url, profile, body):
        req = urllib.request.Request(url + "/v1/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        key = api_key_for(*profile)
        if key:
            req.add_header("Authorization", "Bearer " + key)
        return urllib.request.urlopen(req, timeout=1800)

    def _sse(self, obj):
        self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
        self.wfile.flush()

    def _chat(self, body):
        url, name, engine = backend_url()
        profile = (name, engine)
        web = bool(body.pop("web", False))
        folder = body.pop("folder", "") or ""
        use_skills = bool(body.pop("skills", False)) and bool(skills.discover())
        code_mode = body.pop("code_mode", False)   # true: execute_code only; "hybrid": direct tools too
        code_mode = code_mode if codemode.available() else False
        if folder:
            folder = filetools.check(folder)   # ValueError -> 400 when the folder is gone
        scratch = bool(use_skills and not folder)
        if scratch:
            folder = str(filetools.TMP_ROOT)   # no folder picked: still let skills hand files to the model through /tmp
        try:
            max_rounds = int(body.pop("max_tool_rounds", 0) or 0)
        except (TypeError, ValueError):
            max_rounds = 0
        max_rounds = min(max(max_rounds, 0), self.MAX_TOOL_ROUNDS_CAP) or self.MAX_TOOL_ROUNDS
        body["stream"] = True
        body["messages"] = IMAGES.to_model(body.get("messages") or [])   # attached image ids -> image_url parts
        tools, hints = [], []
        if web:
            tools += webtools.TOOLS
            hints.append(webtools.SYSTEM_HINT.format(date=datetime.date.today().isoformat()))
        if folder:
            # No folder picked: /tmp is only for reading what a skill script wrote, so leave out the write tools
            # (otherwise the model saves the page or code the user asked for there and then repeats it in the reply).
            tools += [t for t in filetools.TOOLS if not scratch or t["function"]["name"] not in filetools.WRITE_NAMES]
            hints.append(filetools.SCRATCH_HINT if scratch else filetools.SYSTEM_HINT.format(folder=folder))
        if use_skills:
            tools += skills.TOOLS
            hints.append(skills.system_hint())
        self._inner_names = None
        if tools and code_mode:
            # Code mode: the tools become a JS API behind one execute_code tool.
            self._inner_names = {t["function"]["name"] for t in tools}
            hints.append(codemode.system_hint(tools, hybrid=code_mode == "hybrid"))
            tools = tools + codemode.TOOLS if code_mode == "hybrid" else codemode.TOOLS
        if tools:
            body["tools"] = tools
            hint = "\n\n".join(hints)
            msgs = body["messages"]
            if msgs and msgs[0].get("role") == "system":
                msgs[0] = dict(msgs[0], content=msgs[0]["content"] + "\n\n" + hint)
            else:
                msgs.insert(0, {"role": "system", "content": hint})
        try:
            upstream = self._upstream(url, profile, body)
        except urllib.error.HTTPError as e:
            return self._json({"error": "backend %d: %s" % (e.code, e.read()[:300].decode("utf-8", "replace"))}, 502)
        except urllib.error.URLError as e:
            return self._json({"error": "backend unreachable: %s" % e}, 502)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            if not tools:
                with upstream:
                    for line in upstream:
                        self.wfile.write(line)
                        if line.strip() == b"" or line.startswith(b"data:"):
                            self.wfile.flush()
                return
            self._tool_loop(url, profile, body, upstream, folder, max_rounds)
        except urllib.error.URLError as e:
            self._sse({"error": "backend request failed: %s" % e})
        except (BrokenPipeError, ConnectionResetError):
            pass  # browser stopped the generation; closing upstream cancels it on the server

    MAX_TOOL_ROUNDS = 16      # default; the client can send max_tool_rounds (clamped to 1..MAX_TOOL_ROUNDS_CAP)
    MAX_TOOL_ROUNDS_CAP = 64
    WARN_ROUNDS_LEFT = 2      # tell the model when this many rounds remain

    def _tool_loop(self, url, profile, body, upstream, folder="", max_rounds=None):
        """Stream rounds to the browser, running web and file tool calls between them, until the model answers."""
        max_rounds = max_rounds or self.MAX_TOOL_ROUNDS
        for round_no in range(max_rounds + 1):
            calls, content, reasoning, finish = {}, "", "", None
            with upstream:
                for line in upstream:
                    if not line.startswith(b"data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == b"[DONE]":
                        continue
                    chunk = json.loads(payload)
                    for ch in chunk.get("choices") or []:
                        d = ch.get("delta") or {}
                        content += d.get("content") or ""
                        reasoning += d.get("reasoning_content") or ""
                        for tc in d.get("tool_calls") or []:
                            c = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                            c["id"] = tc.get("id") or c["id"]
                            fn = tc.get("function") or {}
                            c["name"] += fn.get("name") or ""
                            c["arguments"] += fn.get("arguments") or ""
                        finish = ch.get("finish_reason") or finish
                    self._sse(chunk)
            if not calls:
                break
            if finish == "length":
                # Cut at max_tokens in the middle of a tool call: its arguments are incomplete, so do not run it.
                # The browser sees finish_reason "length" and tells the user.
                break
            if round_no == max_rounds:
                # Ignored the "no tools" request (or hit the cap some other way): nothing more to run.
                break
            ordered = [calls[i] for i in sorted(calls)]
            msg = {"role": "assistant", "content": content, "tool_calls": [
                {"id": c["id"] or "call_%d_%d" % (round_no, i), "type": "function",
                 "function": {"name": c["name"], "arguments": c["arguments"]}} for i, c in enumerate(ordered)]}
            if reasoning:
                msg["reasoning_content"] = reasoning
            body["messages"].append(msg)
            for call, tc in zip(ordered, msg["tool_calls"]):
                try:
                    args = json.loads(call["arguments"] or "{}")
                except ValueError:
                    args = {}
                self._sse({"tool_event": {"name": call["name"], "args": args, "status": "running"}})
                result, parsed, summary = run_tool(call["name"], call["arguments"], folder,
                                                   getattr(self, "_inner_names", None))
                self._sse({"tool_event": {"name": call["name"], "args": args, "status": "done",
                                          "ok": "error" not in parsed, "summary": summary}})
                body["messages"].append({"role": "tool", "tool_call_id": tc["id"], "content": result})
            left = max_rounds - (round_no + 1)
            if 0 < left == min(self.WARN_ROUNDS_LEFT, max_rounds - 1):
                # Early warning so the model finishes the job (for example saves the file) before tools are removed.
                body["messages"].append({"role": "user", "content": "Notice: you have %d tool-call rounds left. "
                    "Stop reading and searching. If the user asked you to save or write something, call write_file "
                    "now with the finished content, then give the final answer." % left})
            if left == 0:
                # Last round: remove the tools so the model must answer with what it has gathered.
                body.pop("tools", None)
                body.pop("tool_choice", None)
                body["messages"].append({"role": "user", "content": "You have reached the limit for tool calls. "
                    "Using what you found so far, write the final answer now. Do not call any tools; "
                    "say what you could not confirm."})
            upstream = self._upstream(url, profile, body)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def main():
    global STATE
    ap = argparse.ArgumentParser(description="harness-ui web app")
    ap.add_argument("--host", help="SSH target of the inference machine, e.g. ai@192.168.1.49 (default: saved)")
    ap.add_argument("--remote-home", help="harness home on the host (default ~/ai-harness)")
    ap.add_argument("--port", type=int, default=8765, help="0 picks a free port")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    STATE = State(args.host, args.remote_home)
    if args.host is not None:
        STATE.save()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = "http://127.0.0.1:%d" % srv.server_address[1]
    print("harness-ui on %s  (inference host: %s)" % (url, STATE.host or "this machine"), flush=True)
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

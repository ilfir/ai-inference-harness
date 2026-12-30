"""harness-web: the AI Harness UI as a network service (Docker edition of harness-ui/server.py).

    python3 server.py [--port 8765]

Serves the UI on 0.0.0.0:8765 behind a password login (auth.py). Two connection modes, set in
Settings → Connection:

  ssh  Host operations run app/ops.py on the inference machine over SSH, exactly like the Mac app. The
       host needs the synced harness/ package (the "Install or update harness on host" button does that;
       nothing syncs implicitly).
  api  Chat and benchmarks talk directly to an OpenAI-compatible backend (a base URL and optional key).
       Health, model and slot state come from /health, /v1/models, /slots, /metrics and /props where the
       backend serves them. Controls that need SSH (start/stop, profile settings, logs, watchdog) are
       refused with an explanation.

State (settings, chats, images, Strata overrides, layout, known_hosts) lives under /data (storage.py).
Standard library only, like the CLI.
"""

import argparse
import datetime
import json
import mimetypes
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))

import auth as auth_mod  # noqa: E402
import storage  # noqa: E402
import workspace  # noqa: E402
from harness import bench, remote  # noqa: E402

import codemode  # noqa: E402
import filetools  # noqa: E402
import images  # noqa: E402
import skills  # noqa: E402
import strata  # noqa: E402
import webtools  # noqa: E402
from chats import MAX_CHATS, ChatStore  # noqa: E402

STATIC = storage.STATIC
SETTINGS_FILE = storage.SETTINGS_FILE
CHATS = ChatStore(storage.CHATS_FILE)
IMAGES = images.ImageStore(storage.IMAGES_DIR)   # files the chats' `images` ids point to
LAYOUT_FILE = storage.LAYOUT_FILE
STRATA = strata.Store(storage.STRATA_PROFILES, storage.STRATA_OVERRIDES)
DEFAULT_STRATA_HOME = "~/ai-inference-strata"
OPS = (APP / "ops.py").read_text()
MARK = "@@AIH_JSON@@"
MASK = strata.MASK
SSH_BIN = os.environ.get("HARNESS_SSH", "ssh")   # tests point this at a fake ssh
MAX_BODY = 1_000_000                             # default request body cap
MAX_BODY_CHAT = 8_000_000                        # a long chat history plus system prompt
MAX_BODY_IMAGES = 20_000_000                     # a 12 MB image as a base64 data URL
_NO_HARNESS_HINTS = ("No such file", "No module named", "can't open file", "cannot open file")


class State:
    def __init__(self):
        saved = {}
        if SETTINGS_FILE.exists():
            try:
                saved = json.loads(SETTINGS_FILE.read_text())
            except ValueError:
                pass

        def field(saved_key, env_key, default=""):
            """Saved value wins; environment variables only seed a field nobody saved yet."""
            v = saved.get(saved_key)
            if v not in (None, ""):
                return v
            return os.environ.get(env_key, default) or default

        self.mode = field("mode", "HARNESS_MODE", "ssh")
        if self.mode not in ("ssh", "api"):
            self.mode = "ssh"
        self.host = str(field("host", "HARNESS_SSH_HOST", "")).strip()
        self.remote_home = str(field("remote_home", "HARNESS_REMOTE_HOME", "~/ai-harness")).strip() or "~/ai-harness"
        self.strata_home = str(field("strata_home", "HARNESS_STRATA_HOME", DEFAULT_STRATA_HOME)).strip() or DEFAULT_STRATA_HOME
        self.api_url = str(field("api_url", "HARNESS_API_URL", "")).strip().rstrip("/")
        self.api_key = str(field("api_key", "HARNESS_API_KEY", ""))   # mode 600 on disk; never sent to the page
        self.api_vision = saved.get("api_vision")   # None = auto-detect from /props, else the user's setting
        try:
            self.search = webtools.clean_config(dict(saved.get("search") or {},
                                                     searxng_url=saved.get("searxng_url", "")))
        except (TypeError, ValueError):   # hand-edited settings: start with the defaults
            self.search = webtools.clean_config({})
        webtools.configure(self.search)
        self.auth = auth_mod.Auth()
        self.lock = threading.Lock()
        self.bench_lock = threading.Lock()

    def save(self):
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        search = {k: v for k, v in self.search.items() if k != "searxng_url"}   # that one keeps its old place
        text = json.dumps({"mode": self.mode, "host": self.host, "remote_home": self.remote_home,
                           "strata_home": self.strata_home, "api_url": self.api_url, "api_key": self.api_key,
                           "api_vision": self.api_vision,
                           "searxng_url": self.search["searxng_url"], "search": search}, indent=2)
        with open(os.open(SETTINGS_FILE, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
            os.fchmod(f.fileno(), 0o600)   # holds the API keys; also tightens a file from an older version
            f.truncate(0)
            f.write(text)

    def config_view(self):
        commit = ""
        try:
            commit = (APP / "BUILD_COMMIT").read_text().strip()
        except OSError:
            pass
        return {"mode": self.mode, "host": self.host, "remote_home": self.remote_home,
                "strata_home": self.strata_home, "http_host": self.http_host(),
                "api_url": self.api_url, "api_key_set": bool(self.api_key), "api_vision": self.api_vision,
                "search": self.search_view(), "workspace_roots": [str(r) for r in workspace.roots()],
                "build_commit": commit}

    def search_view(self):
        view = {k: v for k, v in self.search.items() if k != "tavily_key"}   # the key never goes back to the page
        return dict(view, tavily_key_set=bool(self.search["tavily_key"]), sources=webtools.SOURCES,
                    chrome_found=bool(webtools.pagereader.browser()))

    def http_host(self):
        return remote.http_host(self.host) if self.host else ""

    def ssh_base(self):
        # Reuse one SSH connection for the frequent status polls. known_hosts and StrictHostKeyChecking
        # come from /data (accept a new host key once, refuse a changed one); the key copy from the
        # entrypoint is used when present.
        cmd = [SSH_BIN, "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
               "-o", "UserKnownHostsFile=" + str(storage.KNOWN_HOSTS),
               "-o", "StrictHostKeyChecking=accept-new",
               "-o", "ControlMaster=auto", "-o", "ControlPath=/tmp/aih-web-%r@%h:%p",
               "-o", "ControlPersist=120"]
        if storage.SSH_KEY.exists():
            cmd += ["-i", str(storage.SSH_KEY)]
        return cmd + [self.host]


STATE = None


class OpError(Exception):
    pass


def run_op(op, args=None, timeout=60):
    """Run one op on the inference host over SSH (ssh mode only)."""
    if not STATE.host:
        raise OpError("no SSH host is configured; set it in Settings → Connection")
    payload = json.dumps(args or {})
    home = STATE.remote_home
    home = home.replace("~", "$HOME", 1) if home.startswith("~") else home
    shome = STATE.strata_home
    shome = shome.replace("~", "$HOME", 1) if shome.startswith("~") else shome
    inner = 'cd "%s" && AIH_HOME="%s" AIH_STRATA_HOME="%s" /usr/bin/python3 - %s %s' % (
        home, home, shome, op, "'" + payload.replace("'", "'\\''") + "'")
    cmd = STATE.ssh_base() + [inner]
    try:
        p = subprocess.run(cmd, input=OPS, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise OpError("%s timed out" % op)
    except OSError as e:
        raise OpError("ssh failed to start: %s" % e)
    if MARK not in p.stdout:
        raise OpError((p.stderr or p.stdout or "no output").strip()[-600:])
    result = json.loads(p.stdout.split(MARK, 1)[1])
    if not result.get("ok"):
        raise OpError(result.get("error", "failed"))
    return result["data"]


def backend_url():
    """(base url, profile, engine) of whatever is serving the API right now."""
    if STATE.mode == "api":
        if not STATE.api_url:
            raise OpError("no API base URL is configured; set it in Settings → Connection")
        model = ""
        try:
            m = _http_json(STATE.api_url + "/v1/models", timeout=5)
            model = ((m.get("data") or [{}])[0] or {}).get("id") or ""
        except Exception:
            pass
        return STATE.api_url, model or "api", "api"
    st = run_op("status")
    b = st.get("backend")
    if not b:
        raise OpError("backend is not running")
    return "http://%s:%d" % (STATE.http_host(), b["port"]), b["profile"], b.get("engine", "llama")


_key_cache = {}


def api_key_for(profile, engine="llama"):
    if STATE.mode == "api":
        return STATE.api_key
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


# ---------------------------------------------------------------- API-only mode: status from the backend itself
def _http_json(url, timeout=3, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    if STATE and STATE.mode == "api" and STATE.api_key:
        req.add_header("Authorization", "Bearer " + STATE.api_key)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"null")


def _prometheus_value(text, name):
    m = re.search(re.escape(name) + r"(?:\{[^}\n]*\})?\s+([\d.eE+-]+)", text)
    return float(m.group(1)) if m else None


def _api_stats():
    """Best-effort since-start totals: JSON /metrics (Strata shape) or llama.cpp's Prometheus text."""
    try:
        raw = urllib.request.urlopen(urllib.request.Request(STATE.api_url + "/metrics"), timeout=3).read().decode("utf-8", "replace")
    except Exception:
        return None
    raw = raw.lstrip()
    if raw.startswith("{"):
        try:
            m = json.loads(raw)
        except ValueError:
            return None
        totals = m.get("totals") or {}
        out_tok, dec_ms = totals.get("output_tokens") or 0, totals.get("decode_ms") or 0
        offered, accepted = totals.get("drafts_offered") or 0, totals.get("drafts_accepted") or 0
        return {"requests": totals.get("requests"), "generated": out_tok,
                "decode_tps": out_tok / dec_ms * 1000 if dec_ms else None,
                "accept": accepted / offered if offered else None, "last": {}}
    n, secs = _prometheus_value(raw, "llama:predicted_n"), _prometheus_value(raw, "llama:predicted_seconds")
    pn, ps = _prometheus_value(raw, "llama:prompt_n"), _prometheus_value(raw, "llama:prompt_seconds")
    if not n or not secs:
        return None
    return {"requests": None, "generated": int(n),
            "decode_tps": n / secs if secs else None, "accept": None,
            "last": {"prompt_tokens": int(pn) if pn else None,
                     "prefill_tps": pn / ps if pn and ps else None}}


def _reported_vision(props, models):
    """True/False when the backend says whether the model reads images, None when it doesn't say.
    llama.cpp puts it in /props under modalities; Strata as a top-level flag; /v1/models is the fallback."""
    props = props if isinstance(props, dict) else {}
    modalities = props.get("modalities")
    for v in (props.get("vision"), modalities.get("vision") if isinstance(modalities, dict) else None):
        if isinstance(v, bool):
            return v
    data = models.get("data") if isinstance(models, dict) else None
    first = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
    arch = first.get("architecture")
    inputs = arch.get("input_modalities") if isinstance(arch, dict) else None
    return "image" in inputs if isinstance(inputs, list) else None


def _reported_ctx(props):
    """Context size: top-level in Strata's /props, under default_generation_settings in llama.cpp's."""
    props = props if isinstance(props, dict) else {}
    gen = props.get("default_generation_settings")
    return props.get("n_ctx") or (gen.get("n_ctx") if isinstance(gen, dict) else None)


def api_status():
    """The dashboard's status view, assembled from what an OpenAI-compatible backend exposes."""
    base = STATE.api_url
    out = {"time": time.time(), "backend": None, "desired": {}, "memory": None, "watchdog": None,
           "build": None, "api_mode": True}
    if not base:
        return out
    health = models = slots = props = None
    try:
        health = _http_json(base + "/health", timeout=3)
    except Exception:
        pass
    try:
        models = _http_json(base + "/v1/models", timeout=3)
    except Exception:
        pass
    try:
        slots = _http_json(base + "/slots", timeout=3) or []
    except Exception:
        slots = []
    try:
        props = _http_json(base + "/props", timeout=3) or {}
    except Exception:
        props = {}
    if health is None and models is None:
        return out   # nothing answering: shown as unreachable
    loaded = None
    if isinstance(health, dict):
        if "status" in health:
            loaded = health.get("status") == "ok"
        elif "loaded" in health:
            loaded = bool(health.get("loaded"))
    vision = _reported_vision(props, models)
    if vision is None and isinstance(STATE.api_vision, bool):
        vision = STATE.api_vision
    port = urlparse(base).port or (443 if base.startswith("https") else 80)
    out["backend"] = {
        "engine": "api", "profile": ((models.get("data") or [{}])[0] or {}).get("id") or "api",
        "port": port, "health": "ok" if (loaded or models) else "loading",
        "busy_slots": sum(1 for x in slots if isinstance(x, dict) and x.get("is_processing")),
        "slots": len(slots) if isinstance(slots, list) else 0,
        "flags": {"vision": bool(vision), "ctx": _reported_ctx(props), "auth": bool(STATE.api_key)},
        "stats": _api_stats(), "settings_changed": False, "version": (props or {}).get("version"),
    }
    return out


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


# Served without a session, so the login page can show its icon. Exact paths only.
PUBLIC_ICONS = ("/favicon.png", "/apple-touch-icon.png")


class Handler(BaseHTTPRequestHandler):
    server_version = "harness-web"
    # HTTP/1.0 like the Mac app: every response ends with the connection closing, which is what the
    # chat's SSE stream wants (no chunked encoding, no half-open responses behind a proxy).

    def log_message(self, fmt, *args):  # to stdout, like everything else in the container
        sys.stdout.write("%s %s\n" % (self.client_address[0], fmt % args))
        sys.stdout.flush()

    # -- helpers --
    def _json(self, data, code=200, headers=None):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _bytes(self, data, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=31536000, immutable")   # ids are content hashes
        self.end_headers()
        self.wfile.write(data)

    def _body(self, limit=MAX_BODY):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise BodyTooLarge("request body is larger than %d bytes" % limit)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def _guard(self):
        # Only same-origin browser requests may drive the server (blocks cross-site POSTs).
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            self._json({"error": "cross-origin request refused"}, 403)
            return False
        return True

    def _token(self):
        return auth_mod.cookie_token(self.headers)

    def _authed(self):
        return STATE.auth.valid(self._token())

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

    # -- routing --
    def _route(self, method):
        url = urlparse(self.path)
        path, query = url.path, parse_qs(url.query)

        # Without a session: the login page, its page itself and the container health check answer;
        # everything else (API and static files included) is refused. With HARNESS_AUTH=off there is
        # no session to check and everything is open (the operator's explicit choice).
        if STATE.auth.enabled and not self._authed():
            if method == "GET" and path in ("/login", "/login.html"):
                return self._static("login.html")
            if method == "GET" and path in PUBLIC_ICONS:   # the login page's tab icon
                return self._static(path)
            if method == "GET" and path == "/healthz":
                return self._json({"ok": True})
            if method == "POST" and path == "/login":
                if not self._guard():
                    return
                return self._login()
            if path.startswith("/api/"):
                return self._json({"error": "not signed in"}, 401)
            if method == "GET":
                self.send_response(302)
                self.send_header("Location", "/login")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return self._json({"error": "not signed in"}, 401)

        if method == "POST" and path == "/logout":
            STATE.auth.logout(self._token())
            self._json({"ok": True}, headers={"Set-Cookie": STATE.auth.clear_cookie()})
            return
        if method != "GET" and not self._guard():
            return
        if path.startswith("/api/"):
            try:
                return self._api(method, path, query)
            except BodyTooLarge as e:
                return self._json({"error": str(e)}, 413)
            except OpError as e:
                msg = str(e)
                payload = {"error": msg}
                if any(h in msg for h in _NO_HARNESS_HINTS):
                    payload["no_harness"] = True   # the UI offers "Install or update harness on host"
                    return self._json(payload, 502)
                # ops.py reports a failed op as "TypeError: ..." / "ValueError: ...". A ValueError is
                # invalid input (a bad setting value), so it is a 400 like the in-process Strata path;
                # anything else is a host-side failure and a 502.
                if msg.startswith("ValueError:"):
                    return self._json(payload, 400)
                return self._json(payload, 502)
            except (ValueError, KeyError) as e:
                return self._json({"error": "bad request: %s" % e}, 400)
            except subprocess.CalledProcessError as e:
                return self._json({"error": "command failed: %s" % e}, 502)
        if method == "GET":
            if path == "/healthz":
                return self._json({"ok": True})
            if path in ("/login", "/login.html"):
                self.send_response(302)
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return self._static(path)
        return self.send_error(404)

    def _login(self):
        ip = self.client_address[0]
        try:
            body = self._body()
        except BodyTooLarge:
            return self._json({"error": "bad request"}, 400)
        token, wait = STATE.auth.login(ip, body.get("password"))
        if wait:
            return self._json({"error": "too many failed attempts; try again in %d minutes" % (wait // 60 + 1)}, 429)
        if not token:
            return self._json({"error": "wrong password"}, 401)
        secure = auth_mod.is_secure_request(self.headers)
        self._json({"ok": True}, headers={"Set-Cookie": STATE.auth.cookie_value(token, secure)})

    def _api(self, method, path, query):
        if path == "/api/config" and method == "GET":
            return self._json(STATE.config_view())
        if path == "/api/config" and method == "POST":
            b = self._body()
            mode = str(b.get("mode") or STATE.mode).strip()
            if mode not in ("ssh", "api"):
                raise ValueError("mode must be ssh or api")
            host = str(b.get("host", STATE.host)).strip()
            api_url = str(b.get("api_url", STATE.api_url)).strip().rstrip("/")
            if mode == "ssh" and not host:
                raise ValueError("set the SSH host (user@host) for SSH mode")
            if mode == "api":
                if not api_url or not re.match(r"^https?://[^\s/?#]+", api_url):
                    raise ValueError("set the API base URL, e.g. http://192.168.1.49:8080")
            if "api_key" in b:
                v = str(b["api_key"])
                if v != MASK:
                    STATE.api_key = v.strip()
            if "api_vision" in b:
                STATE.api_vision = b["api_vision"] if isinstance(b["api_vision"], bool) else None
            STATE.mode = mode
            STATE.host = host
            STATE.remote_home = str(b.get("remote_home", STATE.remote_home)).strip() or "~/ai-harness"
            STATE.strata_home = str(b.get("strata_home", STATE.strata_home)).strip() or DEFAULT_STRATA_HOME
            STATE.api_url = api_url
            _key_cache.clear()
            STATE.save()
            return self._json(STATE.config_view())
        if path == "/api/fingerprint" and method == "POST":
            return self._json(self._fingerprint())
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
            if STATE.mode == "api":
                return self._json(api_status())
            return self._json(run_op("status", timeout=20))
        if path == "/api/profiles" and method == "GET":
            if STATE.mode == "api":
                return self._json({"profiles": [], "api_mode": True})
            return self._json({"profiles": run_op("profiles")["profiles"] + STRATA.views()})
        if path.startswith("/api/profiles/"):
            if STATE.mode == "api":
                return self._json({"error": "profile settings need SSH mode; this server talks to the API "
                                            "directly and has no profiles to edit"}, 409)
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
        if path == "/api/install" and method == "POST":
            # The only code path that copies anything to the host, and only when the user asks for it.
            if STATE.mode != "ssh":
                return self._json({"error": "installing the harness needs SSH mode"}, 409)
            if not STATE.host:
                raise ValueError("set the SSH host first")
            remote.sync(STATE.host, STATE.remote_home)
            return self._json({"ok": True})
        if path == "/api/preflight":
            if STATE.mode == "api":
                return self._json({"error": SSH_ONLY}, 409)
            b = self._body()
            if is_strata(b.get("profile", "")):
                return self._json(run_op("strata_preflight", {"profile": b["profile"], "env": STRATA.env(b["profile"])},
                                         timeout=120))
            return self._json(run_op("preflight", b, timeout=120))
        if path == "/api/start":
            if STATE.mode == "api":
                return self._json({"error": SSH_ONLY}, 409)
            return self._json(start_backend(self._body()))
        if path == "/api/stop":
            if STATE.mode == "api":
                return self._json({"error": SSH_ONLY}, 409)
            return self._json(run_op("stop", timeout=150))
        if path == "/api/restart":
            if STATE.mode == "api":
                return self._json({"error": SSH_ONLY}, 409)
            b = self._body()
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
            if STATE.mode == "api":
                return self._json({"error": SSH_ONLY}, 409)
            return self._json(run_op("release_llama"))
        if path == "/api/logs":
            if STATE.mode == "api":
                return self._json({"error": SSH_ONLY}, 409)
            args = {"lines": int(query.get("lines", ["200"])[0]), "which": query.get("which", ["auto"])[0]}
            if query.get("watchdog", ["0"])[0] == "1":
                args["which"] = "watchdog"
            return self._json(run_op("logs", args))
        if path == "/api/agent":
            if STATE.mode == "api":
                return self._json({"error": SSH_ONLY}, 409)
            return self._json(run_op("agent", self._body(), timeout=60))
        if path == "/api/bench":
            return self._bench(self._body())
        if path == "/api/chat":
            return self._chat(self._body(MAX_BODY_CHAT))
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
            found = skills.listing()
            note = ""
            if not found:
                note = ("No skills found. Mount a folder of skills at /skills (read-only) or set "
                        "HARNESS_SKILLS_DIRS to colon-separated folders.")
            return self._json({"skills": found, "note": note})
        if path == "/api/folder/roots" and method == "GET":
            return self._json({"roots": [str(r) for r in workspace.roots()]})
        if path == "/api/folder/browse" and method == "POST":
            return self._json(workspace.browse(self._body().get("path", "")))
        if path == "/api/folder/check" and method == "POST":
            return self._json({"path": workspace.check(self._body().get("path", ""))})
        if path == "/api/images" and method == "POST":
            return self._json({"id": IMAGES.save(self._body(MAX_BODY_IMAGES).get("data", ""))})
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
                    summary, pruned = CHATS.save(chat_id, self._body(MAX_BODY_CHAT))
                    IMAGES.gc(CHATS.image_ids())
                    return self._json({"chat": summary, "pruned": pruned})
                if method == "DELETE":
                    CHATS.delete(chat_id)
                    IMAGES.gc(CHATS.image_ids())
                    return self._json({"ok": True})
            except KeyError:
                return self._json({"error": "chat not found"}, 404)
        return self._json({"error": "not found"}, 404)

    def _fingerprint(self):
        """The SSH host key fingerprints of the configured host, for the connection settings."""
        if STATE.mode != "ssh" or not STATE.host:
            raise ValueError("no SSH host is configured")
        try:
            scan = subprocess.run(["ssh-keyscan", "-t", "ed25519,ecdsa,rsa", "-f", os.devnull,
                                   "-T", "8", STATE.http_host()],
                                  capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            raise OpError("ssh-keyscan failed or the host did not answer")
        if not scan.stdout.strip():
            raise OpError((scan.stderr or "the host did not answer ssh-keyscan").strip()[-300:])
        fp = subprocess.run(["ssh-keygen", "-lf", "-"], input=scan.stdout, capture_output=True, text=True, timeout=10)
        lines = [l for l in fp.stdout.splitlines() if l.strip()]
        return {"host": STATE.host, "fingerprints": lines,
                "note": "If this changes after you have connected before, ssh refuses the connection "
                        "(a changed host key). Check it before accepting a new one."}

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
            folder = workspace.check(folder)   # ValueError -> 400 when the folder is gone or out of bounds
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
        self.send_header("X-Accel-Buffering", "no")   # reverse proxies must not buffer the stream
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


class BodyTooLarge(Exception):
    pass


SSH_ONLY = ("This control needs SSH mode (Settings → Connection): this server is set to talk to the "
            "backend's API directly, so it cannot start, stop or inspect the backend process.")


def main():
    global STATE
    ap = argparse.ArgumentParser(description="harness-web (AI Harness UI as a network service)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("HARNESS_PORT") or 8765),
                    help="port to listen on (default 8765)")
    args = ap.parse_args()
    storage.ensure_dirs()
    STATE = State()
    skills.configure(storage.SKILLS_HOME)
    srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    srv.daemon_threads = True
    url = "http://0.0.0.0:%d" % srv.server_address[1]
    print("harness-web on %s  (mode: %s, %s)" % (url, STATE.mode,
          ("host " + STATE.host) if STATE.mode == "ssh" else ("API " + STATE.api_url)), flush=True)

    def stop(*_):
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()

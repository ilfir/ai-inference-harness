"""Renders a web page in a headless Chromium, for pages a plain download cannot read (JavaScript).

The browser runs headless with a throwaway profile, so no sign-ins or cookies are used, and says what it is
(HeadlessChrome). All of its traffic goes through a small proxy in this process that refuses private, loopback and
link-local addresses: a page's scripts must not reach the local network, just like fetch_url.

The browser is found through HARNESS_BROWSER (a path), then on PATH (chromium, chromium-browser,
google-chrome), then in the macOS application folders (for local runs on a Mac).
"""

import ipaddress
import os
import re
import select
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

BROWSERS = ["Google Chrome.app/Contents/MacOS/Google Chrome", "Chromium.app/Contents/MacOS/Chromium",
            "Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
ON_PATH = ["chromium", "chromium-browser", "google-chrome", "google-chrome-stable"]
TIMEOUT = 25          # seconds for one page
SCRIPT_MS = 10_000    # how much (virtual) time a page's scripts get before the text is taken
LIMIT = 5_000_000     # characters of HTML
_slots = threading.BoundedSemaphore(2)   # each browser takes several hundred MB


def browser():
    """Path of an installed browser, or None."""
    exe = os.environ.get("HARNESS_BROWSER", "").strip()
    if exe:
        return exe if os.access(exe, os.X_OK) else None
    for name in ON_PATH:
        p = shutil.which(name)
        if p:
            return p
    for apps in (Path("/Applications"), Path.home() / "Applications"):   # macOS dev machines
        for b in BROWSERS:
            if os.access(apps / b, os.X_OK):
                return str(apps / b)
    return None


def public_addresses(host, port=None):
    """The host's (family, sockaddr) list, or [] if any of its addresses is not on the public internet."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise ValueError("cannot resolve %s" % host)
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast or ip.is_reserved:   # is_global also excludes 100.64/10 (Tailscale)
            return []
    return [(i[0], i[4]) for i in infos]


def _connect(host, port):
    addresses = public_addresses(host, port)   # connect to what was checked: a second lookup could differ
    if not addresses:
        raise ValueError("private or local address")
    for n, (family, addr) in enumerate(addresses):
        s = socket.socket(family, socket.SOCK_STREAM)
        s.settimeout(8)
        try:
            s.connect(addr)
            return s
        except OSError:
            s.close()
            if n == len(addresses) - 1:
                raise


# fetch_url uses this too: every HTTP hop (including redirects) connects to a checked address.
public_connect = _connect


class _Guard(socketserver.StreamRequestHandler):
    """HTTP proxy: CONNECT tunnels and plain http requests, to public addresses only."""

    timeout = 15
    rbufsize = 0   # nothing of the request body may stay in a buffer when relaying starts

    def handle(self):
        try:
            request, headers = self.rfile.readline(65536), []
            while True:
                line = self.rfile.readline(65536)
                if line in (b"\r\n", b"\n", b""):
                    break
                headers.append(line)
            method, target, version = request.decode("latin-1").split()
            u = urllib.parse.urlsplit("//" + target if method == "CONNECT" else target)
            if method != "CONNECT" and u.scheme != "http":
                raise ValueError("unsupported request")
            up = _connect(u.hostname or "", u.port or (443 if method == "CONNECT" else 80))
        except (OSError, ValueError):
            try:
                self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            return
        with up:
            try:
                if method == "CONNECT":
                    self.wfile.write(b"HTTP/1.1 200 OK\r\n\r\n")
                else:
                    path = urllib.parse.urlunsplit(("", "", u.path or "/", u.query, ""))
                    keep = [h for h in headers if not h.lower().startswith((b"connection:", b"proxy-"))]
                    up.sendall(("%s %s %s\r\n" % (method, path, version)).encode("latin-1") + b"".join(keep)
                               + b"Connection: close\r\n\r\n")
                self._relay(up)
            except OSError:
                pass

    def _relay(self, up):
        pair = {self.connection: up, up: self.connection}
        while True:
            ready, _, _ = select.select(list(pair), [], [], 30)
            if not ready:
                return
            for s in ready:
                data = s.recv(65536)
                if not data:
                    return
                pair[s].sendall(data)


class _Proxy(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False


def _stop(p):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(p.pid, sig)   # Chrome's helpers are in the same process group
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.3)


def render(url, timeout=TIMEOUT):
    """HTML of the page after its scripts ran. Raises ValueError with a reason if it could not be read."""
    exe = browser()
    if not exe:
        raise ValueError("no browser found (install Chromium, or set HARNESS_BROWSER to its path)")
    with _slots, _Proxy(("127.0.0.1", 0), _Guard) as proxy:
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        profile = tempfile.mkdtemp(prefix="aih-chrome-")
        args = [exe, "--headless=new", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
                "--disable-background-networking", "--disable-breakpad", "--disable-crash-reporter", "--disable-sync",
                "--disable-gpu", "--mute-audio",
                "--disable-dev-shm-usage",   # containers ship a small /dev/shm; keep temp files in /tmp instead
                "--blink-settings=imagesEnabled=false", "--user-data-dir=" + profile,
                "--proxy-server=http://127.0.0.1:%d" % proxy.server_address[1],
                "--proxy-bypass-list=<-loopback>",   # loopback goes to the proxy too, which refuses it
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--virtual-time-budget=%d" % SCRIPT_MS, "--timeout=%d" % ((timeout - 5) * 1000),
                "--dump-dom"]
        if sys.platform == "darwin":
            args.append("--use-mock-keychain")
        if os.environ.get("HARNESS_CHROMIUM_NO_SANDBOX") == "1":
            args.append("--no-sandbox")
        p = subprocess.Popen(args + [url],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        try:
            out = p.communicate(timeout=timeout)[0]
        except subprocess.TimeoutExpired:
            raise ValueError("the browser timed out after %d seconds" % timeout)
        finally:
            _stop(p)
            p.stdout.close()
            p.wait()
            proxy.shutdown()
            shutil.rmtree(profile, ignore_errors=True)
    page = out.decode("utf-8", "replace")[:LIMIT]
    m = re.search(r'id="main-frame-error"', page)
    if m or not page.strip():
        code = re.search(r"\bERR_[A-Z_]+", page)
        raise ValueError("the browser could not open the page" + (" (%s)" % code.group(0) if code else ""))
    return page

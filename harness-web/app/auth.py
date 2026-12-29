"""Password login for harness-web.

The Mac app only listens on localhost and needs no login; this server is reachable over the network, can stop
the inference backend, read and write mounted files and run skill scripts, so every route except the login page
and /healthz needs a session.

The password comes from HARNESS_PASSWORD or HARNESS_PASSWORD_FILE (the file's contents, stripped). The server
refuses to start without one unless HARNESS_AUTH=off is set explicitly. Sessions are random tokens kept in
memory (a restart means logging in again); logins are rate-limited per client address and compared in constant
time. The cookie is HttpOnly, SameSite=Strict and Secure when the request arrived over HTTPS (behind a reverse
proxy that sets X-Forwarded-Proto).
"""

import hmac
import os
import secrets
import threading
import time
from pathlib import Path

COOKIE = "aih_session"
SESSION_T = 7 * 24 * 3600        # a session lasts a week; log in again after that
MAX_ATTEMPTS = 10                # failed logins per client address...
WINDOW = 15 * 60                 # ...within this many seconds...
LOCKOUT = 15 * 60                # ...then this address waits this long.


def password_from_env():
    """The configured password, or None when login is disabled or nothing is configured."""
    if os.environ.get("HARNESS_AUTH", "").strip().lower() == "off":
        return None
    pw = os.environ.get("HARNESS_PASSWORD")
    if not pw:
        f = os.environ.get("HARNESS_PASSWORD_FILE")
        if f:
            try:
                pw = Path(f).read_text().strip()
            except OSError:
                pw = ""
    return pw or None


class Auth:
    def __init__(self):
        self.password = password_from_env()
        if self.password is None and os.environ.get("HARNESS_AUTH", "").strip().lower() != "off":
            raise SystemExit("harness-web: no password configured. Set HARNESS_PASSWORD (or "
                             "HARNESS_PASSWORD_FILE) to protect this server, or set HARNESS_AUTH=off to run "
                             "without a login (only sensible on an isolated network).")
        self.enabled = self.password is not None
        self._sessions = {}       # token -> expiry
        self._attempts = {}       # client address -> [failure times]
        self._lock = threading.Lock()

    # -- login --
    def _limited(self, ip, now):
        fails = [t for t in self._attempts.get(ip, []) if now - t < WINDOW]
        self._attempts[ip] = fails
        if len(fails) >= MAX_ATTEMPTS:
            return max(0, int(fails[0] + LOCKOUT - now))
        return 0

    def login(self, ip, password):
        """Returns (token_or_None, retry_after_seconds): a session token on success, else None."""
        now = time.time()
        with self._lock:
            wait = self._limited(ip, now)
            if wait:
                return False, wait
            if not self.enabled or not hmac.compare_digest(str(password or ""), self.password):
                self._attempts.setdefault(ip, []).append(now)
                return False, 0
            self._attempts.pop(ip, None)
            token = secrets.token_urlsafe(32)
            self._sessions[token] = now + SESSION_T
            return token, 0

    # -- sessions --
    def valid(self, token):
        if not token:
            return False
        with self._lock:
            exp = self._sessions.get(token)
            if not exp:
                return False
            if exp < time.time():
                del self._sessions[token]
                return False
            return True

    def logout(self, token):
        with self._lock:
            self._sessions.pop(token, None)

    def cookie_value(self, token, secure):
        parts = [COOKIE + "=" + token, "Path=/", "HttpOnly", "SameSite=Strict",
                 "Max-Age=%d" % SESSION_T]
        if secure:
            parts.append("Secure")
        return "; ".join(parts)

    def clear_cookie(self):
        return COOKIE + "=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"


def cookie_token(headers):
    """The session token from a request's Cookie header, or None."""
    for part in (headers.get("Cookie") or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE:
            return value or None
    return None


def is_secure_request(headers):
    """True when the client reached us over HTTPS (directly or through a proxy that says so)."""
    proto = (headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    return proto == "https"

"""Login, route protection, cookie flags and rate limiting (auth.py + server.py)."""

import os
import subprocess
import sys
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import APP, Env, Server  # noqa: E402


class RefuseToStartTest(unittest.TestCase):
    def test_no_password_refuses(self):
        env = Env()
        env.env.pop("HARNESS_PASSWORD", None)
        env.env.pop("HARNESS_PASSWORD_FILE", None)
        env.env["HARNESS_AUTH"] = ""
        self.addCleanup(env.cleanup)
        p = subprocess.run([sys.executable, "server.py", "--port", "0"], cwd=str(APP), env=env.env,
                           capture_output=True, text=True, timeout=30)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("HARNESS_PASSWORD", p.stdout + p.stderr)

    def test_password_file_works(self):
        env = Env()
        env.env.pop("HARNESS_PASSWORD", None)
        env.env["HARNESS_AUTH"] = ""
        f = Path(env.path("pwfile"))
        f.write_text("from-file\n")
        f.chmod(0o600)
        env.env["HARNESS_PASSWORD_FILE"] = str(f)
        self.addCleanup(env.cleanup)
        s = Server(env)
        self.addCleanup(s.stop)
        status, body = s.login("from-file")
        self.assertEqual(status, 200)
        self.assertTrue(body.get("ok"))

    def test_auth_off_starts_without_password(self):
        env = Env()
        env.env.pop("HARNESS_PASSWORD", None)
        env.env["HARNESS_AUTH"] = "off"
        self.addCleanup(env.cleanup)
        s = Server(env)
        self.addCleanup(s.stop)
        self.assertEqual(s.get("/api/config")[0], 200)


class RouteProtectionTest(unittest.TestCase):
    def setUp(self):
        self.env = Env(HARNESS_PASSWORD="s3cret")
        self.addCleanup(self.env.cleanup)
        self.s = Server(self.env)
        self.addCleanup(self.s.stop)

    def test_healthz_needs_no_session(self):
        self.assertEqual(self.s.get("/healthz")[0], 200)

    def test_login_page_needs_no_session(self):
        status, body = self.s.get("/login", raw=True)
        self.assertEqual(status, 200)
        self.assertIn(b"Sign in", body)

    def test_root_redirects_to_login(self):
        status, headers, _ = self.s.request("GET", "/", raw=True, follow_redirects=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("Location"), "/login")

    def test_every_api_route_needs_a_session(self):
        for path in ("/api/config", "/api/status", "/api/chats", "/api/skills", "/api/folder/roots"):
            self.assertEqual(self.s.get(path)[0], 401, path)
        self.assertEqual(self.s.post("/api/chat", {"messages": []})[0], 401)
        self.assertEqual(self.s.delete("/api/chats/x")[0], 401)

    def test_images_need_a_session(self):
        self.assertEqual(self.s.get("/api/images/" + "0" * 32 + ".png")[0], 401)

    def test_static_assets_need_a_session(self):
        for path in ("/app.js", "/style.css", "/markdown.js", "/index.html"):
            self.assertEqual(self.s.request("GET", path, raw=True, follow_redirects=False)[0], 302, path)

    def test_icons_need_no_session(self):
        for path in ("/favicon.png", "/apple-touch-icon.png"):
            with urllib.request.urlopen(self.s.base + path) as r:
                self.assertEqual(r.headers.get("Content-Type"), "image/png", path)
                self.assertTrue(r.read().startswith(b"\x89PNG"), path)

    def test_login_wrong_password(self):
        status, body = self.s.login("nope")
        self.assertEqual(status, 401)
        self.assertIn("wrong password", body.get("error", ""))

    def test_login_then_authorized(self):
        status, body = self.s.login("s3cret")
        self.assertEqual(status, 200)
        self.assertEqual(self.s.get("/api/config")[0], 200)

    def test_logout(self):
        self.s.login("s3cret")
        self.assertEqual(self.s.get("/api/config")[0], 200)
        self.assertEqual(self.s.post("/logout")[0], 200)
        self.assertEqual(self.s.get("/api/config")[0], 401)

    def test_cookie_flags(self):

        req = urllib.request.Request(self.s.base + "/login", data=b'{"password":"s3cret"}', method="POST")
        req.add_header("Content-Type", "application/json")
        resp = urllib.request.urlopen(req, timeout=10)
        cookie = resp.headers.get("Set-Cookie", "")
        self.assertIn("aih_session=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertNotIn("Secure", cookie)   # plain HTTP: Secure would lock the cookie out

    def test_secure_cookie_behind_https_proxy(self):

        req = urllib.request.Request(self.s.base + "/login", data=b'{"password":"s3cret"}', method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("X-Forwarded-Proto", "https")
        resp = urllib.request.urlopen(req, timeout=10)
        self.assertIn("Secure", resp.headers.get("Set-Cookie", ""))


class RateLimitTest(unittest.TestCase):
    def test_too_many_failures_locks_the_address(self):
        env = Env(HARNESS_PASSWORD="s3cret")
        self.addCleanup(env.cleanup)
        s = Server(env)
        self.addCleanup(s.stop)
        codes = [s.login("wrong")[0] for _ in range(12)]
        self.assertTrue(all(c == 401 for c in codes[:10]), codes)
        self.assertEqual(codes[10], 429)
        # The lockout is per address and blocks even the right password while it holds.
        self.assertEqual(s.login("s3cret")[0], 429)


class CrossOriginTest(unittest.TestCase):
    def test_cross_origin_post_refused(self):
        env = Env(HARNESS_PASSWORD="s3cret")
        self.addCleanup(env.cleanup)
        s = Server(env)
        self.addCleanup(s.stop)
        s.login("s3cret")
        status, body = s.post("/api/config", {"host": "evil@x"},
                              headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        self.assertIn("cross-origin", body.get("error", ""))

    def test_same_origin_post_allowed(self):
        env = Env(HARNESS_PASSWORD="s3cret")
        self.addCleanup(env.cleanup)
        s = Server(env)
        self.addCleanup(s.stop)
        s.login("s3cret")
        status, _ = s.post("/api/config", {"host": "u@h"}, headers={"Origin": s.base})
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()

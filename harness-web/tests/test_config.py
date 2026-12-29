"""Connection settings, secret masking and environment seeding (Settings → Connection)."""

import json
import os
import stat
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Env, Server  # noqa: E402


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.env = Env(HARNESS_PASSWORD="s3cret", HARNESS_MODE="ssh", HARNESS_SSH_HOST="seed@host")
        self.addCleanup(self.env.cleanup)
        self.s = Server(self.env)
        self.addCleanup(self.s.stop)
        self.s.login("s3cret")

    def test_env_seeds_connection(self):
        view = self.s.get("/api/config")[1]
        self.assertEqual(view["mode"], "ssh")
        self.assertEqual(view["host"], "seed@host")

    def test_saved_value_wins_over_env(self):
        self.s.post("/api/config", {"mode": "ssh", "host": "saved@host",
                                    "remote_home": "~/h", "strata_home": "~/s"})
        # A second server on the same data dir must keep the saved host, not the seeded one.
        s2 = Server(self.env, port=self.s.port + 1)
        self.addCleanup(s2.stop)
        s2.login("s3cret")
        self.assertEqual(s2.get("/api/config")[1]["host"], "saved@host")

    def test_ssh_mode_requires_host(self):
        status, body = self.s.post("/api/config", {"mode": "ssh", "host": ""})
        self.assertEqual(status, 400)
        self.assertIn("SSH host", body["error"])

    def test_api_mode_requires_url(self):
        status, body = self.s.post("/api/config", {"mode": "api", "api_url": ""})
        self.assertEqual(status, 400)
        self.assertIn("API base URL", body["error"])
        status, body = self.s.post("/api/config", {"mode": "api", "api_url": "ftp://x"})
        self.assertEqual(status, 400)

    def test_api_mode_roundtrip(self):
        status, view = self.s.post("/api/config", {"mode": "api", "api_url": "http://1.2.3.4:8080",
                                                   "api_key": "k3y", "api_vision": True})
        self.assertEqual(status, 200)
        self.assertEqual((view["mode"], view["api_url"], view["api_key_set"], view["api_vision"]),
                         ("api", "http://1.2.3.4:8080", True, True))
        self.assertNotIn("k3y", json.dumps(view))

    def test_api_key_is_write_only_and_replaceable(self):
        self.s.post("/api/config", {"mode": "api", "api_url": "http://x:1", "api_key": "first"})
        view = self.s.get("/api/config")[1]
        self.assertNotIn("first", json.dumps(view))
        self.assertTrue(view["api_key_set"])
        # The mask placeholder keeps the value; a new value replaces it.
        self.s.post("/api/config", {"mode": "api", "api_url": "http://x:1", "api_key": "••••••"})
        self.assertTrue(self.s.get("/api/config")[1]["api_key_set"])

    def test_settings_file_is_private(self):
        self.s.post("/api/config", {"mode": "api", "api_url": "http://x:1", "api_key": "k3y"})
        f = Path(self.env.data) / "settings.json"
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertIn("k3y", f.read_text())   # stored, but never sent to the page

    def test_workspace_roots_listed(self):
        view = self.s.get("/api/config")[1]
        self.assertEqual(view["workspace_roots"], [os.path.realpath(self.env.ws)])

    def test_build_commit_carried(self):
        view = self.s.get("/api/config")[1]
        self.assertRegex(view["build_commit"], r"^[0-9a-f]{40}$")


class SearchSettingsTest(unittest.TestCase):
    def setUp(self):
        self.env = Env(HARNESS_PASSWORD="s3cret")
        self.addCleanup(self.env.cleanup)
        self.s = Server(self.env)
        self.addCleanup(self.s.stop)
        self.s.login("s3cret")

    def test_tavily_key_never_returned(self):
        status, view = self.s.post("/api/search", {"order": ["tavily"], "tavily_key": "tvly-secret"})
        self.assertEqual(status, 200)
        self.assertNotIn("tvly-secret", json.dumps(view))
        self.assertTrue(view["tavily_key_set"])
        f = Path(self.env.data) / "settings.json"
        self.assertIn("tvly-secret", f.read_text())
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)

    def test_key_removal(self):
        self.s.post("/api/search", {"tavily_key": "tvly-secret"})
        _, view = self.s.post("/api/search", {"tavily_key": ""})
        self.assertFalse(view["tavily_key_set"])

    def test_searxng_lan_url_allowed(self):
        _, view = self.s.post("/api/search", {"searxng_url": "http://192.168.1.144:8080/search"})
        self.assertEqual(view["searxng_url"], "http://192.168.1.144:8080/search")

    def test_bad_config_refused(self):
        for bad in ({"order": ["google"]}, {"searxng_url": "file:///x"}, {"tavily_key": "a b"}):
            self.assertEqual(self.s.post("/api/search", bad)[0], 400, str(bad))


if __name__ == "__main__":
    unittest.main()

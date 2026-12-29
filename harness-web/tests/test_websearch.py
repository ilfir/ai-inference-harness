"""Web search sources and fallback — adapted from tests/test_websearch.py."""

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
APP = TESTS.parent / "app"
sys.path.insert(0, str(APP))

import webtools  # noqa: E402

ALL = {"order": ["tavily", "searxng", "duckduckgo"], "tavily_key": "tvly-test", "searxng_url": "http://sx/search"}
HIT = {"results": [{"title": "T", "url": "https://e.com", "content": " c "}]}
BLOCKED = {"results": [], "unresponsive_engines": [["yahoo", "CAPTCHA"]]}


def http_error(code):
    return urllib.error.HTTPError("https://api.tavily.com/search", code, "x", {}, io.BytesIO(b""))


class WebSearchTest(unittest.TestCase):
    def setUp(self):
        saved = dict(webtools.CONFIG)
        self.addCleanup(lambda: webtools.CONFIG.update(saved))

    def search(self, replies, query="q", **config):
        """Run web_search with canned replies per host; returns (result, calls)."""
        webtools.configure(dict(ALL, **config))
        calls = []

        def get(url, data=None, timeout=15, limit=0, headers=None):
            host = "tavily" if "tavily" in url else "searxng" if "//sx/" in url else "duckduckgo"
            calls.append((host, url, data, headers))
            r = replies[host]
            if isinstance(r, Exception):
                raise r
            return url, "", r if isinstance(r, str) else json.dumps(r)

        with mock.patch.object(webtools, "_get", get):
            return json.loads(webtools.call("web_search", {"query": query})), calls

    def test_first_source_wins(self):
        out, calls = self.search({"tavily": HIT})
        self.assertEqual(out["source"], "tavily")
        self.assertEqual(out["results"], [{"title": "T", "url": "https://e.com", "snippet": "c"}])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][3]["Authorization"], "Bearer tvly-test")

    def test_order_is_configurable(self):
        out, calls = self.search({"searxng": HIT}, order=["searxng", "tavily"])
        self.assertEqual((out["source"], len(calls)), ("searxng", 1))

    def test_falls_back_when_credits_run_out(self):
        out, calls = self.search({"tavily": http_error(432), "searxng": HIT})
        self.assertEqual(out["source"], "searxng")
        self.assertIn("monthly credits used up", out["note"])
        self.assertNotIn("engines=", calls[1][1])   # blank: the server decides

    def test_blocked_network_is_explained(self):
        out, _ = self.search({"tavily": http_error(403), "searxng": HIT})
        self.assertEqual(out["source"], "searxng")
        self.assertIn("VPN", out["note"])

    def test_missing_key_makes_no_request(self):
        out, calls = self.search({"searxng": HIT}, tavily_key="")
        self.assertEqual([c[0] for c in calls], ["searxng"])

    def test_all_blocked_is_an_error_with_reasons(self):
        out, _ = self.search({"tavily": http_error(401), "searxng": BLOCKED, "duckduckgo": "<div class=anomaly>"})
        for part in ("API key rejected", "yahoo (CAPTCHA)", "bot check"):
            self.assertIn(part, out["error"])
        self.assertNotIn("tvly-test", out["error"])

    def test_no_matches_is_not_an_error(self):
        out, _ = self.search({"tavily": {"results": []}, "searxng": {"results": []}}, order=["tavily", "searxng"])
        self.assertEqual(out["results"], [])
        self.assertNotIn("error", out)

    def test_nothing_turned_on(self):
        out, calls = self.search({}, order=[])
        self.assertIn("no search source", out["error"])
        self.assertEqual(calls, [])

    def test_site_operator_becomes_tavily_domain(self):
        _, calls = self.search({"tavily": HIT}, query="site:tirerack.com/tires defender ltx")
        body = json.loads(calls[0][2])
        self.assertEqual((body["query"], body["include_domains"]), ("defender ltx", ["tirerack.com"]))

    def test_chosen_engines_are_sent(self):
        _, calls = self.search({"searxng": HIT}, order=["searxng"], searxng_engines="yahoo,bing")
        self.assertIn("engines=yahoo%2Cbing", calls[0][1])

    def test_engines_in_url_are_kept(self):
        _, calls = self.search({"searxng": HIT}, order=["searxng"], searxng_engines="yahoo",
                               searxng_url="http://sx/search?engines=bing")
        self.assertIn("engines=bing&q=q", calls[0][1])
        self.assertNotIn("yahoo", calls[0][1])

    def test_bad_config_is_refused(self):
        for bad in ({"order": ["google"]}, {"order": "tavily"}, {"order": [[]]}, {"searxng_url": "file:///x"},
                    {"tavily_key": "a\nb"}, {"tavily_key": None}):
            with self.assertRaises(ValueError, msg=str(bad)):
                webtools.clean_config(bad)

    def test_searxng_lan_url_is_not_address_checked(self):
        # The SearXNG URL is the user's own configured server: it may be on the LAN, so the
        # public-address check that guards model-supplied URLs does not apply to it.
        webtools.configure(dict(ALL, order=["searxng"], searxng_url="http://192.168.1.144:8080/search"))
        calls = []

        def get(url, data=None, timeout=15, limit=0, headers=None):
            calls.append(url)
            return url, "", json.dumps(HIT)

        with mock.patch.object(webtools, "_get", get):
            out = json.loads(webtools.call("web_search", {"query": "q"}))
        self.assertEqual(out["source"], "searxng")
        self.assertTrue(calls[0].startswith("http://192.168.1.144:8080/search?"))


class SettingsPersistenceTest(unittest.TestCase):
    """The search settings survive a restart and the Tavily key never leaves the server."""

    def test_key_stays_private_across_restart(self):
        code = '''
import json, os, server, webtools
s = server.State()
assert webtools.CONFIG["order"] == ["tavily", "searxng"]
s.search["tavily_key"] = "tvly-secret"
s.search["searxng_url"] = "http://sx/search"
s.save()
view = s.config_view()
assert "tvly-secret" not in json.dumps(view), view
assert view["search"]["tavily_key_set"]
t = server.State()
assert t.search["tavily_key"] == "tvly-secret"
assert t.search["searxng_url"] == "http://sx/search"
'''
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ,
                       HARNESS_DATA=d, HARNESS_AUTH="off", HARNESS_WORKSPACE_ROOTS=d,
                       PYTHONDONTWRITEBYTECODE="1")
            f = os.path.join(d, "settings.json")
            with open(f, "w") as fh:
                json.dump({"host": "u@h"}, fh)
            os.chmod(f, 0o644)
            p = subprocess.run([sys.executable, "-c", code], cwd=str(APP), env=env,
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()

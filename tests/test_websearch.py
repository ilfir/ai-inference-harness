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

UI = Path(__file__).resolve().parent.parent / "harness-ui"
sys.path.insert(0, str(UI))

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


class SettingsTest(unittest.TestCase):
    def test_old_settings_migrate_and_key_stays_private(self):
        code = '''
import json, server, webtools
s = server.State(None, None)
assert webtools.CONFIG["order"] == ["tavily", "searxng"] and webtools.CONFIG["searxng_url"] == "http://sx/search"
s.search["tavily_key"] = "tvly-secret"
s.save()
assert "tvly-secret" not in json.dumps(s.config_view()) and s.config_view()["search"]["tavily_key_set"]
t = server.State(None, None)
assert t.search == s.search and t.host == "u@h"
'''
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "settings.json"
            f.write_text(json.dumps({"host": "u@h", "searxng_url": "http://sx/search"}))
            f.chmod(0o644)
            subprocess.run([sys.executable, "-c", code], cwd=UI, check=True, env=dict(os.environ, AIH_UI_SETTINGS=str(f)))
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()

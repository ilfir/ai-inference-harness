import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

UI = Path(__file__).resolve().parent.parent / "harness-ui"
sys.path.insert(0, str(UI))

import filetools  # noqa: E402
import skills  # noqa: E402
import webtools  # noqa: E402

_stdout = sys.stdout
import codemode_mcp  # noqa: E402  (points sys.stdout at stderr for its protocol stream)
sys.stdout = _stdout

CLIENT_LIMIT = 4000   # Claude CLI cut tool descriptions at about 4,100 characters


@unittest.skipUnless(shutil.which("node"), "needs node")
class ServerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "a.txt").write_text("hello")
        skill = self.dir / "skills" / "wordy"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: wordy\ndescription: %s\n---\nDo it.\n" % ("long " * 1500))
        self.env = dict(os.environ, HOME=tmp.name, HARNESS_SKILLS_DIRS=str(self.dir / "skills"),
                        AIH_UI_SETTINGS=str(self.dir / "none.json"), PYTHONDONTWRITEBYTECODE="1")

    def start(self, *args):
        p = subprocess.Popen([sys.executable, str(UI / "codemode_mcp.py"), "--folder", str(self.dir), *args],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=self.env)
        self.addCleanup(p.wait)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.stdin.close)
        return p

    def rpc(self, p, method, params=None):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}) + "\n")
        p.stdin.flush()
        return json.loads(p.stdout.readline())["result"]

    def test_every_tool_is_described_before_clients_cut_the_text(self):
        text = self.rpc(self.start(), "tools/list")["tools"][0]["description"]
        self.assertGreater(len(text), CLIENT_LIMIT)   # the long skill list is there, after the reference
        for name in {t["function"]["name"] for t in webtools.TOOLS} | filetools.NAMES | skills.NAMES:
            self.assertIn("tools.%s(" % name, text[:CLIENT_LIMIT])

    def test_execute_code_reads_a_file(self):
        code = 'console.log((await tools.read_file({path: "a.txt"})).text)'
        r = self.rpc(self.start(), "tools/call", {"name": "execute_code", "arguments": {"code": code}})
        self.assertFalse(r["isError"])
        self.assertEqual(json.loads(r["content"][0]["text"])["output"].strip(), "hello")

    def test_launcher_passes_config_and_hints(self):
        stub = self.dir / "bin" / "claude"
        stub.parent.mkdir()
        stub.write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\0" "$a"; done\n')
        stub.chmod(0o755)
        env = dict(self.env, PATH="%s:%s" % (stub.parent, os.environ["PATH"]), CODEMODE_ARGS="--no-web")
        out = subprocess.run([str(UI / "claude-codemode.sh"), "-p", "hi"], cwd=str(self.dir), env=env,
                             capture_output=True, text=True, check=True).stdout.split("\0")
        server = json.loads(out[out.index("--mcp-config") + 1])["mcpServers"]["codemode"]
        self.assertEqual(server["args"], [str(UI / "codemode_mcp.py"), "--no-web"])
        prompt = out[out.index("--append-system-prompt") + 1]
        self.assertIn("- wordy:", prompt)
        self.assertIn(str(self.dir.resolve()), prompt)
        self.assertEqual(out[-3:-1], ["-p", "hi"])


class SearchSettingsTest(unittest.TestCase):
    def load(self, text):
        saved = dict(webtools.CONFIG)
        self.addCleanup(lambda: webtools.CONFIG.update(saved))
        webtools.CONFIG.update(order=["duckduckgo"], searxng_url="", tavily_key="")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.json"
            if text is not None:
                path.write_text(text)
            with mock.patch.dict(os.environ, AIH_UI_SETTINGS=str(path)), mock.patch.object(sys, "stderr"):
                codemode_mcp.load_search_settings()
        return webtools.CONFIG

    def test_saved_sources_are_used(self):
        c = self.load(json.dumps({"searxng_url": "http://sx/search", "search": {"order": ["searxng"]}}))
        self.assertEqual((c["order"], c["searxng_url"]), (["searxng"], "http://sx/search"))

    def test_settings_from_before_search_sources(self):
        self.assertEqual(self.load('{"searxng_url": "http://sx/search"}')["order"], webtools.DEFAULT_ORDER)

    def test_missing_empty_or_broken_settings_keep_the_default(self):
        for text in (None, "{}", "not json", "[]"):
            self.assertEqual(self.load(text)["order"], ["duckduckgo"])


if __name__ == "__main__":
    unittest.main()

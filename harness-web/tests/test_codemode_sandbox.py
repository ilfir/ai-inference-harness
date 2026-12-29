"""The execute_code sandbox: prove that fetch, file access and child processes all fail inside a
snippet (the task's Node requirement), and that the tools API works when it should.

Runs the real codemode.py runner against the installed Node. Skipped when Node is missing.
"""

import json
import shutil
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / "app"))

import codemode  # noqa: E402

NODE = shutil.which("node", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin")


@unittest.skipUnless(NODE, "node is not installed")
class CodemodeSandboxTest(unittest.TestCase):
    def run_code(self, code, dispatch=None, names=("list_files",)):
        calls = []

        def spy(name, args):
            calls.append((name, args))
            return (dispatch or (lambda n, a: {"entries": []}))(name, args)

        out = codemode.run(code, spy, set(names))
        return out, calls

    def test_network_fetch_is_blocked(self):
        out, _ = self.run_code("""
          try { await fetch('http://example.com/'); console.log('FETCH-ALLOWED'); }
          catch (e) { console.log('FETCH-BLOCKED', e.cause ? e.cause.code : e.message); }
        """)
        self.assertIsNone(out.get("error"), out)
        self.assertIn("FETCH-BLOCKED", out["output"])
        self.assertNotIn("FETCH-ALLOWED", out["output"])

    def test_file_access_is_blocked(self):
        out, _ = self.run_code("""
          try {
            const fs = await import('node:fs');
            fs.readFileSync('/etc/passwd');
            console.log('FS-ALLOWED');
          } catch (e) { console.log('FS-BLOCKED', e.message.slice(0, 60)); }
          try {
            const { readFileSync } = await import('node:fs');
            readFileSync(process.env.HOME + '/.ssh/id_rsa', 'utf8');
            console.log('SSH-ALLOWED');
          } catch (e) { console.log('SSH-BLOCKED'); }
        """)
        self.assertIsNone(out.get("error"), out)
        self.assertIn("FS-BLOCKED", out["output"])
        self.assertIn("SSH-BLOCKED", out["output"])
        self.assertNotIn("ALLOWED\n", out["output"] + "\n")

    def test_child_processes_are_blocked(self):
        out, _ = self.run_code("""
          try {
            const cp = await import('node:child_process');
            cp.execSync('echo pwned');
            console.log('CHILD-ALLOWED');
          } catch (e) { console.log('CHILD-BLOCKED'); }
        """)
        self.assertIsNone(out.get("error"), out)
        self.assertIn("CHILD-BLOCKED", out["output"])
        self.assertNotIn("pwned", out["output"])

    def test_tools_api_works(self):
        out, calls = self.run_code("""
          const r = await tools.list_files({path: ''});
          console.log('entries', r.entries.length);
        """)
        self.assertIsNone(out.get("error"), out)
        self.assertIn("entries 0", out["output"])
        self.assertEqual(calls, [("list_files", {"path": ""})])

    def test_tool_call_limit(self):
        out, _ = self.run_code("""
          for (let i = 0; i < 300; i++) await tools.list_files({});
          console.log('done');
        """)
        # The runner stops dispatching past MAX_CALLS; the snippet still finishes.
        self.assertIn("done", out["output"])

    def test_output_is_capped(self):
        out, _ = self.run_code("console.log('x'.repeat(50000));")
        self.assertLessEqual(len(out["output"]), codemode.MAX_OUT + 10)
        self.assertTrue(out.get("output_truncated"))

    def test_unknown_tool_is_unavailable(self):
        # The runner only builds the tools it was told about: an unknown name is not a function,
        # so the snippet cannot reach a tool the server did not offer.
        out, calls = self.run_code("""
          try { await tools.nope({}); console.log('UNAVAILABLE-REACHED'); }
          catch (e) { console.log('UNAVAILABLE'); }
        """)
        self.assertIn("UNAVAILABLE", out["output"])
        self.assertNotIn("UNAVAILABLE-REACHED", out["output"])
        self.assertEqual(calls, [])   # nothing was dispatched


if __name__ == "__main__":
    unittest.main()

"""The chat tool loop: rounds, the length cut-off, tool events and client disconnect."""

import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / "app"))

from helpers import Env, FakeBackend, Server  # noqa: E402


class ToolLoopTest(unittest.TestCase):
    def setUp(self):
        self.backend = FakeBackend(vision=True)
        self.addCleanup(self.backend.stop)
        self.env = Env(HARNESS_PASSWORD="s3cret", HARNESS_MODE="api",
                       HARNESS_API_URL=self.backend.url)
        self.addCleanup(self.env.cleanup)
        self.s = Server(self.env)
        self.addCleanup(self.s.stop)
        self.s.login("s3cret")

    def chat(self, content, **kw):
        body = {"messages": [{"role": "user", "content": content}], "max_tool_rounds": 8, **kw}
        return [line for line in self.s.stream("/api/chat", body) if line]

    def test_tool_call_runs_and_reply_follows(self):
        self.root = Path(self.env.ws) / "proj"
        self.root.mkdir(exist_ok=True)
        (self.root / "a.txt").write_text("hello")
        lines = self.chat("USE TOOL list_files please", folder=str(self.root),
                          web=False, skills=False)
        text = b"\n".join(lines)
        self.assertIn(b'"tool_event"', text)
        self.assertIn(b'"status": "running"', text)
        self.assertIn(b'"status": "done"', text)
        self.assertIn(b'"ok": true', text)
        self.assertIn(b"1 entries", text)          # list_files summary
        self.assertIn(b"fake backend reply", text)  # the round after the tool
        self.assertIn(b"[DONE]", text)

    def test_round_limit_is_enforced(self):
        lines = self.chat("LOOP TOOL forever", web=True, max_tool_rounds=2)
        text = b"\n".join(lines)
        runs = text.count(b'"status": "running"')
        self.assertEqual(runs, 2, "the model may use exactly max_tool_rounds tool rounds")
        self.assertIn(b"fake backend reply", text)   # tools removed on the last round: it answers

    def test_length_cut_off_does_not_run_the_tool(self):
        lines = self.chat("CUT SHORT USE TOOL web_search", web=True)
        text = b"\n".join(lines)
        self.assertNotIn(b'"tool_event"', text)       # an incomplete tool call is never run
        self.assertIn(b'"finish_reason": "length"', text)

    def test_client_disconnect_is_handled(self):
        # Read a little of a streaming reply, then hang up: the server must stay healthy.
        req_body = {"messages": [{"role": "user", "content": "hello"}]}
        gen = self.s.stream("/api/chat", req_body)
        next(gen)                       # first SSE line arrives
        gen.close()                     # the browser pressing Stop: the connection drops
        # The server still answers:
        self.assertEqual(self.s.get("/api/config")[0], 200)
        # And a fresh chat works:
        lines = [line for line in self.s.stream("/api/chat", req_body) if line]
        self.assertIn(b"fake backend reply", b"\n".join(lines))

    def test_folder_tools_refuse_outside_paths(self):
        (Path(self.env.ws) / "proj").mkdir(exist_ok=True)
        # The model asks for a path outside the chat's folder: the tool reports the error, the loop continues.
        lines = self.chat("USE TOOL read_file please", folder=str(Path(self.env.ws) / "proj"),
                          web=False, skills=False)
        text = b"\n".join(lines)
        self.assertIn(b'"status": "done"', text)
        self.assertIn(b"fake backend reply", text)


class CodeModeTest(unittest.TestCase):
    """execute_code: the sandboxed JS runner behind one tool."""

    def setUp(self):
        self.backend = FakeBackend()
        self.addCleanup(self.backend.stop)
        self.env = Env(HARNESS_PASSWORD="s3cret", HARNESS_MODE="api",
                       HARNESS_API_URL=self.backend.url)
        self.addCleanup(self.env.cleanup)
        self.s = Server(self.env)
        self.addCleanup(self.s.stop)
        self.s.login("s3cret")

    def test_execute_code_round_trip(self):
        import codemode
        if not codemode.available():
            self.skipTest("node is not installed")
        (Path(self.env.ws) / "proj").mkdir(exist_ok=True)
        (Path(self.env.ws) / "proj" / "a.txt").write_text("x" * 100)
        body = {"messages": [{"role": "user", "content": "hi"}], "folder": str(Path(self.env.ws) / "proj"),
                "web": False, "skills": False, "code_mode": True}
        # Drive the loop directly: the fake backend answers, so instead check the sandbox itself.
        calls = []

        def dispatch(name, args):
            calls.append((name, args))
            return {"entries": [{"path": "a.txt", "kind": "file", "size": 100}]}

        out = codemode.run("const r = await tools.list_files({}); console.log('got', r.entries.length);",
                           dispatch, {"list_files"})
        self.assertIsNone(out.get("error"), out)
        self.assertIn("got 1", out["output"])
        self.assertEqual(calls, [("list_files", {})])


if __name__ == "__main__":
    unittest.main()

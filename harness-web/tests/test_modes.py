"""The two connection modes, and the rule that nothing ever syncs to the host implicitly."""

import json
import sys
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Env, FakeBackend, Server, fake_ssh_env, ssh_log  # noqa: E402

SSH_ONLY_CONTROLS = ["/api/start", "/api/stop", "/api/restart", "/api/preflight", "/api/release",
                     "/api/agent", "/api/logs"]


class ApiModeTest(unittest.TestCase):
    def setUp(self):
        self.backend = FakeBackend(vision=True)
        self.addCleanup(self.backend.stop)
        self.env = Env(HARNESS_PASSWORD="s3cret", HARNESS_MODE="api",
                       HARNESS_API_URL=self.backend.url)
        self.addCleanup(self.env.cleanup)
        self.s = Server(self.env)
        self.addCleanup(self.s.stop)
        self.s.login("s3cret")

    def test_status_comes_from_the_api(self):
        status, view = self.s.get("/api/status")
        self.assertEqual(status, 200)
        self.assertTrue(view["api_mode"])
        b = view["backend"]
        self.assertEqual((b["engine"], b["profile"], b["health"]), ("api", "fake-model", "ok"))
        self.assertTrue(b["flags"]["vision"])          # from /props
        self.assertEqual(b["stats"]["decode_tps"], 50.0)   # from the JSON /metrics
        self.assertIsNone(view["memory"])

    def test_vision_and_context_from_llama_cpp_props(self):
        for vision in (True, False):
            req = urllib.request.Request(self.backend.url + "/_control", method="POST",
                                         data=json.dumps({"llama_props": True, "vision": vision}).encode())
            urllib.request.urlopen(req).close()
            flags = self.s.get("/api/status")[1]["backend"]["flags"]
            self.assertEqual((flags["vision"], flags["ctx"]), (vision, 4096))

    def test_status_when_backend_down(self):
        self.backend.stop()
        view = self.s.get("/api/status")[1]
        self.assertIsNone(view["backend"])

    def test_ssh_controls_refused_with_explanation(self):
        for path in SSH_ONLY_CONTROLS:
            status, body = self.s.post(path, {})
            self.assertEqual(status, 409, path)
            self.assertIn("SSH mode", body["error"], path)
        self.assertEqual(self.s.post("/api/profiles/default", {"CTX": "32768"})[0], 409)

    def test_profiles_empty_in_api_mode(self):
        view = self.s.get("/api/profiles")[1]
        self.assertEqual(view["profiles"], [])
        self.assertTrue(view["api_mode"])

    def test_bench_works(self):
        status, view = self.s.post("/api/bench", {"runs": 1, "max_tokens": 32})
        self.assertEqual(status, 200)
        self.assertEqual(view["engine"], "api")
        self.assertEqual(len(view["rows"]), 1)

    def test_chat_works(self):
        lines = list(self.s.stream("/api/chat", {"messages": [{"role": "user", "content": "hi"}]}))
        text = b"".join(lines)
        self.assertIn(b"fake backend reply", text)
        self.assertIn(b"[DONE]", text)

    def test_no_harness_banner_not_triggered(self):
        # API mode never talks to a host, so /api/status cannot report a missing harness.
        self.assertNotIn("no_harness", self.s.get("/api/status")[1])


class SshModeTest(unittest.TestCase):
    def setUp(self):
        self.env = Env(HARNESS_PASSWORD="s3cret", HARNESS_MODE="ssh", HARNESS_SSH_HOST="fake@host")
        self.addCleanup(self.env.cleanup)
        self.log = fake_ssh_env(self.env)
        self.s = Server(self.env)
        self.addCleanup(self.s.stop)
        self.s.login("s3cret")

    def test_status_and_profiles(self):
        view = self.s.get("/api/status")[1]
        self.assertIsNone(view["backend"])
        self.assertTrue(view["build"]["llama_server"])
        names = [p["name"] for p in self.s.get("/api/profiles")[1]["profiles"]]
        self.assertIn("default", names)
        self.assertIn("strata-resident", names)   # bundled Strata profiles show up too

    def test_start_stop_restart(self):
        self.assertEqual(self.s.post("/api/start", {"profile": "vision"})[1]["started"], True)
        view = self.s.get("/api/status")[1]
        self.assertEqual(view["backend"]["profile"], "vision")
        self.assertEqual(self.s.post("/api/stop")[1]["stopped"], True)

    def test_restart_checks_preflight_before_stopping(self):
        self.s.post("/api/start", {"profile": "vision"})
        status, body = self.s.post("/api/restart", {"profile": "fail-profile"})
        self.assertEqual(body.get("started"), False)
        # The running profile was left alone: the failed preflight stopped the restart.
        self.assertEqual(self.s.get("/api/status")[1]["backend"]["profile"], "vision")

    def test_missing_host_shows_install_hint(self):
        env = Env(HARNESS_PASSWORD="s3cret", HARNESS_MODE="ssh", HARNESS_SSH_HOST="fake@host")
        self.addCleanup(env.cleanup)
        fake_ssh_env(env, no_harness=True)
        s = Server(env)
        self.addCleanup(s.stop)
        s.login("s3cret")
        status, body = s.get("/api/status")
        self.assertEqual(status, 502)
        self.assertTrue(body.get("no_harness"))

    def test_nothing_syncs_implicitly(self):
        # status, profiles, preflight and a start must not run mkdir/rsync on the host.
        self.s.get("/api/status")
        self.s.get("/api/profiles")
        self.s.post("/api/preflight", {"profile": "default"})
        self.s.post("/api/start", {"profile": "default"})
        self.s.get("/api/logs?lines=5")
        log = ssh_log(self.log)
        self.assertTrue(log, "the fake ssh was never called")
        for line in log:
            self.assertNotIn("rsync", line)
            self.assertNotIn("mkdir", line)
            self.assertNotIn("merge-base", line)

    def test_install_button_syncs_explicitly(self):
        status, body = self.s.post("/api/install")
        self.assertEqual(status, 200)
        log = ssh_log(self.log)
        self.assertTrue(any("mkdir" in l for l in log), log)
        # The host "already has the commit" (fake ssh exits 0 for the git check), so no rsync ran.
        self.assertFalse(any(l.startswith("rsync") for l in log), log)

    def test_install_syncs_when_host_lacks_the_commit(self):
        env = Env(HARNESS_PASSWORD="s3cret", HARNESS_MODE="ssh", HARNESS_SSH_HOST="fake@host")
        self.addCleanup(env.cleanup)
        log = fake_ssh_env(env, host_no_commit=True)
        s = Server(env)
        self.addCleanup(s.stop)
        s.login("s3cret")
        self.assertEqual(s.post("/api/install")[0], 200)
        lines = ssh_log(log)
        self.assertTrue(any(l.startswith("rsync") for l in lines), lines)
        rsync = [l for l in lines if l.startswith("rsync")][0]
        # *.local.env (the host's per-machine settings) must be excluded from the copy.
        self.assertIn("*.local.env", rsync)

    def test_install_refused_in_api_mode(self):
        backend = FakeBackend()
        self.addCleanup(backend.stop)
        env = Env(HARNESS_PASSWORD="s3cret", HARNESS_MODE="api", HARNESS_API_URL=backend.url)
        self.addCleanup(env.cleanup)
        s = Server(env)
        self.addCleanup(s.stop)
        s.login("s3cret")
        self.assertEqual(s.post("/api/install")[0], 409)

    def test_fingerprint_endpoint(self):
        status, body = self.s.post("/api/fingerprint")
        self.assertEqual(status, 200)
        self.assertEqual(body["host"], "fake@host")


if __name__ == "__main__":
    unittest.main()

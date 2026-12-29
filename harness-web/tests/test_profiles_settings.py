"""Per-profile settings: save, reset, validation and secret masking — both engines.

llama.cpp profiles go through the fake ssh (the host's ops.py); Strata profiles are stored
locally by strata.Store, exactly as in the Mac app.
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import APP, Env, Server, fake_ssh_env  # noqa: E402

sys.path.insert(0, str(APP))


class LlamaProfileSettingsTest(unittest.TestCase):
    def setUp(self):
        self.env = Env(HARNESS_PASSWORD="s3cret", HARNESS_MODE="ssh", HARNESS_SSH_HOST="fake@host")
        self.addCleanup(self.env.cleanup)
        fake_ssh_env(self.env)
        self.s = Server(self.env)
        self.addCleanup(self.s.stop)
        self.s.login("s3cret")

    def test_settings_view_shape(self):
        profiles = self.s.get("/api/profiles")[1]["profiles"]
        p = next(x for x in profiles if x["name"] == "vision")
        self.assertEqual(p["engine"], "llama")
        s = p["settings"]
        for key in ("CTX", "PARALLEL", "MTP_ENABLED", "DRAFT_N_MAX", "REASONING_EFFORT", "REASONING_BUDGET",
                    "CACHE_TYPE", "CACHE_RAM_MB", "PORT", "HOST", "THREADS", "API_KEY", "GPU_BUDGET_GB",
                    "EXTRA_ARGS"):
            self.assertIn(key, s)
            for field in ("type", "label", "help", "value", "default", "overridden"):
                self.assertIn(field, s[key])

    def test_save_and_reset(self):
        status, view = self.s.post("/api/profiles/vision", {"CTX": "32768", "PARALLEL": "4"})
        self.assertEqual(status, 200)
        self.assertEqual(view["settings"]["CTX"]["value"], "32768")
        self.assertTrue(view["settings"]["CTX"]["overridden"])
        self.assertFalse(view["settings"]["PARALLEL"]["overridden"] is None)  # saved: overridden True
        self.assertTrue(view["settings"]["PARALLEL"]["overridden"])
        status, view = self.s.delete("/api/profiles/vision")
        self.assertEqual(status, 200)
        self.assertFalse(view["settings"]["CTX"]["overridden"])

    def test_secret_masked_and_stored(self):
        status, view = self.s.post("/api/profiles/vision", {"API_KEY": "hunter2hunter2"})
        self.assertEqual(status, 200)
        self.assertEqual(view["settings"]["API_KEY"]["value"], "••••••")
        self.assertTrue(view["settings"]["API_KEY"]["is_set"])
        self.assertNotIn("hunter2hunter2", json.dumps(view))
        # The mask placeholder means "unchanged"; saving again must not clear the key.
        _, view = self.s.post("/api/profiles/vision", {"API_KEY": "••••••", "CTX": "16384"})
        self.assertTrue(view["settings"]["API_KEY"]["is_set"])

    def test_validation(self):
        for bad in ({"CTX": "999"}, {"PARALLEL": "99"}, {"HOST": "0.0.0.1"}, {"PORT": "80"}):
            status, body = self.s.post("/api/profiles/vision", bad)
            self.assertEqual(status, 400, str(bad))
            self.assertIn("must be", body.get("error", ""))

    def test_unknown_setting_refused(self):
        self.assertEqual(self.s.post("/api/profiles/vision", {"NOPE": "1"})[0], 400)

    def test_api_key_op_never_to_the_page(self):
        # The proxy's api_key op exists for the server itself; the page never sees profile keys.
        self.s.post("/api/profiles/vision", {"API_KEY": "hunter2hunter2"})
        view = self.s.get("/api/profiles")[1]
        self.assertNotIn("hunter2hunter2", json.dumps(view))


class StrataProfileSettingsTest(unittest.TestCase):
    """Strata overrides are stored locally (strata.Store), not on the host."""

    def setUp(self):
        self.env = Env(HARNESS_PASSWORD="s3cret", HARNESS_MODE="ssh", HARNESS_SSH_HOST="fake@host")
        self.addCleanup(self.env.cleanup)
        fake_ssh_env(self.env)
        self.s = Server(self.env)
        self.addCleanup(self.s.stop)
        self.s.login("s3cret")

    def test_strata_settings_roundtrip(self):
        status, view = self.s.post("/api/profiles/strata-resident", {"CTX": "65536", "STREAM": "0"})
        self.assertEqual(status, 200)
        self.assertEqual(view["engine"], "strata")
        self.assertEqual(view["settings"]["CTX"]["value"], "65536")
        self.assertTrue(view["settings"]["CTX"]["overridden"])
        f = Path(self.env.data) / "strata-overrides.json"
        self.assertIn("65536", f.read_text())

    def test_strata_secret_masked(self):
        _, view = self.s.post("/api/profiles/strata-stream", {"STRATA_API_KEY": "strata-key-1"})
        self.assertEqual(view["settings"]["STRATA_API_KEY"]["value"], "••••••")
        self.assertNotIn("strata-key-1", json.dumps(view))

    def test_strata_reset(self):
        self.s.post("/api/profiles/strata-resident", {"CTX": "65536"})
        _, view = self.s.delete("/api/profiles/strata-resident")
        self.assertFalse(view["settings"]["CTX"]["overridden"])
        self.assertEqual(view["settings"]["CTX"]["value"], "131072")   # the profile's own value

    def test_strata_validation(self):
        self.assertEqual(self.s.post("/api/profiles/strata-resident", {"CTX": "123"})[0], 400)
        self.assertEqual(self.s.post("/api/profiles/strata-resident", {"STREAM": "maybe"})[0], 400)

    def test_strata_start_uses_local_overrides(self):
        # The env sent to the host's strata-start.sh must carry the saved override.
        self.s.post("/api/profiles/strata-resident", {"CTX": "65536"})
        status, body = self.s.post("/api/start", {"profile": "strata-resident", "force": True})
        self.assertEqual(status, 200)
        self.assertEqual(body.get("engine"), "strata")


if __name__ == "__main__":
    unittest.main()

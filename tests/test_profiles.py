"""Profile registry tests (stdlib only): python3 -m unittest discover -s tests -t ."""

import unittest

from harness import config

# alias, model file and context of the profiles that existed before qwen4-35b-a3b was added
EXISTING = {
    "default": ("qwen3.8-flash-next", "IQ3_XXS/Qwen3.8-Flash-Next-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf", "131072"),
    "chat": ("qwen3.8-flash-next", "IQ3_XXS/Qwen3.8-Flash-Next-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf", "32768"),
    "chat-nomtp": ("qwen3.8-flash-next", "IQ3_XXS/Qwen3.8-Flash-Next-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf", "32768"),
    "vision": ("qwen3.8-flash-next", "IQ3_XXS/Qwen3.8-Flash-Next-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf", "131072"),
    "baseline-27b": ("qwen3.8-27b", "Qwen3.8-27B-UD-Q4_K_XL.gguf", "32768"),
}


class ProfileTests(unittest.TestCase):
    def test_new_model_is_listed(self):
        self.assertIn("qwen4-35b-a3b", config.list_profiles())

    def test_new_model_routes_to_its_own_config(self):
        p = config.load_profile("qwen4-35b-a3b", overrides=False)
        self.assertEqual(p["ALIAS"], "qwen4-35b-a3b")
        self.assertEqual(p["MODEL_REPO"], "ggml-org/Qwen4-35B-A3B-GGUF")
        self.assertIn("Qwen4-35B-A3B", p["MODEL_FILE"])
        self.assertEqual(p["CTX"], "524288")
        self.assertIn("qwen4-35b-a3b.jinja", p["CHAT_TEMPLATE_FILE"])
        self.assertEqual(p["REASONING_EFFORT"], "off")  # thinking only when a request asks for it
        self.assertEqual(p["REASONING_OFF_VIA_EFFORT"], "1")  # a request's reasoning_effort replaces the off default
        self.assertEqual(p["FALLBACK_PROFILE"], "")  # an unreachable/failed model never falls back silently
        self.assertEqual(p.model_path.parent, p.models_dir)

    def test_existing_models_unchanged(self):
        for name, (alias, model_file, ctx) in EXISTING.items():
            with self.subTest(profile=name):
                self.assertIn(name, config.list_profiles())
                p = config.load_profile(name, overrides=False)
                self.assertEqual((p["ALIAS"], p["MODEL_FILE"], p["CTX"]), (alias, model_file, ctx))

    def test_default_unchanged(self):
        self.assertEqual(config.DEFAULT_PROFILE, "default")

    def test_new_model_is_nobodys_fallback(self):
        for name in config.list_profiles():
            self.assertNotEqual(config.load_profile(name, overrides=False).get("FALLBACK_PROFILE"), "qwen4-35b-a3b")

    def test_unknown_profile_fails_as_before(self):
        with self.assertRaises(SystemExit):
            config.load_profile("no-such-model")


if __name__ == "__main__":
    unittest.main()

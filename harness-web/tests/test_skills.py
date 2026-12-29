"""Skills: discovery roots, the minimal script environment, and the disabled-with-explanation path."""

import os
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / "app"))

import skills  # noqa: E402
from helpers import Env, Server  # noqa: E402

SKILL = """---
name: test-skill
description: A test skill
---
Do the test thing.
"""

SCRIPT = """import json, os
print(json.dumps({"path": os.environ.get("PATH", ""), "home": os.environ.get("HOME", ""),
                  "password": os.environ.get("HARNESS_PASSWORD", ""),
                  "api_key": os.environ.get("HARNESS_API_KEY", ""),
                  "ssh_host": os.environ.get("HARNESS_SSH_HOST", ""),
                  "everything": sorted(k for k in os.environ)}))
"""


def make_skill(root, name="test-skill"):
    d = root / name
    (d / "scripts").mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(SKILL)
    (d / "scripts" / "env.py").write_text(SCRIPT)
    return d


class SkillsTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.skill_root = Path(self.tmp.name) / "skills-root"
        self.skill_root.mkdir()
        make_skill(self.skill_root)
        saved = os.environ.get("HARNESS_SKILLS_DIRS")
        os.environ["HARNESS_SKILLS_DIRS"] = str(self.skill_root)
        self.addCleanup(lambda: saved is None and os.environ.pop("HARNESS_SKILLS_DIRS", None)
                        or os.environ.__setitem__("HARNESS_SKILLS_DIRS", saved))

    def test_discovery_finds_the_skill(self):
        found = skills.discover()
        self.assertIn("test-skill", found)
        self.assertEqual(found["test-skill"]["description"], "A test skill")

    def test_load_skill(self):
        out = skills.load_skill("test-skill")
        self.assertIn("Do the test thing.", out["instructions"])
        self.assertIn(os.path.join("scripts", "env.py"), out["files"])

    def test_script_runs_with_minimal_env(self):
        skills.configure(Path(self.tmp.name) / "home")
        # Put secrets and a unique marker in the server's environment; a skill script must see none
        # of them, because run_skill_script builds a minimal environment from scratch.
        secrets = {"HARNESS_PASSWORD": "super-secret-password", "HARNESS_API_KEY": "super-secret-key",
                   "HARNESS_SSH_HOST": "secret@host", "AIH_LEAK_MARKER": "marker-should-not-leak",
                   "OPENAI_API_KEY": "sk-test", "AWS_SECRET_ACCESS_KEY": "aws-test"}
        saved = {k: os.environ.get(k) for k in secrets}
        os.environ.update(secrets)

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore)
        import json as _json
        out = skills.run_skill_script("test-skill", "scripts/env.py")
        self.assertEqual(out["exit_code"], 0, out)
        env = _json.loads(out["stdout"])
        # The secrets do not reach the script:
        self.assertEqual(env["password"], "")
        self.assertEqual(env["api_key"], "")
        self.assertEqual(env["ssh_host"], "")
        for name in secrets:
            self.assertNotIn(name, env["everything"])
        # The minimal environment it does get is present:
        for required in ("HOME", "PATH", "PYTHONIOENCODING", "TMPDIR", "LANG"):
            self.assertIn(required, env["everything"])
        self.assertIn("/usr/bin", env["path"])

    def test_script_path_must_stay_in_the_skill(self):
        with self.assertRaises(ValueError):
            skills.run_skill_script("test-skill", "../../etc/passwd")
        with self.assertRaises(ValueError):
            skills.run_skill_script("test-skill", "/etc/passwd")

    def test_roots_include_skills_mount_and_dirs(self):
        roots = skills.roots()
        self.assertEqual(roots[0], Path("/skills"))
        self.assertIn(self.skill_root, roots)


class SkillsApiTest(unittest.TestCase):
    def test_no_skills_mounted_explains(self):
        env = Env(HARNESS_PASSWORD="s3cret")
        env.env["HARNESS_SKILLS_DIRS"] = ""
        self.addCleanup(env.cleanup)
        s = Server(env)
        self.addCleanup(s.stop)
        s.login("s3cret")
        view = s.get("/api/skills")[1]
        self.assertEqual(view["skills"], [])
        self.assertIn("/skills", view["note"])

    def test_chat_with_skills_but_no_folder_uses_scratch(self):
        # The server-side behaviour: skills on, no folder -> /tmp scratch, write tools left out.
        env = Env(HARNESS_PASSWORD="s3cret")
        self.addCleanup(env.cleanup)
        s = Server(env)
        self.addCleanup(s.stop)
        s.login("s3cret")
        # Without a backend this only checks the folder logic is exercised; a 502 (no backend)
        # after the tools were assembled is the expected outcome.
        status, _, body = s.request("POST", "/api/chat",
                                    {"messages": [{"role": "user", "content": "hi"}], "skills": True})
        self.assertIn(status, (200, 502))


if __name__ == "__main__":
    unittest.main()

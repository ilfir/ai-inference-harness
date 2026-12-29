"""Workspace roots and the folder-browser checks: escapes, symlinks, deny list."""

import os
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / "app"))

import workspace  # noqa: E402
from helpers import Env, Server  # noqa: E402


class WorkspaceCheckTest(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.cleanup)
        self.root = Path(self.env.ws).resolve()
        (self.root / "proj").mkdir()
        saved = os.environ.get("HARNESS_WORKSPACE_ROOTS")
        os.environ["HARNESS_WORKSPACE_ROOTS"] = self.env.ws

        def restore():
            if saved is None:
                os.environ.pop("HARNESS_WORKSPACE_ROOTS", None)
            else:
                os.environ["HARNESS_WORKSPACE_ROOTS"] = saved

        self.addCleanup(restore)
        # workspace.roots() reads the env at call time, so the setUp above is enough.

    def test_folder_inside_root(self):
        self.assertEqual(workspace.check(str(self.root / "proj")), str(self.root / "proj"))

    def test_root_itself(self):
        self.assertEqual(workspace.check(str(self.root)), str(self.root))

    def test_parent_of_root_refused(self):
        with self.assertRaises(ValueError):
            workspace.check(str(self.root.parent))

    def test_dotdot_escape_refused(self):
        with self.assertRaises(ValueError):
            workspace.check(str(self.root / "proj" / ".." / ".." / "etc"))

    def test_absolute_path_outside_refused(self):
        with self.assertRaises(ValueError):
            workspace.check("/etc")
        with self.assertRaises(ValueError):
            workspace.check("/tmp")

    def test_relative_path_refused(self):
        with self.assertRaises(ValueError):
            workspace.check("proj")

    def test_data_dir_refused(self):
        data = Path(self.env.data).resolve()
        data.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(ValueError):
            workspace.check(str(data))

    def test_ssh_dir_refused(self):
        sshdir = Path(self.env.data).resolve() / "ssh"
        sshdir.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(ValueError):
            workspace.check(str(sshdir))

    def test_symlink_out_refused(self):
        link = self.root / "proj" / "out"
        try:
            link.symlink_to("/etc")
        except OSError:
            self.skipTest("symlinks not permitted here")
        with self.assertRaises(ValueError):
            workspace.check(str(link))

    def test_symlink_inside_ok(self):
        link = self.root / "proj" / "in"
        try:
            link.symlink_to(self.root / "proj")
        except OSError:
            self.skipTest("symlinks not permitted here")
        self.assertEqual(workspace.check(str(link)), str(self.root / "proj"))

    def test_missing_folder_refused(self):
        with self.assertRaises(ValueError):
            workspace.check(str(self.root / "nope"))

    def test_browse_lists_only_inside(self):
        out = workspace.browse(str(self.root))
        names = [d["name"] for d in out["dirs"]]
        self.assertIn("proj", names)
        self.assertEqual(out["path"], str(self.root))
        self.assertIsNone(out["parent"])          # the root has no parent inside the workspace
        sub = workspace.browse(str(self.root / "proj"))
        self.assertEqual(sub["parent"], str(self.root))   # a subfolder's parent is the root

    def test_browse_empty_lists_roots(self):
        out = workspace.browse("")
        self.assertEqual([d["path"] for d in out["dirs"]], [str(self.root)])

    def test_browse_refuses_outside(self):
        with self.assertRaises(ValueError):
            workspace.browse("/etc")


class FolderApiTest(unittest.TestCase):
    def setUp(self):
        self.env = Env(HARNESS_PASSWORD="s3cret")
        self.addCleanup(self.env.cleanup)
        self.s = Server(self.env)
        self.addCleanup(self.s.stop)
        self.s.login("s3cret")
        self.root = Path(self.env.ws).resolve()
        (self.root / "proj").mkdir(exist_ok=True)

    def test_roots(self):
        self.assertEqual(self.s.get("/api/folder/roots")[1]["roots"], [str(self.root)])

    def test_browse_and_check(self):
        out = self.s.post("/api/folder/browse", {"path": ""})[1]
        self.assertEqual(out["dirs"][0]["path"], str(self.root))
        out = self.s.post("/api/folder/browse", {"path": str(self.root)})[1]
        self.assertEqual([d["name"] for d in out["dirs"]], ["proj"])
        self.assertEqual(self.s.post("/api/folder/check", {"path": str(self.root / "proj")})[1]["path"],
                         str(self.root / "proj"))

    def test_check_refuses_escape(self):
        self.assertEqual(self.s.post("/api/folder/check", {"path": "/etc"})[0], 400)
        self.assertEqual(self.s.post("/api/folder/check", {"path": str(self.root) + "/../.."})[0], 400)

    def test_chat_folder_validated_on_send(self):
        # A chat whose folder is outside the roots is refused when the message is sent.
        status, _, body = self.s.request("POST", "/api/chat",
                                         {"messages": [{"role": "user", "content": "hi"}], "folder": "/etc"})
        self.assertIn(status, (400, 502))


if __name__ == "__main__":
    unittest.main()

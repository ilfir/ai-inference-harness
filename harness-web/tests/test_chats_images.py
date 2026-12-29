"""Chat history and image storage — adapted from tests/test_images.py, plus the API routes."""

import base64
import os
import sys
import time
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / "app"))

import images  # noqa: E402
from chats import MAX_CHATS, ChatStore, _title  # noqa: E402
from helpers import Env, Server  # noqa: E402

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
DATA_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


class ImageStoreTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = images.ImageStore(Path(self.tmp.name) / "chat-images")

    def test_save_is_content_addressed(self):
        a = self.store.save(DATA_URL)
        self.assertRegex(a, r"^[0-9a-f]{32}\.png$")
        self.assertEqual(a, self.store.save(DATA_URL))
        self.assertEqual(self.store.path(a).read_bytes(), PNG)

    def test_rejects_bad_input(self):
        for bad in ("", "data:text/plain;base64,aGk=", "data:image/png;base64,!!!", "http://x/y.png"):
            with self.assertRaises(ValueError):
                self.store.save(bad)
        for bad_id in ("../settings.json", "abc.png", "0" * 32 + ".exe"):
            with self.assertRaises(KeyError):
                self.store.path(bad_id)

    def test_to_model_builds_image_parts(self):
        a = self.store.save(DATA_URL)
        out = self.store.to_model([
            {"role": "system", "content": "s"},
            {"role": "user", "content": "what is this?", "images": [a]},
            {"role": "user", "content": "", "images": [a, "f" * 32 + ".jpg"]},
        ])
        self.assertEqual(out[0], {"role": "system", "content": "s"})
        self.assertEqual(out[1]["content"][0], {"type": "text", "text": "what is this?"})
        self.assertEqual(out[1]["content"][1]["image_url"]["url"], DATA_URL)
        self.assertNotIn("images", out[1])
        self.assertEqual(out[2]["content"][0]["type"], "image_url")
        self.assertEqual(out[2]["content"][1]["type"], "text")   # missing file -> note, not an error

    def test_gc_keeps_referenced_and_recent(self):
        a = self.store.save(DATA_URL)
        old = time.time() - images.GRACE_S - 10
        os.utime(self.store.path(a), (old, old))
        self.store.gc({a})
        self.assertTrue(self.store.path(a).exists())
        self.store.gc(set())
        with self.assertRaises(KeyError):
            self.store.path(a)


class ChatStoreTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ChatStore(Path(self.tmp.name) / "chats.json")

    def test_prunes_to_max_chats(self):
        pruned_all = []
        for i in range(MAX_CHATS + 5):
            _, pruned = self.store.save("c%02d" % i, {"messages": [{"role": "user", "content": "q%d" % i}]})
            pruned_all += pruned
            time.sleep(0.001)
        self.assertEqual(len(self.store.list()), MAX_CHATS)
        self.assertEqual(len(pruned_all), 5)
        self.assertIn("c00", pruned_all)   # least recently used goes first

    def test_title_from_first_message(self):
        self.assertEqual(_title([{"role": "user", "content": "hello there"}]), "hello there")
        self.assertEqual(_title([{"role": "user", "content": "", "images": ["x.png"]}]), "Image")
        self.assertEqual(_title([]), "New chat")

    def test_folder_kept_per_chat(self):
        self.store.save("c1", {"messages": [{"role": "user", "content": "q"}], "folder": "/workspace/x"})
        self.assertEqual(self.store.get("c1")["folder"], "/workspace/x")
        self.assertEqual(self.store.list()[0]["folder"], "/workspace/x")

    def test_delete(self):
        self.store.save("c1", {"messages": [{"role": "user", "content": "q"}]})
        self.store.delete("c1")
        self.assertEqual(self.store.list(), [])
        with self.assertRaises(KeyError):
            self.store.delete("c1")

    def test_image_ids(self):
        self.store.save("c1", {"messages": [{"role": "user", "content": "", "images": ["x.png"]}]})
        self.assertEqual(self.store.image_ids(), {"x.png"})


class ChatImagesApiTest(unittest.TestCase):
    def setUp(self):
        self.env = Env(HARNESS_PASSWORD="s3cret")
        self.addCleanup(self.env.cleanup)
        self.s = Server(self.env)
        self.addCleanup(self.s.stop)
        self.s.login("s3cret")

    def test_upload_and_fetch(self):
        status, body = self.s.post("/api/images", {"data": DATA_URL})
        self.assertEqual(status, 200)
        image_id = body["id"]
        status, headers, data = self.s.request("GET", "/api/images/" + image_id, raw=True)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "image/png")
        self.assertEqual(data, PNG)

    def test_upload_rejects_junk(self):
        self.assertEqual(self.s.post("/api/images", {"data": "nope"})[0], 400)

    def test_chat_roundtrip(self):
        self.s.post("/api/chats/c1", {"messages": [{"role": "user", "content": "hi"}], "folder": ""})
        chat = self.s.get("/api/chats/c1")[1]
        self.assertEqual(chat["messages"][0]["content"], "hi")
        listing = self.s.get("/api/chats")[1]
        self.assertEqual(listing["chats"][0]["id"], "c1")
        self.s.delete("/api/chats/c1")
        self.assertEqual(self.s.get("/api/chats/c1")[0], 404)

    def test_bad_chat_id_refused(self):
        self.assertEqual(self.s.post("/api/chats/../../etc", {"messages": []})[0], 404)


if __name__ == "__main__":
    unittest.main()

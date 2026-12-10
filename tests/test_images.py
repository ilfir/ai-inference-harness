import base64
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "harness-ui"))

import images  # noqa: E402
from chats import ChatStore, _title  # noqa: E402

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
DATA_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


class ImageStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = images.ImageStore(Path(self.tmp.name) / "chat-images")

    def tearDown(self):
        self.tmp.cleanup()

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

    def test_chat_store_lists_image_ids_and_titles(self):
        chats = ChatStore(Path(self.tmp.name) / "chats.json")
        chats.save("c1", {"messages": [{"role": "user", "content": "", "images": ["x.png"]}]})
        self.assertEqual(chats.image_ids(), {"x.png"})
        self.assertEqual(_title([{"role": "user", "content": "", "images": ["x.png"]}]), "Image")


if __name__ == "__main__":
    unittest.main()

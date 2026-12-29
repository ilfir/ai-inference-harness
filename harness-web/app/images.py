"""Images attached to chat messages, kept as files next to chats.json (not inside it).

The browser shrinks an image, uploads it as a data URL and gets back an id (content hash + extension). A user
message keeps the ids in `images`; when the chat is sent, `to_model` turns them into OpenAI `image_url` parts
with data URLs, so the backend never needs to reach this machine. Files no chat refers to are removed (`gc`).
"""

import base64
import hashlib
import os
import re
import time
from pathlib import Path

MAX_BYTES = 12 * 1024 * 1024
TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}
MIME = {v: k for k, v in TYPES.items()}
_ID = re.compile(r"^[0-9a-f]{32}\.(jpg|png|webp|gif)$")
_DATA_URL = re.compile(r"^data:(image/[a-z]+);base64,(.+)$", re.S)
GRACE_S = 24 * 3600   # keep unreferenced uploads this long (attached but not sent yet)


class ImageStore:
    def __init__(self, folder):
        self.dir = Path(folder)

    def save(self, data_url):
        m = _DATA_URL.match(data_url or "")
        if not m or m.group(1) not in TYPES:
            raise ValueError("expected a base64 data URL of a JPEG, PNG, WebP or GIF image")
        data = base64.b64decode(m.group(2), validate=True)
        if len(data) > MAX_BYTES:
            raise ValueError("image is larger than %d MB" % (MAX_BYTES // 1024 // 1024))
        image_id = "%s.%s" % (hashlib.sha256(data).hexdigest()[:32], TYPES[m.group(1)])
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / image_id
        if path.exists():
            os.utime(path)   # fresh again for the grace period
        else:
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)
        return image_id

    def path(self, image_id):
        if not _ID.match(str(image_id)):
            raise KeyError("bad image id")
        p = self.dir / image_id
        if not p.is_file():
            raise KeyError("no such image")
        return p

    def mime(self, image_id):
        return MIME[str(image_id).rsplit(".", 1)[1]]

    def data_url(self, image_id):
        return "data:%s;base64,%s" % (self.mime(image_id), base64.b64encode(self.path(image_id).read_bytes()).decode())

    def to_model(self, messages):
        """Messages as the backend wants them: `images` ids become image_url parts after the text."""
        out = []
        for m in messages:
            ids = m.get("images") if isinstance(m, dict) else None
            if not ids:
                out.append({k: v for k, v in m.items() if k != "images"} if isinstance(m, dict) else m)
                continue
            parts = [{"type": "text", "text": m["content"]}] if m.get("content") else []
            for image_id in ids:
                try:
                    parts.append({"type": "image_url", "image_url": {"url": self.data_url(image_id)}})
                except KeyError:
                    parts.append({"type": "text", "text": "[an attached image is no longer available]"})
            out.append(dict({k: v for k, v in m.items() if k != "images"}, content=parts))
        return out

    def gc(self, referenced):
        """Remove image files no chat refers to, once they are older than the grace period."""
        if not self.dir.is_dir():
            return
        cutoff = time.time() - GRACE_S
        for p in self.dir.iterdir():
            try:
                if p.name not in referenced and p.stat().st_mtime < cutoff:
                    p.unlink()
            except OSError:
                pass

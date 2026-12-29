"""Where harness-web keeps its state: everything under one data directory (/data in the container).

Settings, chats, chat images, Strata overrides, the layout widths, the SSH known_hosts file and the copy of
the SSH key all live here, so they survive recreating the container. Files that can hold a secret (settings,
chats, Strata overrides) are written mode 600. HARNESS_DATA points elsewhere for tests and local runs.
"""

import os
from pathlib import Path

APP = Path(__file__).resolve().parent
STATIC = APP / "static"
STRATA_PROFILES = APP / "strata-profiles"


def _dir():
    return Path(os.environ.get("HARNESS_DATA") or "/data")


DATA = _dir()
SETTINGS_FILE = DATA / "settings.json"
CHATS_FILE = DATA / "chats.json"
IMAGES_DIR = DATA / "chat-images"
LAYOUT_FILE = DATA / "ui-layout.json"
STRATA_OVERRIDES = DATA / "strata-overrides.json"
SSH_DIR = DATA / "ssh"
KNOWN_HOSTS = SSH_DIR / "known_hosts"
SSH_KEY = SSH_DIR / "id_key"          # the entrypoint copies the mounted key here, mode 600
SKILLS_HOME = DATA / "home"           # HOME for skill scripts (uv's cache and friends)


def ensure_dirs():
    for d in (DATA, SSH_DIR, SKILLS_HOME, IMAGES_DIR):
        d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(str(DATA), 0o700)
        os.chmod(str(SSH_DIR), 0o700)
        os.chmod(str(SKILLS_HOME), 0o700)
    except OSError:
        pass

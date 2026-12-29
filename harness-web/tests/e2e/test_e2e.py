"""Browser end-to-end tests (Playwright, a development-only dependency).

    pip install playwright && python3 -m playwright install chromium
    python3 -m unittest discover -s tests/e2e -t . -v

They drive the real UI in a real browser against the real server.py in API-only mode, talking to
the fake backend: login, every tab, a streamed chat with a tool call, Stop, switching chats
mid-reply, history after a reload, image attach, the folder picker, settings save/reset, dark
mode and a phone-width layout. Profile settings (an SSH-mode feature) get their own SSH-mode
server at the bottom of this file.
"""

import os
import sys
import unittest
from pathlib import Path

E2E = Path(__file__).resolve().parent
TESTS = E2E.parent
sys.path.insert(0, str(TESTS))

from helpers import Env, FakeBackend, Server  # noqa: E402

from playwright.sync_api import sync_playwright  # noqa: E402

PASSWORD = "e2e-password"


def setUpModule():
    global _playwright, _browser, _backend, _env, _server, _base
    _playwright = sync_playwright().start()
    _browser = _playwright.chromium.launch(headless=True)
    _backend = FakeBackend(vision=True)
    _env = Env(HARNESS_PASSWORD=PASSWORD, HARNESS_MODE="api", HARNESS_API_URL=_backend.url)
    _server = Server(_env, port=None)
    _base = _server.base
    # A folder the model may read, with a file in it for list_files to find.
    proj = Path(_env.ws) / "e2e-proj"
    proj.mkdir(exist_ok=True)
    (proj / "notes.txt").write_text("hello from the workspace")
    global _proj
    _proj = proj


def tearDownModule():
    for obj in (_browser, _server, _backend):
        try:
            obj.stop() if hasattr(obj, "stop") else obj.close()
        except Exception:
            pass
    _playwright.stop()
    _env.cleanup()


class E2ETest(unittest.TestCase):
    def setUp(self):
        # A fresh browser context per test: its own cookie jar, so each test signs in cleanly.
        self.context = _browser.new_context()
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.login()

    def login(self):
        self.page.goto(_base + "/login")
        self.page.fill("#pw", PASSWORD)
        self.page.click("#go")
        self.page.wait_for_url(_base + "/")
        self.page.wait_for_selector("#tabs")

    def tab(self, name):
        self.page.click('#tabs [data-tab="%s"]' % name)
        self.page.wait_for_selector("#tab-%s.active" % name)

    # -- the required scenarios --
    def test_login_and_all_tabs(self):
        # Landing after login is the Chat tab; every tab renders.
        self.assertTrue(self.page.is_visible("#tab-chat.active"))
        for name in ("dashboard", "settings", "bench", "logs"):
            self.tab(name)
            self.assertTrue(self.page.is_visible("#tab-%s.active" % name), name)
        # API mode: the dashboard says the SSH-only controls are off, with the reason.
        self.tab("dashboard")
        self.assertTrue(self.page.is_visible("#dash-api-note"))
        self.assertTrue(self.page.is_disabled("#btn-start"))

    def pick_workspace_root(self):
        """Open the folder picker and choose the workspace root (the only folder offered)."""
        self.page.click("#p-folder-pick")
        self.page.wait_for_selector("#folder-modal:not(.hidden)")
        self.page.wait_for_selector("#fb-list li", timeout=10000)
        self.page.click("#fb-list li")        # descend into the root so it can be chosen
        self.page.wait_for_selector("#fb-pick:not([disabled])", timeout=10000)
        self.page.click("#fb-pick")
        self.page.wait_for_selector("#folder-modal.hidden", state="attached")

    def test_streamed_chat_with_tool_call(self):
        self.tab("chat")
        # Give the chat a folder through the picker so list_files has something to read.
        self.pick_workspace_root()
        self.page.fill("#chat-text", "USE TOOL list_files please")
        self.page.click("#chat-send")
        # A tool line appears and finishes, then the reply streams in.
        self.page.wait_for_selector(".msg.assistant .tool", timeout=15000)
        self.page.wait_for_selector(".msg.assistant .tool[data-done='1']", timeout=15000)
        self.page.wait_for_function(
            "() => document.querySelectorAll('.msg.assistant .md').length && "
            "document.querySelector('.msg.assistant .md').textContent.includes('fake backend reply')",
            timeout=15000)
        # The stats line is there once the reply finishes.
        self.page.wait_for_selector(".msg.assistant .meta", timeout=15000)

    def test_stop_button(self):
        self.tab("chat")
        self.page.fill("#chat-text", "SLOW hello")
        self.page.click("#chat-send")
        # Stop replaces Send while a reply generates.
        self.page.wait_for_selector("#chat-stopgen:not(.hidden)", timeout=10000)
        self.page.click("#chat-stopgen")
        self.page.wait_for_selector("#chat-send:not(.hidden)", timeout=10000)

    def test_switch_chats_during_reply(self):
        self.tab("chat")
        self.page.fill("#chat-text", "SLOW first chat message")
        self.page.click("#chat-send")
        self.page.wait_for_selector("#chat-stopgen:not(.hidden)", timeout=10000)
        # Look at another chat while the first is still replying: it keeps going in the background.
        self.page.click("#chat-new")
        self.page.wait_for_selector("#chat-log .msg", state="detached", timeout=5000)
        # The first chat is marked "replying" in the history, and Send here waits for it.
        self.page.wait_for_selector("#hist-list li.gen", timeout=10000)
        self.assertTrue(self.page.is_disabled("#chat-send"))

    def test_history_after_reload(self):
        self.tab("chat")
        self.page.fill("#chat-text", "a message to remember")
        self.page.click("#chat-send")
        self.page.wait_for_selector(".msg.assistant .meta", timeout=15000)
        # Wait for the save to land, then reload and confirm the chat is in the history.
        self.page.wait_for_selector("#hist-list li", timeout=10000)
        self.page.reload()
        self.page.wait_for_selector("#tabs")
        self.page.wait_for_selector("#hist-list li", timeout=10000)
        titles = self.page.eval_on_selector_all("#hist-list li .t div:first-child",
                                                "els => els.map(e => e.textContent)")
        self.assertTrue(any("a message to remember" in t for t in titles), titles)

    def test_image_attach(self):
        self.tab("chat")
        # The vision fake is running, so the attach button is enabled.
        self.page.wait_for_function("() => !document.getElementById('chat-image').disabled", timeout=10000)
        # A tiny PNG, attached through the file input.
        import base64
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
        tmp = Path(_env.dir) / "attach.png"
        tmp.write_bytes(png)
        self.page.set_input_files("#chat-file", str(tmp))
        # The thumbnail strip shows the attachment once it is uploaded.
        self.page.wait_for_selector("#chat-attach .thumb", timeout=10000)

    def test_folder_picker_navigation(self):
        self.tab("chat")
        self.page.click("#p-folder-pick")
        self.page.wait_for_selector("#folder-modal:not(.hidden)")
        # The workspace root is listed; opening it shows the subfolder.
        self.page.wait_for_selector("#fb-list li", timeout=10000)
        self.page.click("#fb-list li")
        # The browse is an API call: wait for the subfolder to actually appear.
        self.page.wait_for_function(
            "() => [...document.querySelectorAll('#fb-list li')].some(e => e.textContent.includes('e2e-proj'))",
            timeout=10000)
        names = self.page.eval_on_selector_all("#fb-list li", "els => els.map(e => e.textContent)")
        self.assertTrue(any("e2e-proj" in n for n in names), names)
        self.page.click("#fb-cancel")
        self.page.wait_for_selector("#folder-modal.hidden", state="attached")

    def test_web_search_settings_save(self):
        self.tab("settings")
        self.page.fill("#ws-url", "http://192.168.1.144:8080/search")
        self.page.click("#ws-save")
        self.page.wait_for_function("() => document.getElementById('ws-msg').textContent.includes('Saved')",
                                    timeout=10000)
        # The value survives a reload (it was saved to /data).
        self.page.reload()
        self.page.wait_for_selector("#tabs")
        self.tab("settings")
        self.assertEqual(self.page.input_value("#ws-url"), "http://192.168.1.144:8080/search")

    def test_connection_settings_save(self):
        self.tab("settings")
        try:
            self.page.fill("#cfg-api-url", "http://127.0.0.1:9999")
            self.page.click("#cfg-save")
            self.page.wait_for_function("() => ['Saved.', 'Connected.'].includes(document.getElementById('cfg-msg').textContent)",
                                        timeout=10000)
        finally:
            # Always point back at the real backend so later tests are unaffected.
            self.page.fill("#cfg-api-url", _backend.url)
            self.page.click("#cfg-save")
            self.page.wait_for_function("() => document.getElementById('cfg-msg').textContent === 'Saved.'",
                                        timeout=10000)

    def test_dark_mode_and_phone_width(self):
        # Dark mode follows the OS setting; emulate it and confirm the palette changes.
        self.page.emulate_media(color_scheme="dark")
        self.tab("chat")
        bg = self.page.evaluate("() => getComputedStyle(document.body).backgroundColor")
        self.page.emulate_media(color_scheme="light")
        light_bg = self.page.evaluate("() => getComputedStyle(document.body).backgroundColor")
        self.assertNotEqual(bg, light_bg)
        # Phone width: the layout collapses (the side panel is hidden under 640px).
        self.page.set_viewport_size({"width": 390, "height": 780})
        self.page.wait_for_timeout(200)
        self.assertFalse(self.page.is_visible("#rs-side"))
        # The message box is still usable.
        self.assertTrue(self.page.is_visible("#chat-text"))

    def test_logout(self):
        self.page.click("#hdr-logout")
        self.page.wait_for_url("**/login")
        # The session is gone: the API refuses now.
        self.page.goto(_base + "/api/config")
        self.assertIn("not signed in", self.page.content())


class SshModeProfileSettingsE2ETest(unittest.TestCase):
    """Profile settings save/reset is an SSH-mode feature; it gets its own server + fake ssh."""

    def setUp(self):
        from helpers import fake_ssh_env
        self.env = Env(HARNESS_PASSWORD=PASSWORD, HARNESS_MODE="ssh", HARNESS_SSH_HOST="fake@host")
        fake_ssh_env(self.env)
        self.server = Server(self.env)
        self.context = _browser.new_context()
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.addCleanup(self.server.stop)
        self.addCleanup(self.env.cleanup)
        self.page.goto(self.server.base + "/login")
        self.page.fill("#pw", PASSWORD)
        self.page.click("#go")
        self.page.wait_for_url(self.server.base + "/")
        self.page.wait_for_selector("#tabs")

    def test_profile_settings_save_and_reset(self):
        self.page.click('#tabs [data-tab="settings"]')
        self.page.wait_for_selector("#tab-settings.active")
        # Wait for the profiles (from the fake ssh) to load, then pick the vision profile.
        self.page.wait_for_function("() => document.getElementById('set-profile').options.length > 0",
                                    timeout=10000)
        self.page.select_option("#set-profile", "vision")
        self.page.wait_for_selector("#set-form .field", timeout=10000)
        # Change Context size (CTX — a fixed choice list, so a <select>) and save.
        self.page.select_option("#set-form [name='CTX']", "32768")
        self.page.click("#set-save")
        self.page.wait_for_function("() => document.getElementById('set-msg').textContent.includes('Saved')",
                                    timeout=10000)
        # The field is now marked custom.
        self.page.wait_for_selector("#set-form .field.changed", timeout=10000)
        # Reset back to defaults; accept the confirmation dialog.
        self.page.on("dialog", lambda d: d.accept())
        self.page.click("#set-reset")
        self.page.wait_for_function("() => !document.querySelector(\"#set-form .field.changed\")",
                                    timeout=10000)


if __name__ == "__main__":
    unittest.main()

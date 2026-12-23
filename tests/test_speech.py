import json
import shutil
import subprocess
import unittest
from pathlib import Path

SPEECH = Path(__file__).resolve().parent.parent / "harness-ui" / "static" / "speech.js"
RUN = """
const S = require(process.argv[1]), text = JSON.parse(process.argv[2]), step = +process.argv[3], out = [];
const r = S.reader((s) => out.push(s));
for (let i = step; i < text.length; i += step) r.feed(text.slice(0, i));
r.end(text);
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class SpeechTextTest(unittest.TestCase):
    def check_said(self, text, want):
        # The same sentences come out however the reply is cut into chunks.
        for step in (1, 3, 7, 10 ** 6):
            out = subprocess.run(["node", "-e", RUN, str(SPEECH), json.dumps(text), str(step)],
                                 capture_output=True, text=True, check=True).stdout
            self.assertEqual(json.loads(out), want, "step %d" % step)

    def test_sentences(self):
        self.check_said("It is sunny today. Bring a hat! Is that all? Yes",
                        ["It is sunny today.", "Bring a hat!", "Is that all?", "Yes"])

    def test_abbreviations_and_numbers(self):
        self.check_said("Ask Dr. Smith about version 3.5 of it. Then call back.",
                        ["Ask Dr. Smith about version 3.5 of it.", "Then call back."])

    def test_code_and_tables_are_skipped(self):
        self.check_said("Run this:\n```bash\necho hi. there\n```\nDone now.\n\n| a | b |\n|---|---|\n| 1. x | 2 |\n\nEnd.",
                        ["Run this:", "Done now.", "End."])

    def test_unclosed_code_is_skipped(self):
        self.check_said("Here:\n```\nx = 1. y = 2", ["Here:"])

    def test_markdown(self):
        self.check_said("## The **big** one\n- see [the docs. Really](https://e.com/a_b) now\n- `snake_case` stays\n1. *First* item\n---\n",
                        ["The big one", "see the docs. Really now", "snake_case stays", "1. First item"])

    def test_urls_images_emoji(self):
        self.check_said("\u2705 See https://example.com/x for it.\n![pic](https://e.com/p.png)\nBye \U0001f44b", ["See for it.", "Bye"])

    def test_russian(self):
        self.check_said("\u0417\u0430\u0432\u0442\u0440\u0430 \u0434\u043e\u0436\u0434\u044c. \u0412\u043e\u0437\u044c\u043c\u0438 \u0437\u043e\u043d\u0442.",
                        ["\u0417\u0430\u0432\u0442\u0440\u0430 \u0434\u043e\u0436\u0434\u044c.", "\u0412\u043e\u0437\u044c\u043c\u0438 \u0437\u043e\u043d\u0442."])


if __name__ == "__main__":
    unittest.main()

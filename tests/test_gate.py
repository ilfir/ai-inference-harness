"""Start gate: a lone stale-cache 'free memory' failure is tolerated, anything else blocks (stdlib only)."""

import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

from harness import __main__ as cli
from harness import preflight

OK = (preflight.PASS, "port", "8080")
MEM = (preflight.FAIL, "free memory", "26 GB available, 42 GB needed")
SHARD = (preflight.FAIL, "model files", "missing")
BIG = (preflight.WARN, "large processes", "strata (pid 1, 47 GB)")


def gate(results):
    with mock.patch.object(preflight, "run", return_value=results), redirect_stdout(io.StringIO()):
        return cli._gate(object(), False)


class GateTests(unittest.TestCase):
    def test_all_pass(self):
        self.assertTrue(gate([OK]))

    def test_free_memory_alone_is_tolerated(self):
        self.assertTrue(gate([OK, MEM]))

    def test_free_memory_with_big_process_blocks(self):
        self.assertFalse(gate([OK, MEM, BIG]))

    def test_other_failure_blocks(self):
        self.assertFalse(gate([OK, MEM, SHARD]))
        self.assertFalse(gate([SHARD]))


if __name__ == "__main__":
    unittest.main()

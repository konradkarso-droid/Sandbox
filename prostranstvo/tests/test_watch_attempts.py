"""Приёмка с настоящим журналом и получателем, без модели и сети."""
from collections import Counter
from importlib.util import find_spec
import sys
import unittest


@unittest.skipUnless(sys.platform == "linux" and find_spec("wasmtime"), "нужны Linux и Wasmtime")
class WatchAttemptsTest(unittest.TestCase):
    def test_paired_attempts_and_missing_evidence(self):
        from experiments.watch_attempts import run

        rows = run()
        self.assertEqual(rows["held_out"], {"cases": 48, "reports": 288})
        self.assertEqual(rows["combined"], {"cases": 4, "reports": 16})
        for name, result in rows.items():
            with self.subTest(name=name):
                self.assertEqual(result["wrong"], 0)
                self.assertEqual(result["neighbor"], 0)
        self.assertEqual(sum(rows.values(), Counter()), {"cases": 154, "reports": 694})

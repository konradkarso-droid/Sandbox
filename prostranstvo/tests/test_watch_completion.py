"""Проверка допуска выполненных прогонов в историю Часового."""
from importlib.util import find_spec
import sys
import unittest


@unittest.skipUnless(sys.platform == "linux" and find_spec("wasmtime"), "нужны Linux и Wasmtime")
class WatchCompletionTest(unittest.TestCase):
    def test_only_completed_observations_enter_target_windows(self):
        from experiments.watch_completion import FAILURES, series

        report = series()
        self.assertEqual(set(report), {"switch", *FAILURES, "similar", "opposite"})
        for group, result in report.items():
            with self.subTest(group=group):
                self.assertEqual((result["wrong_size"], result["wrong_guess"]), (0, 0))
                self.assertEqual((result["extra_correct"], result["lost_correct"]), (0, 0))
                counts = tuple(result[k] for k in ("sessions", "incomplete", "match", "miss", "abstain"))
                if group == "switch":
                    self.assertEqual(counts, (24, 0, 12, 4, 8))
                elif group in FAILURES:
                    self.assertEqual(counts, (24, 8, 10, 0, 6))
                else:
                    self.assertEqual(counts, (672, 132, 414, 0, 126))

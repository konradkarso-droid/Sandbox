"""Смена текущего прогона и раздельный прогноз с настоящей подготовкой сеанса."""
from importlib.util import find_spec
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


@unittest.skipUnless(sys.platform == "linux" and find_spec("wasmtime"), "нужны Linux и Wasmtime")
class WatchCycleTest(unittest.TestCase):
    def test_change_during_wait_and_mixed_contexts(self):
        from experiments import watch_cycle as lab

        report = lab.run()
        self.assertEqual(set(report["handover"]), {"same", "away", "switch", "restart", "finish"})
        for group, result in report["handover"].items():
            with self.subTest(group=group):
                self.assertEqual(result, {"cases": 12, "wrong": 0})
        predictions = report["predictions"]
        self.assertEqual(set(predictions), {"same", *lab.VARIANTS[1:], "held_out"})
        for group, result in predictions.items():
            with self.subTest(group=group):
                self.assertEqual((result["wrong_size"], result["wrong_guess"]), (0, 0))
                expected = {"same": (24, 12, 4, 8), "held_out": (336, 210, 0, 126)}.get(group, (20, 8, 0, 12))
                self.assertEqual(tuple(result[k] for k in ("sessions", "match", "miss", "abstain")), expected)
        self.assertEqual(report["pressure"], dict(after_loss=(3, True), cold=128, slots=8,
                                                  returned=(0, None), restart=(0, None)))

    def test_target_changes_preserve_consent_and_the_selected_snapshot(self):
        from experiments.watch_targets import paired

        counts = paired()
        self.assertEqual(counts, {"sessions": 40, "refused": 40, "match": 16, "miss": 0, "abstain": 24,
                                  "wrong_size": 0, "wrong_guess": 0})

    def test_no_scope_before_consent_or_without_preview(self):
        from experiments.watch_cycle import launch, local_app

        with tempfile.TemporaryDirectory() as work, local_app(Path(work)) as (app, agent):
            with patch.object(app, "_watch_scope", wraps=app._watch_scope) as scope:
                launch(app, agent, "base", True, stale=True)
                launch(app, agent, "base", True, previewed=False)
                scope.assert_not_called()
                self.assertEqual(launch(app, agent, "base", True), (0, None))
                scope.assert_called_once()

    def test_scope_is_local_and_tracks_the_model_reference(self):
        from app.runner import Settings
        from app.weights import Reference
        from experiments.watch_cycle import local_app

        with tempfile.TemporaryDirectory() as work:
            settings = Settings("сомкнутый", words="synthetic", model_integrity=Reference("0" * 64, 10))
            with local_app(Path(work)) as (app, _):
                first = app._watch_scope(settings, b"stub", None)
                self.assertEqual(len(first), 32)
                self.assertEqual(first, app._watch_scope(settings, b"stub", None))
                settings.model_integrity = Reference("1" * 64, 10)
                self.assertNotEqual(first, app._watch_scope(settings, b"stub", None))
            settings.model_integrity = Reference("0" * 64, 10)
            with local_app(Path(work)) as (other, _):
                self.assertNotEqual(first, other._watch_scope(settings, b"stub", None))

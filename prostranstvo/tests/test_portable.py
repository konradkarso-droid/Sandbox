import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from portable import broker, chain, package, worker


ORDER = b'["INT1",7,[["MULTIPLY",3],["ADD",5]]]'


# Добавлена проверка сообщений обмена в штатном коде экрана.
class WatchDisplayTest(unittest.TestCase):
    def test_watch_display_offline(self):
        import shutil
        import subprocess
        if not shutil.which("node"):
            self.skipTest("для проверки экрана нужен Node.js")
        subprocess.run(["node", Path(__file__).with_name("watch_display.js")], check=True, timeout=15)


class PortableTest(unittest.TestCase):
    def test_batch_is_one_process_without_oracles(self):
        raw = b'["CALC1","ab*c+d-",[[12,3,5,2],[17,5,3,4]]]'
        self.assertEqual(chain.apply(chain.decode(raw)), [39, 84])
        with patch.object(sys, "platform", "linux"), patch("portable.broker.linux",
                return_value=(0, b'["CALC1",[39,84]]')) as launch:
            self.assertEqual(broker.execute(raw), [39, 84])
            launch.assert_called_once_with(raw)
        self.assertEqual(chain.apply(chain.decode(b'["CALC1","abc--",[[3,5,4]]]')), [2])
        self.assertEqual(chain.apply(chain.decode(b'["CALC1","ab*cd**",[[100,-100,100,100]]]')), [-100000000])

    def test_malformed_calculator_never_starts(self):
        import json
        cases = [(expr, [[1, 2, 3]]) for expr in
                 ("", "ab+c", "+abc-", "ab-a+", "abd*+", "ab*c/", "ab c+", "abc+++", None)]
        cases += [("ab*c+", rows) for rows in
                  ([], [[1, 2]], [[1, 2, 3, 4]], [[1, 2, True]], [[1, 2, -101]], [[2, 3, 4]]*2,
                   [[1, 2, 3.0]], [[i, 0, 0] for i in range(17)], [[[1, 2, 3], 5]])]
        with patch.object(sys, "platform", "linux"), patch("portable.broker.linux") as launch:
            for expr, rows in cases:
                with self.subTest(expr=expr, rows=rows), self.assertRaises(ValueError):
                    broker.execute(json.dumps(["CALC1", expr, rows]).encode())
            launch.assert_not_called()

    def test_calculator_reply_is_complete_and_typed(self):
        raw = b'["CALC1","abc*+",[[1,2,3]]]'
        for out in (b'["INT1",7]', b'["CALC1",7]', b'["CALC1",[7,8]]',
                    b'["CALC1",[]]', b'["CALC1",[true]]', b'["CALC1",[1000001]]'):
            with self.subTest(out=out), patch.object(sys, "platform", "linux"), \
                    patch("portable.broker.linux", return_value=(0, out)), self.assertRaises(RuntimeError):
                broker.execute(raw)

    def test_stock_order_and_refusal(self):
        raw = b'["STOCK1",9,[-11,8,-17,-1,7]]'
        self.assertEqual(chain.apply(chain.decode(raw)), [-1, 17, 0, -1, 7])
        self.assertEqual(chain.apply(chain.decode(b'["STOCK1",9,[8,-11]]')), [17, 6])
        with self.assertRaises(ValueError):
            chain.apply(chain.decode(b'["STOCK1",2147483647,[1]]'))
        with patch.object(sys, "platform", "linux"), patch("portable.broker.linux",
                return_value=(0, b'["STOCK1",[-1,17,0,-1,7]]')) as launch, \
                patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw))), \
                patch.object(sys, "stdout", io.StringIO()) as output:
            self.assertEqual(broker.main(["--run"]), 0)
            self.assertEqual(output.getvalue(), "STOCK1 -1 17 0 -1 7\n")
            launch.assert_called_once_with(raw)

    def test_stock_invalid_order_or_reply(self):
        import json
        with patch.object(sys, "platform", "linux"), patch("portable.broker.linux") as launch:
            for initial, moves in [(-1, [1]), (True, [1]), (2**31, [1]), (0, []), (0, [1]*17),
                                   (0, [0]), (0, [False]), (0, ["x"]), (0, [-2**31]), (0, [2**31])]:
                with self.assertRaises(ValueError):
                    broker.execute(json.dumps(["STOCK1", initial, moves]).encode())
            launch.assert_not_called()
            for reply in (b'["CALC1",[1]]', b'["STOCK1",[]]', b'["STOCK1",[1,1]]',
                          b'["STOCK1",[true]]', b'["STOCK1",[-2]]', b'["STOCK1",[2147483648]]'):
                launch.return_value = (0, reply)
                with self.assertRaises(RuntimeError):
                    broker.execute(b'["STOCK1",0,[1]]')

    def test_repeat_formula_uses_original_inputs(self):
        for raw, expected in (
                (b'["CALC2","aa*b*c+",[[4,3,7],[-4,3,7],[0,2,7]]]', [55, 55, 7]),
                (b'["CALC2","aa*b*c+d-",[[4,3,7,5],[-3,2,6,9]]]', [50, 15]),
                (b'["CALC2","ab-cd+a-*",[[2,5,4,8]]]', [-30]),
                (b'["CALC2","ab*c*d*a-",[[100,100,100,-100]]]', [-100000100])):
            self.assertEqual(chain.apply(chain.decode(raw)), expected)
        raw = b'["CALC2","aa*b*c+",[[4,3,7]]]'
        with patch.object(sys, "platform", "linux"), patch("portable.broker.linux",
                return_value=(0, b'["CALC2",[55]]')) as launch:
            self.assertEqual(broker.execute(raw), [55])
            launch.assert_called_once_with(raw)
            for bad in (b'["CALC1",[55]]', b'["CALC2",[]]', b'["CALC2",[true]]',
                        b'["CALC2",[2147483648]]', b'["CALC2",[100000001]]'):
                launch.return_value = (0, bad)
                with self.assertRaises(RuntimeError):
                    broker.execute(raw)

    def test_repeat_bad_shapes_and_overflow_stop_before_launch(self):
        import json
        with patch.object(sys, "platform", "linux"), patch("portable.broker.linux") as launch:
            for expr in ("aa*b*c*d*", "ab+c+", "ab+c+d+", "aa*a*b+", "aa*b*b+c+", "a+b*c*a",
                         "aa*b*c/", "aa*b*d+", "aab*c++-", "aa*b*c+e-", "Aab*c++", None):
                with self.subTest(expr=expr), self.assertRaises(ValueError):
                    row = [1] * (4 if expr and len(expr) == 9 else 3)
                    broker.execute(json.dumps(["CALC2", expr, [row]]).encode())
            for rows in ([], [[1,2,3,4]], [[1,2,True]], [[0,-101,1]], [[1,2,3]] * 2,
                         [[i,0,1] for i in range(17)]):
                with self.assertRaises(ValueError):
                    broker.execute(json.dumps(["CALC2", "aa*b*c+", rows]).encode())
            with self.assertRaises(ValueError):
                broker.execute(b'["CALC1","aa*b*c+",[[4,3,7,4]]]')
            launch.assert_not_called()

    def test_examples(self):
        for raw, expected in ((ORDER, 26),
                              (b'["INT1",7,[["SUBTRACT",10],["CLAMP",-1,3]]]', -1),
                              (b'["INT1",-2147483648,[["MULTIPLY",-1]]]', -2147483648),
                              (b'["INT1",2147483647,[["ADD",1],["CLAMP",-3,3]]]', -3)):
            self.assertEqual(chain.apply(chain.decode(raw)), expected)

    def test_bad_orders_do_not_reach_platform_code(self):
        invalid = [b"", b"{}", b'["INT1",3,[]]', b'["INT1",3,[["OTHER",2]]]',
                   b'["INT1",3,[["ADD",true]]]', b'["INT1",3,[["ADD",1,2]]]',
                   b'["INT1",3,[["CLAMP",4,4]]]', b'["INT1",3,[["ADD",1000]]]',
                   b'["INT1",2147483648,[["ADD",1]]]', b'["INT1",0,[["ADD",0],["ADD",0],["ADD",0],["ADD",0],["ADD",0]]]',
                   b'["INT1",false,[["ADD",1]]]', ORDER + ORDER, b" "*1025]
        with patch.object(sys, "platform", "linux"), patch("portable.broker.linux") as launch:
            for raw in invalid:
                with self.subTest(raw=raw[:60]), self.assertRaises(ValueError):
                    broker.execute(raw)
            launch.assert_not_called()

    def test_no_retry_after_failure_or_invalid_output(self):
        for code, out in ((0, b'["INT1",true]'), (0, b'["INT1",0,1]'), (2, b'["INT1",26]'),
                          (0, b"[]"), (0, b"0"*257), (2, b'["BLOCK","child"]')):
            with patch.object(sys, "platform", "linux"), patch("portable.broker.linux",
                    return_value=(code, out)) as launch, self.assertRaises(RuntimeError):
                try:
                    broker.execute(ORDER)
                finally:
                    launch.assert_called_once()

    def test_no_platform_fallback(self):
        with patch.object(sys, "platform", "other"), patch("subprocess.run") as start:
            with self.assertRaises(RuntimeError):
                broker.execute(ORDER)
            start.assert_not_called()

    def test_no_task_after_failed_probe(self):
        with patch("portable.worker.probes", return_value="loopback"), patch("portable.worker.chain.apply") as work, \
                patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(worker.main(), 2)
            work.assert_not_called()

    def test_corrupt_python_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "python.zip"
            archive.write_bytes(b"bad")
            target = Path(tmp) / "out"
            with self.assertRaises(ValueError):
                package.assemble(target, archive)
            self.assertFalse(target.exists())


class ProbeTest(unittest.TestCase):
    def test_select_by_unique_uuid_both_orders(self):
        from portable.accelerator import select, RTX
        a = ("Quadro P2000", "GPU-12345678-abcd-1234-abcd-012345678901", 1)
        b = (RTX, "GPU-23456789-abcd-1234-abcd-012345678901", 2)
        for cards in ([a, b], [b, a], [b]):
            self.assertEqual(select(cards), b[1:])
        for cards in ([], [a], [b, b], [(RTX, "0", 2)], [(RTX+" Ti", b[1], 3)]):
            with self.assertRaises(RuntimeError):
                select(cards)

    def test_missing_sensor_and_emergency(self):
        from portable.accelerator import thermal
        thermal(0, None, None)
        thermal(0, 40, 82)
        for status in [(0x20, None, None), (0x40, 52, None), (0, 83, 83)]:
            with self.assertRaisesRegex(RuntimeError, "HEAT"):
                thermal(*status)

    def test_weights_are_local_only_and_cannot_supply_a_prompt(self):
        import json
        from portable.falcon import parse
        path = r"C:\Моя папка\модель.gguf"
        args = ["FALCON1", path, 1048576, "1"*64]
        encode = lambda x: json.dumps(x, ensure_ascii=False).encode()
        self.assertEqual(parse(encode(args)), tuple(args[1:]))
        for name in [r"\\server\share\m.gguf", r"C:\x\..\m.gguf", "C:m.gguf",
                     r"C:\x:stream.gguf", "a.txt", "a\0.gguf"]:
            with self.assertRaises(ValueError):
                parse(encode([args[0], name, *args[2:]]))
        for bad in [args+["prompt"], args[:2]+[True, args[3]], args[:3]+["bad"], [*args[:2], 11<<30, args[3]]]:
            with self.assertRaises(ValueError):
                parse(encode(bad))
        with self.assertRaises(ValueError):
            chain.decode(encode(args))

    def test_changed_image_and_stop(self):
        from portable.falcon import transfer
        with self.assertRaisesRegex(RuntimeError, "FILE"):
            transfer(io.BytesIO(b"changed"), "1"*64, lambda: None)
        def stop():
            raise RuntimeError("TIME")
        with self.assertRaisesRegex(RuntimeError, "TIME"):
            transfer(io.BytesIO(b"data"), "1"*64, stop)

    def test_generation_is_bounded_and_device_specific(self):
        from portable.falcon import response
        self.assertEqual(response(0, b"FALCON1 RTX3060 8\r\n"), "FALCON1 RTX3060 8")
        for reply in [b"FALCON1 CPU 1\n", b"FALCON1 P2000 6\n", b"FALCON1 RTX3060 0\n",
                      b"FALCON1 RTX3060 9\n", b"FALCON1 RTX3060 1\nextra", b"", b"x"*257]:
            with self.assertRaises(RuntimeError):
                response(0, reply)
        with self.assertRaises(RuntimeError):
            response(2, b"FALCON1 RTX3060 8\n")

    @unittest.skipUnless(sys.platform == "win32", "Windows AppContainer")
    def test_tiny_real_generation_in_disposable_build(self):
        import subprocess
        from portable import build_probe
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            image = work / "image"
            package.assemble(image, engine=lambda d, t: build_probe.build(d, t, stories=True))
            self.assertFalse((image / "engine/ggml-cuda.dll").exists())
            sample = build_probe.fetch(work, build_probe.TEST_GGUF).rename(work / "малый пример.gguf")
            # No production GPU success marker in this temporary CPU test image.
            worker_path = image / "portable/worker.py"
            worker_path.write_text(worker_path.read_text(encoding="utf-8").replace(
                "FALCON1 RTX3060", "STORIES1 CPU"), encoding="utf-8")
            code = """
import os, sys
sys.path.insert(0, os.getcwd())
from portable.falcon import Trial, locked
from portable.isolated_win import windows
with locked(sys.argv[1], 1185376, sys.argv[2], lambda: None) as handle:
    trial = Trial(handle, "", lambda: None)
    status, out = windows(b'FALCON1', trial)
    print(status, out)
    assert status == 0 and out.strip() in [b'STORIES1 CPU %d' % i for i in range(1,9)]
"""
            subprocess.run([image / "runtime/python.exe", "-I", "-B", "-S", "-c", code,
                            sample, build_probe.TEST_GGUF[1]], cwd=image, check=True, timeout=90)


# Переносимая проверка Часового дополнена разделением истории задач и целей чтения.
class WatchPortableTest(unittest.TestCase):
    def test_missed_release_is_local_to_one_verified_request(self):
        from app.forge_watch import Proposal, Watch

        watch = Watch()
        trial = watch.begin("A", watch.preview("A", ()), (), "snapshot", cloud=False, custom=True)
        trial.observe(("snapshot",), [("инструмент", "files.publish", Proposal(3, "one"))])
        trial.missed_release("A", 3, "one", "APPROVED")
        trial.commit()
        self.assertEqual(trial.release_report("A", 3, "one", False)["stage"], "REQUESTED")
        trial.release("A", 3, "one", "APPROVED")
        trial.release("A", 3, "one", "CHECKED")
        for session, number, journal in [("B", 3, "one"), ("A", 4, "one"), ("A", 3, "two")]:
            trial.missed_release(session, number, journal, "CHANGED")
            self.assertEqual(trial.release_report("A", 3, "one", True)["stage"], "CHECKED")
        trial.missed_release("A", 3, "one", "CHANGED")
        self.assertEqual(trial.release_report("A", 3, "one", True)["stage"], "UNKNOWN")
        trial.release("A", 3, "one", "CHANGED")
        self.assertEqual(trial.release_report("A", 3, "one", True)["stage"], "CHANGED")

    def test_only_this_attempt_can_set_the_observed_outcome(self):
        from app.forge_watch import Proposal, Watch

        watch = Watch()
        trial = watch.begin("A", watch.preview("A", ()), (), "snapshot", cloud=False, custom=True)
        first, other = ("A", 1, "one"), ("A", 2, "two")
        trial.observe(("snapshot",), [("инструмент", "files.publish", Proposal(*key[1:]))
                                      for key in (first, other)])
        trial.commit()

        def stage(key):
            return trial.release_report(*key, True)["stage"]

        for key in (first, other):
            trial.record_release(*key, "APPROVED")
            trial.record_release(*key, "CHECKED")
        for session, number in (("other", 1), ("A", 3), ("A", True)):
            trial.unverified_download(session, number)
        self.assertEqual(stage(first), "CHECKED")
        record = trial.release
        for wrong in [None, (*other, "CHANGED"), (*first, "CHECKED"), ("B", 1, "one", "CHANGED")]:
            with patch.object(trial, "release", lambda *args: record(*wrong) if wrong else None):
                trial.record_release(*first, "CHANGED")
            self.assertEqual(stage(first), "UNKNOWN")
            self.assertEqual(stage(other), "CHECKED")
            trial.record_release(*first, "CHECKED")
            self.assertEqual(stage(first), "CHECKED")

        def interrupted(*args):
            record(*args)
            self.assertEqual(stage(first), "UNKNOWN")
            raise RuntimeError("прерванная запись")

        with patch.object(trial, "release", interrupted), self.assertRaises(RuntimeError):
            trial.record_release(*first, "APPROVED")
        trial.record_release(*first, "CHECKED")
        self.assertEqual(stage(first), "UNKNOWN")
        trial.record_release(*first, "APPROVED")
        trial.record_release(*first, "CHANGED")
        self.assertEqual(stage(first), "CHANGED")
        with patch.object(trial, "missed_release", side_effect=RuntimeError):
            trial.unverified_download("A", 1)
        self.assertEqual(stage(first), "UNKNOWN")
        self.assertEqual(stage(other), "CHECKED")

    def test_only_verified_observations_replace_forecast_history(self):
        from app.forge_watch import HISTORIES, WINDOW, Watch

        watch = Watch()
        entries = (("source", "version"),)

        def trial(key, *, custom=False, cloud=True):
            session = str(key)
            return watch.begin(session, watch.preview(session, entries), entries, "manifest",
                               cloud=cloud, custom=custom, scope=bytes([key]) * 32)

        def finish(key):
            row = trial(key)
            row.observe(("manifest",), [("инструмент", "files.read", 1)])
            row.commit()
            row.commit()

        for _ in range(WINDOW + 2):
            finish(0)
        self.assertEqual(trial(0).forecast.samples, WINDOW)
        self.assertIs(trial(0).forecast.expected, True)
        for unseen in (trial(1), trial(0, custom=True), trial(0, cloud=False)):
            self.assertEqual(unseen.forecast.samples, 0)
            self.assertIsNone(unseen.forecast.expected)
        for key in range(1, HISTORIES):
            finish(key)
        for key in range(HISTORIES, 2 * HISTORIES):
            bad = trial(key)
            bad.observe(("wrong",), [])
            bad.commit()
        self.assertEqual(trial(0).forecast.samples, WINDOW)
        finish(0)
        finish(HISTORIES)
        self.assertEqual(trial(1).forecast.samples, 0)
        self.assertEqual(trial(0).forecast.samples, WINDOW)

    def test_interrupted_contour_keeps_verified_request_but_never_trains(self):
        from app.forge_watch import HISTORIES, Proposal, Watch

        watch = Watch()

        def begin(index):
            name = str(index)
            entries = ((name, "version"),)
            return watch.begin(name, watch.preview(name, entries), entries, "manifest", cloud=False, custom=True)

        for index in [0, 0, *range(HISTORIES)]:
            trial = begin(index)
            trial.observe(("manifest",), [("инструмент", "files.read", 1)])
            trial.commit()
        for index in range(HISTORIES, 2 * HISTORIES):
            trial = begin(index)
            trial.observe(("manifest",), [("инструмент", "files.search", 1),
                                          ("инструмент", "files.publish", Proposal(3, "record"))])
            trial.commit(completed=False)
            trial.commit()
            self.assertTrue(trial.report()["actual"])
            self.assertEqual(trial.release_report(str(index), 3, "record", False),
                             {"after": "files.search", "stage": "REQUESTED"})
            self.assertEqual(begin(index).forecast.samples, 0)
        self.assertEqual(begin(0).forecast.samples, 3)
        self.assertIs(begin(0).forecast.expected, True)

    def test_forecast_follows_target_sets_in_mixed_streams(self):
        from experiments.watch_targets import series

        expected = {"switch": (24, 12, 4, 8), "unique": (24, 0, 0, 24),
                    "selected": (20, 8, 0, 12), "changed": (20, 8, 0, 12),
                    "mixed": (672, 546, 0, 126), "uniform": (672, 546, 0, 126)}
        report = series()
        self.assertEqual(set(report), set(expected))
        for group, result in report.items():
            with self.subTest(group=group):
                self.assertEqual((result["wrong_size"], result["wrong_guess"]), (0, 0))
                self.assertEqual(tuple(result[k] for k in ("sessions", "match", "miss", "abstain")),
                                 expected[group])

    def test_target_history_survives_renumbering_but_not_eviction(self):
        from app import forge_watch as fw
        from env.exchange import digest, input_manifest, pack_json

        watch = fw.Watch()

        def start(index, version):
            name = f"target-{index}"
            before = {name: b"old"}
            if version % 2:
                before["earlier"] = b"stable"
            key = watch.preview("job", fw.versions(input_manifest(before)))
            current = input_manifest({**before, name: bytes([version])})
            return watch.begin("job", key, fw.versions(current), digest(pack_json(current)),
                               cloud=False, custom=False)

        def finish(index, version):
            trial = start(index, version)
            trial.observe((trial.forecast.manifest,), [("инструмент", "files.search", 1 + version % 2)])
            trial.commit()
            self.assertIs(trial.report()["actual"], True)

        for version in range(3):
            finish(0, version)
        for index in range(1, fw.HISTORIES):
            finish(index, 0)
        for index, missing in enumerate((True, False)):
            failed = start(fw.HISTORIES + index, 1)
            failed.observe(() if missing else (start(0, 1).forecast.manifest,), [])
            failed.commit()
            self.assertFalse(failed.report()["verified"])
        self.assertEqual(start(0, 3).forecast.samples, 3)
        self.assertIs(start(0, 3).forecast.expected, True)
        finish(fw.HISTORIES, 0)
        self.assertEqual(start(0, 3).forecast.samples, 0)
        self.assertEqual(start(1, 3).forecast.samples, 1)

    def test_paired_watch_observations(self):
        from experiments import watch_offline as lab

        watch = lab.fw.Watch()
        for i, mode in enumerate(lab.MODES):
            active, inputs = lab.sample(watch, i, mode)
            off, control = lab.sample(None, i, mode)
            self.assertEqual(inputs, control)
            self.assertIsNone(off["watch"])
            self.assertEqual(active["watch"]["verified"], mode not in ("pending", "unknown"))
        # Для сравнения на машине запуска. Время не является условием прохождения.
        print("Watch benchmark", lab.cost())

    def test_owner_panel_offline(self):
        from shutil import which
        from experiments import watch_offline as lab

        if not which("node"):
            self.skipTest("Node required for renderWatch")
        panels = lab.render(lab.examples())
        self.assertEqual({name for name, row in panels.items() if row["warn"]},
                         {"pending", "unknown", "changed", "added", "removed"})
        self.assertEqual(panels["hidden"], dict(text="", warn=False, hidden=True))
        self.assertIn("Нет данных для сравнения", panels["off"]["text"])
        self.assertIn("Жду проверки журнала", panels["pending"]["text"])
        self.assertIn("Проверенного результата нет", panels["unknown"]["text"])
        for name in ("pending", "unknown", "removed"):
            self.assertNotIn("Чтение или поиск", panels[name]["text"])
        self.assertIn("Чтение или поиск — нет · промах", panels["miss"]["text"])
        self.assertIn("прогноз совпал", panels["unchanged"]["text"])
        changed = panels["changed"]["text"]
        self.assertIn("заменено 1", changed)
        self.assertIn("недостаточно данных", changed)
        self.assertIn("Чтение или поиск — да", changed)
        self.assertIn("Связь с содержимым файла не установлена", changed)


if __name__ == "__main__":
    unittest.main()

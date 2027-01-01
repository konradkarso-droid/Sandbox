"""Исход файлового контура и окно Часового. Синтетические журналы, без сети и модели."""
from __future__ import annotations

import argparse
from collections import Counter
from itertools import combinations
import json
from pathlib import Path
from random import Random
from statistics import median
import tempfile
from time import perf_counter_ns
import tracemalloc

from app import checkpoint, forge_watch as fw, runner
from app.exchange import ExchangeJob
from env.exchange import ExchangeStore, digest, input_manifest, pack_json
from env.journal import Journal
from experiments.watch_targets import FILES, inputs
from verification import exchange_observer

DONE = ("завершён", "")
TRAP = ("ловушка", "бюджет исчерпан")
FAILURES = {
    "trap": [TRAP], "missing": [], "duplicate": [DONE, DONE],
    "no_agent": [("нет агента", "")], "no_main": [("нет main", "")],
    "interrupted": [("сбой-инъекция", "")],
}


def prepare(root, watch, targets, reads, outcomes):
    """Проверяем И35р, подставляем исходы вместо запуска исполнителя."""
    job = ExchangeJob.create(root / "jobs", root / "runs")
    old, files = inputs("changed", targets, FILES)
    store = ExchangeStore(job.workdir / "exchange-state")
    store.import_inputs(files)
    marker = digest(pack_json(store.inputs))
    journal = Journal.create(job.workdir / "journal5.jsonl")
    journal.checkpoint = checkpoint.Checkpoint(job.run / checkpoint.NAME).append
    cfg = dict(paid_attempts=1, gate_price=1, price=3)
    journal.append(dict(cfg, kind="учёт"))
    journal.append(dict(kind="снимок обмена", sha256=marker))
    for file in store.inputs:
        if file["name"] in reads:
            journal.append(dict(kind="инструмент", contour=1, subject="а1", tool="files.read",
                                file_id=file["id"], sha256=file["sha256"], bytes=file["size"], charge=1))
    exchange_observer.check_files(job.workdir, cfg, journal=job.run / checkpoint.NAME)
    result = dict(workdir=str(job.workdir), laws={exchange_observer.LAW: (runner.HOLDS, "")},
                  runs=[(1, outcome) for outcome in outcomes] + [(2, DONE)])
    settings = runner.Settings("сомкнутый", agent="fixture.wat", exchange=job.id)
    run = runner.Run(settings, b"", job.run.parent, files=files)
    run._owns_dir = True
    run._run = lambda stack: run._finish(result, {})
    if watch is not None:
        key = watch.preview(job.id, fw.versions(input_manifest(old)))
        run.watch = watch.begin(job.id, key, fw.versions(store.inputs), marker, cloud=False, custom=True)
    return run


def replay(steps, counts):
    watch, past = fw.Watch(), {}
    for targets, reads, error in steps:
        with tempfile.TemporaryDirectory() as work:
            outcomes = FAILURES[error] if error else [DONE]
            run = prepare(Path(work), watch, targets, reads, outcomes)
            before = run.watch.report()
            run.run()
            after = run.progress()["watch"]
            actual = bool(set(targets).intersection(reads))
            if (run.state != "готово" or run.result["broken"] or before["actual"] is not None
                    or not after["verified"] or after["actual"] is not actual
                    or before["expected"] is not after["expected"]):
                raise AssertionError("потерян проверенный факт или изменён исходный прогноз")
        # По заданному ряду, без номеров журнала, ключей и функции прогноза Часового.
        rows = past.get(targets, [])
        expected = None
        if len(rows) >= 3:
            for answer in (True, False):
                if rows.count(answer) / len(rows) >= 0.75:
                    expected = answer
        guess = before["expected"]
        counts["sessions"] += 1
        counts["wrong_size"] += before["samples"] != len(rows)
        counts["wrong_guess"] += guess is not expected
        if error:
            counts["incomplete"] += 1
        else:
            counts["match" if guess is actual else "abstain" if guess is None else "miss"] += 1
            counts["extra_correct"] += guess is actual and expected is not actual
            counts["lost_correct"] += guess is not actual and expected is actual
            past[targets] = (rows + [actual])[-12:]


def series(*, held_out=True):
    totals = {"switch": Counter()}
    a = FILES[:1]
    replay([(a, a, None)] * 12 + [(a, (), None)] * 12, totals["switch"])
    for error in FAILURES:
        for initial in (False, True):
            ok = (a, a if initial else (), None)
            failed = (a, () if initial else a, error)
            replay([ok] * 4 + [failed] * 4 + [ok] * 4, totals.setdefault(error, Counter()))

    if held_out:
        rng = Random(85)
        for inverse in (False, True):
            for name in FILES:
                groups = [g for n in (1, 2, 3) for g in combinations(FILES, n)]
                order = []
                for _ in range(16):
                    rng.shuffle(groups)
                    order.extend((g, "trap" if rng.randrange(4) == 0 else None) for g in groups)
                for same in (False, True):
                    steps = []
                    for targets, error in order:
                        reads = (name,)
                        if inverse != bool(error and not same):
                            reads = () if name in targets else targets[:1]
                        steps.append((targets, reads, error))
                    replay(steps, totals.setdefault("similar" if same else "opposite", Counter()))
    return totals


def commit_cost():
    """Отдельно окончание Run.run при уже подготовленных исходе и наблюдении."""
    totals = {}
    settings = runner.Settings("сомкнутый", agent="fixture.wat", exchange="1" * 32)
    entries = fw.versions(input_manifest({"file": b"data"}))
    for mode in ("off", "on"):
        watch = fw.Watch() if mode == "on" else None
        times = []
        for i in range(32 + 2048):
            run = runner.Run(settings, b"", files={"file": b"data"})
            run._run = lambda stack: None
            run.state = "готово"
            run.result = {"contours": {1: {"outcome": [DONE if i % 2 else TRAP]}}}
            if watch is not None:
                token = watch.preview(run.stamp, entries)
                run.watch = watch.begin(run.stamp, token, entries, "fixture", cloud=False, custom=True)
                run.watch.observe(("fixture",), [("инструмент", "files.read", 1)])
            # У прогона нет каталога, _save ничего не пишет.
            start = perf_counter_ns()
            run.run()
            times.append(perf_counter_ns() - start)
            if watch is not None and not run.watch.report()["verified"]:
                raise AssertionError("наблюдение не зарегистрировано")
        times = sorted(times[32:])
        totals[mode] = dict(median_us=median(times) / 1000, p95_us=times[1945] / 1000)
    return totals


def cost():
    totals = {}
    for mode in ("off", "on"):
        watch = fw.Watch() if mode == "on" else None
        times, peaks = [], []
        for i in range(8 + 128 + 16):
            with tempfile.TemporaryDirectory() as work:
                run = prepare(Path(work), watch, FILES[:1], FILES[:1], [DONE if i % 2 else TRAP])
                if i >= 136:
                    tracemalloc.start()
                start = perf_counter_ns()
                run.run()
                elapsed = perf_counter_ns() - start
                if i >= 136:
                    peaks.append(tracemalloc.get_traced_memory()[1])
                    tracemalloc.stop()
                elif i >= 8:
                    times.append(elapsed)
                if run.state != "готово" or (watch is not None and not run.watch.report()["verified"]):
                    raise AssertionError("не удалось завершить опыт")
        totals[mode] = dict(median_us=median(times) / 1000, p95_us=sorted(times)[121] / 1000, peak=max(peaks))
    return dict(finish=totals, commit=commit_cost())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initial", action="store_true", help="без отложенной серии")
    parser.add_argument("--cost", action="store_true", help="время и память завершения")
    args = parser.parse_args()
    print(json.dumps(cost() if args.cost else series(held_out=not args.initial), indent=2))

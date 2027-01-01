"""Прогноз до обращения к выбранным или изменённым файлам. Только синтетика."""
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

from app import forge_watch as fw
from env.exchange import digest, input_manifest, pack_json

FILES = ("a.txt", "b.txt", "c.txt")
MODES = ("selected", "changed")


def inputs(mode, targets, names):
    # При замене итоговый снимок один и тот же вне зависимости от набора целей.
    preview = {name: b"old" if mode == "changed" and name in targets else b"new" for name in names}
    current = {name: b"new" for name in (targets if mode == "selected" else names)}
    return preview, current


def step(watch, session, preview, current, reads):
    before, after = input_manifest(preview), input_manifest(current)
    marker = digest(pack_json(after))
    events = [("инструмент", "files.read", row["id"]) for row in after if row["name"] in reads]
    if watch is None:
        return
    key = watch.preview(session, fw.versions(before))
    trial = watch.begin(session, key, fw.versions(after), marker, cloud=True, custom=False)
    forecast = trial.report()
    trial.observe((marker,), events)
    trial.commit()
    return forecast, trial.report()


def score(counts, past, targets, reads, result):
    # По заданным именам, без номеров журнала, отпечатков и predict Часового.
    before, after = result
    actual = bool(set(targets).intersection(reads))
    if before["actual"] is not None or not after["verified"] or after["actual"] is not actual:
        raise AssertionError("нарушена привязка факта")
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
    counts["abstain" if guess is None else "match" if guess is actual else "miss"] += 1
    past[targets] = (rows + [actual])[-12:]


def series(*, held_out=True):
    totals = {}

    def replay(group, mode, steps, names=FILES):
        counts = totals.setdefault(group, Counter(match=0, miss=0, abstain=0))
        watch, past = fw.Watch(), {}
        for i, (targets, reads) in enumerate(steps):
            preview, current = inputs(mode, targets, names or targets)
            result = step(watch, str(i), preview, current, reads)
            score(counts, past, targets, reads, result)

    a, b = FILES[:1], FILES[1:2]
    replay("switch", "changed", [(a, a)] * 12 + [(a, b)] * 12)
    replay("unique", "selected", [((str(i),), (str(i),)) for i in range(24)], names=None)
    for mode in MODES:
        for reads in (a, b):
            replay(mode, mode, [(a, reads)] * 4 + [(b, reads)] * 4 + [(a, reads)] * 2)
    if held_out:
        rng = Random(82)
        for mode in MODES:
            for name in FILES:
                order = [group for n in (1, 2, 3) for group in combinations(FILES, n)]
                steps = []
                for _ in range(16):
                    rng.shuffle(order)
                    steps.extend((group, (name,)) for group in order)
                replay("mixed", mode, steps)
                replay("uniform", mode, [(group, FILES) for group, _ in steps])
    return totals


def paired():
    """Проверка App.start на Linux. Поток исполнителя отключён в local_app."""
    from app import gateway, runner, server
    from app.exchange import ExchangeJob
    from experiments.watch_cycle import local_app

    def start(app, enabled, preview, current, reads, stale):
        job = ExchangeJob.create(server.EXCHANGES, server.RUNS)
        for name, data in preview.items():
            job.add_input(name, data)
        key = app.exchange_info(job)["preview"] if enabled else None
        for name, data in current.items():
            (job.root / "inbox" / name).write_bytes(data)
        provider = "fixture-a"
        selected = [dict(name=name, sha256=digest(b"old" if stale else data)) for name, data in current.items()]
        body = dict(contour="разомкнутый", words="fixture", exchange=job.id, preview=key,
                    cloud=dict(gateway.PROVIDERS[provider], preset=provider, model="fixture-model"),
                    cloud_export=dict(provider=provider, files=selected))
        previous = app.run
        try:
            app.start(body)
        except runner.Refusal as exc:
            if not stale or app.run is not previous or "файл изменился" not in exc.ru:
                raise
            return exc.ru, None
        run = app.run
        if stale or run.files != current or enabled != (run.watch is not None):
            raise AssertionError("нарушены отбор файлов или режим наблюдения")
        result = None
        if enabled:
            before = run.watch.report()
            events = [("инструмент", "files.read", i) for i, name in enumerate(sorted(current), 1) if name in reads]
            run.watch.observe((run.consent.manifest,), events)
            run.watch.commit()
            result = before, run.watch.report()
        run.finished.set()
        return (run.files, run.consent), result

    counts = Counter(match=0, miss=0, abstain=0)
    a, b = FILES[:1], FILES[1:2]
    with tempfile.TemporaryDirectory() as work, local_app(Path(work)) as (app, _):
        for mode in MODES:
            for reads in (a, b):
                app.watch, past = fw.Watch(), {}
                for targets in [a] * 4 + [b] * 4 + [a] * 2:
                    for stale in (True, False):
                        args = (*inputs(mode, targets, FILES[:2]), reads, stale)
                        control, _ = start(app, False, *args)
                        decision, result = start(app, True, *args)
                        if control != decision:
                            raise AssertionError("наблюдение изменило решение старта")
                        if stale:
                            counts["refused"] += 1
                        else:
                            score(counts, past, targets, reads, result)
    return counts


def cost():
    totals = {}
    for size in (1, 16):
        names = tuple(f"{i}.txt" for i in range(size))
        args = (*inputs("changed", names, names), names)
        for mode in ("off", "on"):
            watch = fw.Watch() if mode == "on" else None
            times = []
            for i in range(1056):
                start = perf_counter_ns()
                step(watch, str(i), *args)
                times.append(perf_counter_ns() - start)
            times = sorted(times[32:])
            tracemalloc.start()
            watch = fw.Watch() if mode == "on" else None
            for i in range(64):
                step(watch, str(i), *args)
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            totals[f"{size}_{mode}"] = dict(median_us=median(times) / 1000, p95_us=times[972] / 1000, peak=peak)
    return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initial", action="store_true", help="без отложенной серии")
    parser.add_argument("--paired", action="store_true", help="пары на старте, нужен Linux и Wasmtime")
    parser.add_argument("--cost", action="store_true", help="время и память")
    args = parser.parse_args()
    print(json.dumps(cost() if args.cost else paired() if args.paired else series(held_out=not args.initial), indent=2))

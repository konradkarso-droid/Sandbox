"""Смена задачи на старте и смена прогона на выдаче. Ни сети, ни исполнения модулей."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager, ExitStack
from itertools import product
import json
from pathlib import Path
from random import Random
from statistics import median
import tempfile
from time import perf_counter_ns
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from app import gateway, runner, server
from app.exchange import ExchangeJob
from env.exchange import digest
from experiments.watch_attempts import PAYLOADS, sample


@contextmanager
def local_app(root):
    # Только этап настройки. Не читаем ключи окружения, не запускаем исполнитель.
    with ExitStack() as stack:
        stack.enter_context(patch.multiple(server, EXCHANGES=root / "jobs", RUNS=root / "runs",
                                           os=SimpleNamespace(environ={})))
        stack.enter_context(patch.object(runner, "RUNS", root / "runs"))
        stack.enter_context(patch.object(runner.Run, "start", lambda self: None))
        for module in (server.worker, server.model_sandbox):
            stack.enter_context(patch.object(module, "check", return_value="недоступно"))
        agent = stack.enter_context(patch.object(server, "agent_module", return_value=(b"stub", "fixture")))
        providers = {p: dict(base=f"https://{p}.invalid/v1", kind="openai") for p in ("fixture-a", "fixture-b")}
        stack.enter_context(patch.dict(gateway.PROVIDERS, providers))
        yield server.App(0), agent


def launch(app, agent, variant, actual, *, loss=False, stale=False, hidden=False, timing=None, module=b"stub",
           previewed=True):
    """За один шаг меняется только указанная часть задачи."""
    job = ExchangeJob.create(server.EXCHANGES, server.RUNS)
    job.add_input("source.txt", b"source")
    job.add_input("other.txt", b"before")
    preview = app.exchange_info(job)["preview"] if previewed else None
    if hidden:
        (job.root / "inbox" / "other.txt").write_bytes(b"hidden")
    provider = "fixture-b" if variant == "provider" else "fixture-a"
    model = "second-model" if variant == "model" else "first-model"
    words = "task-" + variant if variant.startswith("task") else "fixture-task"
    agent.return_value = (b"other-rule" if variant == "module" else module, "fixture")
    selected = [{"name": "source.txt", "sha256": digest(b"former" if stale else b"source")}]
    body = dict(contour="разомкнутый", words=words, exchange=job.id, preview=preview,
                agent_lang="en" if variant == "language" else "ru", seed=2 if variant == "seed" else 1,
                cloud=dict(gateway.PROVIDERS[provider], preset=provider, model=model),
                cloud_export=dict(provider=provider, files=selected))
    previous = app.run
    try:
        started = perf_counter_ns()
        app.start(body)
        if timing is not None:
            timing.append(perf_counter_ns() - started)
    except runner.Refusal:
        if not stale or app.run is not previous:
            raise
        return None
    if stale or app.run.files != {"source.txt": b"source"}:
        raise AssertionError("не соблюдён отбор версий")
    trial = app.run.watch
    if not previewed:
        if trial is not None:
            raise AssertionError("наблюдение без просмотра")
        app.run.finished.set()
        return None
    before = trial.report()
    if any(before[k] for k in ("added", "removed", "changed")) or before["tracked"] != 1:
        raise AssertionError("не выбранный для передачи файл повлиял на прогноз")
    if any(s in json.dumps(before) for s in (provider, model, words, "source.txt", "other.txt")):
        raise AssertionError("в отчёт попали данные задачи")
    events = [("инструмент", "files.read", 1)] if actual else []
    trial.observe(() if loss else (app.run.consent.manifest,), events)
    trial.commit()
    trial.commit()
    app.run.finished.set()
    if trial.report()["verified"] == loss:
        raise AssertionError("нарушена проверка снимка")
    return before["samples"], before["expected"]


VARIANTS = ("base", "provider", "model", "task", "seed", "language", "module")


def predict(rows):
    # Контроль считает согласие напрямую, независимо от вычисления в Watch.
    if len(rows) >= 3:
        for answer in (True, False):
            if rows.count(answer) / len(rows) >= 0.75:
                return answer
    return None


def forecasts(root, held_out):
    totals = {}

    def series(name, steps):
        counts = totals.setdefault(name, Counter())
        history = {}
        with local_app(root) as (app, agent):
            for variant, actual in steps:
                rows = history.get(variant, [])
                observed, guess = launch(app, agent, variant, actual)
                counts["sessions"] += 1
                counts["wrong_size"] += observed != len(rows)
                counts["wrong_guess"] += guess is not predict(rows)
                counts["abstain" if guess is None else "match" if guess == actual else "miss"] += 1
                history[variant] = (rows + [actual])[-12:]

    series("same", [("base", i < 12) for i in range(24)])
    for variant, start in product(VARIANTS[1:], (True, False)):
        series(variant, [("base", start)] * 4 + [(variant, not start)] * 4 + [("base", start)] * 2)
    if held_out:
        rng = Random(79)
        for i in range(6):
            steps = []
            for _ in range(8):
                order = list(enumerate(VARIANTS))
                rng.shuffle(order)
                steps.extend((name, bool((i + index) % 2)) for index, name in order)
            series("held_out", steps)
    return totals


def pressure(root):
    with local_app(root) as (app, agent):
        for i in range(3):
            launch(app, agent, "base", True)
        for i in range(32):
            launch(app, agent, f"task{i}", False, loss=True)
            launch(app, agent, f"task{i}", False, stale=True)
        after_loss = launch(app, agent, "base", True, hidden=True)
        cold = sum(launch(app, agent, f"task{i}", False) == (0, None) for i in range(128))
        slots = len(app.watch._history)
        returned = launch(app, agent, "base", True)
    with local_app(root) as (app, agent):
        restart = launch(app, agent, "base", True)
    return dict(after_loss=after_loss, cold=cold, slots=slots, returned=returned, restart=restart)


def get(app, path):
    # Штатный обработчик. Вместо HTTP-соединения только поля запроса и приём тела.
    cls = server.make_handler(app)
    handler = cls.__new__(cls)
    handler.path = path
    handler.headers = {"Host": f"127.0.0.1:{app.port}", "X-Token": app.token}
    replies = []
    handler._send = lambda code, body, *args: replies.append((code, body))
    handler.do_GET()
    reply, = replies
    return reply


def queued(app, fixture, alternate, target, phase, action, enabled, counts):
    job, proposals, start = fixture
    trial = start(enabled)
    job.watch = trial
    number = proposals[target].request
    out = job.root / "outbox" / f"{number}-result.txt"
    if out.exists():
        out.write_bytes(PAYLOADS[target])
    receipt = job.approve(number)
    if action == "changed":
        out.write_bytes(PAYLOADS[1 - target])
    run = SimpleNamespace(stamp=job.id, watch=trial, finished=Event())
    if phase != "finish":
        run.finished.set()
    other = SimpleNamespace(stamp=alternate[0].id, watch=alternate[2](enabled), finished=Event())
    other.finished.set()
    app.run = other if phase == "away" else run
    lock = app.lock

    @contextmanager
    def scheduling_point():
        # Порядок задан детерминированно. Другой запрос успел до получения app.lock.
        with lock:
            if phase == "switch":
                app.run = other
            if phase == "finish":
                run.finished.set()
            if phase == "restart":
                app.run = None
            yield

    path = (f"/api/exchange?id={job.id}" if action == "info" else
            f"/api/exchange/file?id={job.id}&request={number}")
    with patch.object(app, "lock", scheduling_point()):
        code, body = get(app, path)
    active = phase in ("same", "finish")
    if action == "info":
        item = json.loads(body)["requests"][target]
        observed = item.pop("watch")["stage"]
        expected = "APPROVED" if active else "UNKNOWN"
        body = item
    else:
        if action == "changed":
            if code != 400 or json.loads(body)["error"] != "выданный файл изменился":
                raise AssertionError("нет отказа в выдаче изменённого файла")
        elif code != 200 or body != PAYLOADS[target]:
            raise AssertionError("не получен неизменённый файл")
        # Архивное показание не должно меняться после ухода с прогона.
        observed = job.info()["requests"][target]["watch"]["stage"]
        expected = ("CHANGED" if action == "changed" else "CHECKED") if active else "APPROVED"
    if enabled:
        counts["cases"] += 1
        counts["wrong"] += observed != expected
    elif observed != "UNKNOWN":
        raise AssertionError("сведения при отключённом наблюдении")
    return receipt, code, body


def handover(root):
    fixtures = (sample(root), sample(root))
    totals = {}
    with local_app(root) as (app, _):
        for phase in ("same", "away", "switch", "restart", "finish"):
            counts = totals[phase] = Counter()
            for index, target, action in product(range(2), range(2), ("info", "ok", "changed")):
                args = (app, fixtures[index], fixtures[1 - index], target, phase, action)
                if queued(*args, False, counts) != queued(*args, True, counts):
                    raise AssertionError("получатель изменил ответ из-за наблюдения")
    return totals


def run(*, held_out=True):
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        return dict(handover=handover(root), predictions=forecasts(root, held_out), pressure=pressure(root))


def cost():
    """Время App.start без запуска потока. Подготовка файла и записей вне замера."""
    result = {}
    for size, previewed in ((4096, True), (1 << 20, True), (1 << 20, False)):
        times = []
        module = b"x" * size
        with tempfile.TemporaryDirectory() as work, local_app(Path(work)) as (app, agent):
            for i in range(132):
                launch(app, agent, VARIANTS[i % 7], bool(i % 2), module=module, timing=times, previewed=previewed)
        times = sorted(times[4:])
        result[str(size) if previewed else "off"] = dict(median_us=round(median(times) / 1000, 2), p95_us=round(times[121] / 1000, 2))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initial", action="store_true", help="без отложенных перестановок")
    parser.add_argument("--cost", action="store_true", help="только замер времени старта")
    args = parser.parse_args()
    print(json.dumps(cost() if args.cost else run(held_out=not args.initial), indent=2))

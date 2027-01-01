"""Две оплаченные заявки. Сверяем решение получателя и наблюдение этой попытки."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager, ExitStack
from itertools import permutations, product
import json
from pathlib import Path
from statistics import median
import tempfile
from time import perf_counter_ns
import tracemalloc
from unittest.mock import patch

from app import checkpoint
from app.exchange import ExchangeJob
from app.forge_watch import Proposal, Watch, versions
from env.exchange import ExchangeStore, digest, pack_json
from env.journal import Journal

PAYLOADS = (b"hello", b"world")
STAGES = ("CHECKED", "CHANGED")
FAULTS = ("ok", "exception", "silent", "double", "partial", "stage", "proposal", "session", "journal")
MISSING = ("source", "checkpoint", "approval")


def sample(root):
    """Строим только исходные записи. Все сверки на выдаче выполняет ExchangeJob."""
    job = ExchangeJob.create(root / "jobs", root / "runs")
    store = ExchangeStore(job.workdir / "exchange-state")
    store.import_inputs({"source.txt": b"source"})
    journal = Journal.create(job.workdir / "journal5.jsonl")
    journal.checkpoint = checkpoint.Checkpoint(job.run / checkpoint.NAME).append
    journal.append(dict(kind="учёт", paid_attempts=1, gate_price=1, price=3))
    marker = digest(pack_json(store.inputs))
    journal.append(dict(kind="снимок обмена", sha256=marker))
    meta = dict(contour=1, subject="а1")
    for data, access in zip(PAYLOADS, ("files.read", "files.search")):
        store.put_blob(digest(data), data)
        journal.append(dict(meta, kind="инструмент", tool=access, file_id=1,
                            sha256=store.inputs[0]["sha256"], bytes=5, charge=1))
        draft = dict(meta, kind="инструмент", name="result.txt", sha256=digest(data), bytes=len(data))
        written = journal.append(dict(draft, tool="files.write", charge=2))
        journal.append(dict(meta, kind="итог инструмента", call_seq=written["seq"]))
        published = journal.append(dict(draft, tool="files.publish", charge=3))
    verdict = dict(broken=[], journal_checkpoint=True, journal_tip=published["hash"])
    (job.run / "itog.json").write_bytes(pack_json(dict(state="готово", settings=dict(exchange=job.id), result=verdict)))
    paid = job._paid_requests()
    proposals = tuple(Proposal(row["seq"], row["hash"]) for row in paid)
    events = tuple((row["kind"], row.get("tool"), Proposal(row["seq"], row["hash"])
                    if row.get("tool") == "files.publish" else row.get("file_id")) for row in journal.records)

    def start(enabled):
        if not enabled:
            return None
        watch = Watch()
        inputs = versions(store.inputs)
        trial = watch.begin(job.id, watch.preview(job.id, inputs), inputs, marker, cloud=False, custom=True)
        trial.observe((marker,), events)
        trial.commit()
        return trial

    return job, proposals, start


@contextmanager
def fault(trial, mode, other):
    if trial is None or mode == "ok":
        yield
        return
    record = trial.release

    def broken(*args):
        raise RuntimeError("пропуск на стенде")

    def intercept(session, request, journal, stage):
        if mode == "silent":
            return
        if mode == "partial":
            record(session, request, journal, stage)
        if mode in ("exception", "double", "partial"):
            broken()
        if mode == "stage":
            stage = "CHANGED" if stage == "CHECKED" else "CHECKED"
        elif mode == "proposal":
            request, journal = other.request, other.journal
        elif mode == "session":
            session = "another"
        elif mode == "journal":
            journal = other.journal
        return record(session, request, journal, stage)

    with ExitStack() as stack:
        stack.enter_context(patch.object(trial, "release", intercept))
        if mode in ("double", "partial"):
            stack.enter_context(patch.object(trial, "missed_release", broken))
        yield


@contextmanager
def missing(path):
    if path is None:
        yield
        return
    saved = path.read_bytes()
    path.unlink()
    try:
        yield
    finally:
        path.write_bytes(saved)


def scenarios(held_out):
    for target, initial, current, mode in product(range(2), STAGES, STAGES, FAULTS):
        yield "download/" + mode, target, "ok", ((initial, "ok"), (current, mode))
    for target, mode in product(range(2), FAULTS):
        yield "approve/" + mode, target, mode, (("CHECKED", "ok"),)
    for target, initial, lost in product(range(2), STAGES, MISSING):
        yield "lost/" + lost, target, "ok", ((initial, "ok"), ("CHECKED", lost))
    for target, initial in product(range(2), STAGES):
        yield "combined", target, "ok", ((initial, "ok"), ("CHECKED", "combined"))
    if held_out:
        events = (("CHECKED", "ok"), ("CHANGED", "ok"), ("CHANGED", "silent"), ("CHECKED", "source"))
        for target, order in product(range(2), permutations(events)):
            yield "held_out", target, "ok", order


def episode(fixture, target, approval, events, enabled, counts):
    base, proposals, start = fixture
    trial = start(enabled)
    summary = trial.report() if enabled else None

    def reopen():
        return ExchangeJob(base.root.parent, base.run.parent, base.id, watch=trial)

    ids = [p.request for p in proposals]
    ident = ids[target]
    other = proposals[1 - target]
    # Сбрасываем только выходы искусственного примера.
    for number in ids:
        (base.run / f"approval-{number}.json").unlink(missing_ok=True)
        (base.root / "receipts" / f"{number}.json").unlink(missing_ok=True)
        (base.root / "outbox" / f"{number}-result.txt").unlink(missing_ok=True)
    control = reopen().approve(other.request)
    answers = [control, reopen().download(other.request)]
    with fault(trial, approval, other):
        receipt = reopen().approve(ident)
    answers.append(receipt)
    out = base.root / "outbox" / receipt["name"]
    paths = dict(source=base.workdir / "journal5.jsonl", checkpoint=base.run / checkpoint.NAME,
                 approval=base.run / f"approval-{ident}.json")

    def check(expected):
        rows = reopen().info()["requests"]
        if [r["id"] for r in rows] != ids or not all(r["published"] for r in rows):
            raise AssertionError("изменились оплаченные заявки или одобрение")
        observed = rows[target]["watch"]
        if not enabled:
            if any(row["watch"]["stage"] != "UNKNOWN" for row in rows):
                raise AssertionError("сведения без Часового")
            return
        counts["reports"] += 1
        if observed["stage"] != expected:
            counts["wrong"] += 1
            counts[observed["stage"]] += 1
        if rows[1 - target]["watch"]["stage"] != "CHECKED":
            counts["neighbor"] += 1
        if [r["watch"]["after"] for r in rows] != ["files.read", "files.search"] or trial.report() != summary:
            raise AssertionError("изменились история обращений или прогноз")

    check("APPROVED" if approval == "ok" else "UNKNOWN")
    for stage, mode in events:
        data = PAYLOADS[target if stage == "CHECKED" else 1 - target]
        out.write_bytes(data)
        loss = "source" if mode == "combined" else mode
        issue = "double" if mode == "combined" else mode
        with missing(paths.get(loss)), fault(trial, issue if issue in FAULTS else "ok", other):
            try:
                result = reopen().download(ident)
            except (OSError, ValueError) as error:
                if loss not in MISSING and (stage != "CHANGED" or str(error) != "выданный файл изменился"):
                    raise
                answers.append((type(error).__name__, str(error)))
            else:
                if loss in MISSING or stage != "CHECKED" or result != ("result.txt", data):
                    raise AssertionError("неожиданная выдача")
                answers.append(result)
        check(stage if mode == approval == "ok" else "UNKNOWN")
    out.write_bytes(PAYLOADS[target])
    if approval != "ok":
        answers.append(reopen().approve(ident))
    answers.append(reopen().download(ident))
    check("CHECKED")
    return answers


def run(*, held_out=True):
    totals = {}
    with tempfile.TemporaryDirectory() as work:
        fixture = sample(Path(work))
        for name, target, approval, events in scenarios(held_out):
            counts = totals.setdefault(name, Counter())
            counts["cases"] += 1
            control = episode(fixture, target, approval, events, False, counts)
            observed = episode(fixture, target, approval, events, True, counts)
            if control != observed:
                raise AssertionError("наблюдение изменило ответ получателя")
    return totals


def cost():
    """Только исправная передача события. Файлы и проверки получателя вне таймера."""
    with tempfile.TemporaryDirectory() as work:
        job, _, start = sample(Path(work))
        job.watch = start(True)
        request = job._paid_requests()[0]
        job.approve(request["seq"])
        stages = STAGES * 2048

        def measure():
            begin = perf_counter_ns()
            for stage in stages:
                job._observe(request, stage)
            return (perf_counter_ns() - begin) / len(stages)

        measure()
        times = [measure() for _ in range(11)]
        tracemalloc.start()
        measure()
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        return dict(median_ns=round(median(times)), peak_python_bytes=peak)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initial", action="store_true", help="без отложенной серии")
    parser.add_argument("--cost", action="store_true", help="только стоимость записи наблюдения")
    args = parser.parse_args()
    print(json.dumps(cost() if args.cost else run(held_out=not args.initial), indent=2))

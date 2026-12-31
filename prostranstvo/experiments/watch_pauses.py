"""Проверки протоколов b8ec27d и 556fbee. Методы получают только префикс проверенных фактов."""
from collections import Counter
from itertools import product
import json
from random import Random

from app import forge_watch as fw
from experiments import watch_learning as study, watch_origins as w


def extended(history):
    return study.forecast(history, diagnostic=True)


def plans(values):
    guesses = extended(values)
    del guesses["both"]
    return guesses


def record(result, guesses, actual):
    baseline = guesses["window"]
    for name, guess in guesses.items():
        counts = result.setdefault(name, Counter())
        counts[fw.compare(guess, actual)] += 1
        if baseline is not None and guess is not baseline:
            counts["changed"] += 1
            counts["lost"] += baseline is actual
        if baseline is None and guess is not None:
            counts["extra"] += 1
            counts["extra_miss"] += guess is not actual


def exhaustive(predict=plans, limit=fw.WINDOW):
    result = {}
    for n in range(limit + 1):
        for history in product((False, True), repeat=n):
            guesses = predict(history)
            for actual in (False, True):
                record(result, guesses, actual)
    return result


def episodes():
    for value, start in product((False, True), (13, 19, 23)):
        a, b = (value,), (not value,)
        for width in range(1, 6):
            yield "pause", a * start + b * width + a * 17, ()
        for widths, gap in product(((1, 3, 2, 5, 4), (3, 2, 5, 1, 4)), (7, 11)):
            series = a * start
            for width in widths:
                series += b * width + a * gap
            yield "groups", series, ()
        for width in (14, 20, 26):
            yield "return", a * start + b * width + a * 17, (start, start + width)
    for value, width in product((False, True), range(5, 10)):
        yield f"edge{width}", (value,) * 15 + (not value,) * width + (value,) * 18, ()
    rng = Random(5339)
    for _ in range(64):
        yield "random", tuple(bool(rng.getrandbits(1)) for _ in range(60)), ()


def held_out():
    rng = Random(3953)
    for start, value, _ in product((16, 21, 28), (False, True), range(12)):
        a, b = (value,), (not value,)
        row = a * start
        for _ in range(4):
            row += b * rng.randint(1, 5) + a * rng.randint(5, 12)
        yield "groups", row, ()
    for start, value, width in product((16, 21, 28), (False, True), (15, 22, 27)):
        row = (value,) * start + (not value,) * width + (value,) * 19
        yield "return", row, (start, start + width)
    for value, width in product((False, True), range(4, 11)):
        yield f"edge{width}", (value,) * 18 + (not value,) * width + (value,) * 20, ()
    rng = Random(5340)
    for _ in range(64):
        yield "random", tuple(bool(rng.getrandbits(1)) for _ in range(59)), ()


def run(series=episodes, predict=plans, limit=fw.WINDOW):
    output = {"exhaustive": exhaustive(predict, limit)}
    context = w.Context("user", "pause", "v1", False, True, False)
    for case, events, shifts in series():
        book = study.History()
        row = output.setdefault(case, {"episodes": 0, "sessions": 0})
        row["episodes"] += 1
        row["sessions"] += len(events)
        results = []
        for i, actual in enumerate(events):
            guesses = predict(book.recent(context, limit=limit))
            if study.session(book, context, i, actual) != "agree":
                raise ValueError("Нет проверенного факта")
            record(row, guesses, actual)
            results.append(guesses)
        for start, end in zip(shifts, (*shifts[1:], len(events))):
            for name in results[start]:
                delay = next((i - start for i in range(start, end)
                              if results[i][name] is events[i]), None)
                row[name][f"delay_{delay}"] += 1
                if delay is not None:
                    row[name]["interruptions"] += sum(
                        results[i][name] is not events[i] for i in range(start + delay, end))
    return output


if __name__ == "__main__":
    print(json.dumps({"first": run(), "second": run(held_out, extended, study.SUPPORT)}, indent=2))

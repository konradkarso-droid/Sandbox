"""Проверки протокола b8ec27d. Методы получают только префикс проверенных фактов."""
from collections import Counter
from itertools import product
import json
from random import Random

from app import forge_watch as fw
from experiments import watch_learning as study, watch_origins as w


def plans(values):
    first = study.forecast(values)
    window = first["window"]
    one = two = window
    if len(values) == fw.WINDOW and window is None:
        one = first["scale"]
        if one is not None and fw.predict(values[-6:-3]) is one:
            two = one
    return dict(window=window, scale=first["scale"], one=one, two=two)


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


def exhaustive():
    result = {}
    for n in range(fw.WINDOW + 1):
        for history in product((False, True), repeat=n):
            guesses = plans(history)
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


def run():
    output = {"exhaustive": exhaustive()}
    context = w.Context("user", "pause", "v1", False, True, False)
    for case, events, shifts in episodes():
        book = study.History()
        row = output.setdefault(case, {"episodes": 0, "sessions": 0})
        row["episodes"] += 1
        row["sessions"] += len(events)
        results = []
        for i, actual in enumerate(events):
            guesses = plans(book.recent(context))
            if study.session(book, context, i, actual) != "agree":
                raise ValueError("Нет проверенного факта")
            record(row, guesses, actual)
            results.append(guesses)
        for start, end in zip(shifts, (*shifts[1:], len(events))):
            for name in results[start]:
                delay = next((i - start for i in range(start, end)
                              if results[i][name] is events[i]), None)
                row[name][f"delay_{delay}"] += 1
    return output


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))

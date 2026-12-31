"""Теневой опыт. Прогноз предшествует факту, а урок — только после двух проверок."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
import json
from statistics import median
from time import perf_counter_ns
import tracemalloc

from app import forge_watch as fw
from experiments import watch_origins as w


# Весь опыт живёт в памяти. Не вытесняем запреты на повтор и отзыв.
LIMIT = 128
# Для сверки длительности нужны до шести прежних и восьми новых фактов.
SUPPORT = fw.WINDOW + 2


@dataclass(frozen=True)
class Lesson:
    receipt: w.Receipt
    witness: w.Trace
    code: tuple[bool, bool, bool]


class History:
    def __init__(self):
        self._closed: dict[str, Lesson | None] = {}
        self._packets: set[str] = set()
        self._revoked: set[str] = set()

    def recent(self, context, *, limit=fw.WINDOW):
        if not w.valid_context(context) or limit not in (fw.WINDOW, SUPPORT):
            return ()
        return tuple(item.code[1] for item in self._closed.values()
                     if item and item.receipt.trace.event.context == context)[-limit:]

    def predict(self, context):
        return forecast(self.recent(context, limit=SUPPORT))

    def revoke(self, session):
        # Отзыв убирает вклад в будущие прогнозы, включая повторную подачу.
        if session in self._closed or len(self._closed) < LIMIT:
            self._closed[session] = None
            self._revoked.add(session)

    def close(self, state, original, receipt, reported, candidate, graph, read):
        """Стенд передаёт конечное состояние независимо от наблюдений."""
        if state in ("pending", "forecast") or not w.valid(original):
            return "open"
        session = original.event.session
        if session in self._closed or len(self._closed) >= LIMIT:
            return "closed"
        self._closed[session] = None
        if state != "verified_complete" or not w.valid(candidate):
            return "open"
        if {original.packet, candidate.packet} & self._packets:
            return "copy"
        self._packets.update((original.packet, candidate.packet))
        try:
            status = w.check(original, receipt, reported, candidate, graph, read)
        except (OSError, ValueError):
            return "open"
        if session in self._revoked:
            return "open"
        if status == "agree":
            self._closed[session] = Lesson(receipt, candidate, w.shape(original.event, reported))
        return status


def forecast(values, *, diagnostic=False):
    """Сначала сохраняем исходный прогноз. Варианты используют одни расчёты."""
    window = fw.predict(values[-fw.WINDOW:])
    short = fw.predict(values[-3:])
    scale = short if short is not None else window
    one = two = both = window
    if len(values) >= fw.WINDOW and window is None:
        one = short
        if short is not None and fw.predict(values[-6:-3]) is short:
            two = short
            # При девяти одинаковых ответах окно уже определилось.
            length = 6
            while length < 8 and values[-length - 1] is short:
                length += 1
            if tuple(values[-length - 6:-length]) == (not short,) * 6:
                both = short
    if diagnostic:
        return dict(window=window, scale=scale, one=one, two=two, both=both)
    return dict(window=window, last=values[-1] if values else None, scale=scale, both=both)


def scenarios():
    # 48 сеансов в каждой серии. Только измеритель знает места смены режима.
    yes, no = (True,), (False,)
    return {
        "ordinary": ((yes * 3 + no) * 12, (), ()),
        "bursts": ((yes * 9 + no * 3) * 4, (), ()),
        "switch": (yes * 24 + no * 24, (), (24,)),
        "return": (yes * 16 + no * 16 + yes * 16, (), (16, 32)),
        "approved": (tuple(i in (7, 21, 35, 47) for i in range(48)), (7, 21, 35, 47), ()),
    }


def session(book, context, i, actual, *, tamper=False):
    """Два пути к искусственной записи из опыта происхождения."""
    event, rows = w.sample(f"s{i}", context, w.READ if actual else "files.list", "files.list")
    original = w.Trace(event, "trial", f"{i}/a")
    candidate = w.Trace(event, "meter", f"{i}/b")
    receipt = w.Receipt(original, w.observe(event, rows))
    reported = ("IDLE" if actual else w.READ) if tamper else receipt.value
    return book.close("verified_complete", original, receipt, reported, candidate, w.SEPARATE,
                      lambda t: w.Receipt(t, w.measure(event, rows)))


def run():
    output = {}
    base = w.Context("user", "task", "v1", False, True, False)
    for name, (events, replacements, shifts) in scenarios().items():
        book = History()
        results = {method: [] for method in forecast(())}
        alerts = 0
        for i, actual in enumerate(events):
            context = replace(base, changed=i in replacements)
            guesses = book.predict(context)
            status = session(book, context, i, actual)
            # Уведомление лишь о расхождении показаний. Промах не поднимает тревогу.
            alerts += status in ("changed", "different")
            for method, guess in guesses.items():
                results[method].append(fw.compare(guess, actual if status == "agree" else None))
        case = output[name] = {"sessions": len(events), "false_alerts": alerts}
        for method, outcomes in results.items():
            counts = Counter(outcomes)
            delay = [next((n for n, result in enumerate(outcomes[start:stop]) if result == "MATCH"), None)
                     for start, stop in zip(shifts, (*shifts[1:], len(events)))]
            case[method] = dict(counts, covered=counts["MATCH"] + counts["MISS"], delay=delay)
    # Отдельный контроль чувствительности канала расхождений.
    book = History()
    output["tamper"] = Counter(session(book, base, i, True, tamper=True) for i in range(6))
    return output


def cost():
    """Всё построение искусственных рядов и сравнение, без вывода JSON."""
    times = []
    for _ in range(11):
        start = perf_counter_ns()
        run()
        times.append(perf_counter_ns() - start)
    tracemalloc.start()
    run()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return dict(median_ms=round(median(times) / 1e6, 2), peak_python_bytes=peak)


if __name__ == "__main__":
    print(json.dumps({"series": run(), "cost": cost()}, indent=2))

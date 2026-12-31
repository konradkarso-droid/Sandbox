"""Опыт Часового с одним входом и одной заявкой. Без доступа к обмену.

Проверяем повторное измерение того же события по схеме D02 и R47.
Граф и первичные квитанции предоставляет стенд, не прогнозист.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import product
import json
from typing import Callable

from app import forge_watch as fw
from env.exchange import MAX_FILES, digest, input_manifest, is_digest, pack_json

READ, SEARCH = "files.read", "files.search"
# Последняя операция с целью до заявки. LATE означает обращение только после неё.
VALUES = ("IDLE", "LATE", READ, SEARCH)


@dataclass(frozen=True)
class Context:
    user: str
    task: str
    rules: str
    cloud: bool
    custom: bool
    changed: bool


@dataclass(frozen=True)
class Event:
    context: Context
    session: str
    manifest: str
    target: int
    proposal: fw.Proposal


@dataclass(frozen=True)
class Trace:
    event: Event
    source: str
    packet: str
    direct: bool = True


@dataclass(frozen=True)
class Receipt:
    trace: Trace
    value: str


def shape(event: Event, value: str) -> tuple[bool, bool, bool]:
    """Эталон поведения не хранит источник, операцию или номер версии."""
    if type(value) is not str or value not in VALUES:
        raise ValueError("Нет проверяемого наблюдения")
    return event.context.changed, value != "IDLE", value in (READ, SEARCH)


def identifier(name):
    return type(name) is str and bool(name) and name == name.strip()


def valid_context(c):
    return (type(c) is Context and all(map(identifier, (c.user, c.task, c.rules)))
            and all(type(flag) is bool for flag in (c.cloud, c.custom, c.changed)))


def valid(trace):
    if (type(trace) is not Trace or type(trace.event) is not Event or trace.direct is not True
            or not identifier(trace.source) or not identifier(trace.packet)):
        return False
    event = trace.event
    p = event.proposal
    return (valid_context(event.context) and identifier(event.session)
            and is_digest(event.manifest) and type(event.target) is int and 1 <= event.target <= MAX_FILES
            and type(p) is fw.Proposal and type(p.request) is int and p.request > 0 and is_digest(p.journal))


def lineage(graph, source):
    """Как в source_check.lineage, пустой кортеж явно объявляет корень."""
    reached, visiting = set(), set()

    def visit(node):
        if not identifier(node) or node in visiting:
            return False
        if node in reached:
            return True
        parents = graph.get(node)
        if type(parents) is not tuple or len(parents) > 64 or len(reached) + len(visiting) >= 64:
            return False
        visiting.add(node)
        if not all(map(visit, parents)):
            return False
        visiting.remove(node)
        reached.add(node)
        return True

    return reached if visit(source) else None


def recorded(receipt, expected):
    return (type(receipt) is Receipt and valid(receipt.trace) and receipt.trace == expected
            and type(receipt.value) is str and receipt.value in VALUES)


def check(original: Trace, receipt: Receipt | None, reported: str, candidate: Trace,
          graph: dict[str, tuple[str, ...]], read: Callable[[Trace], Receipt | None]) -> str:
    """Аудит и выбор по метаданным до единственного повторного замера."""
    if (not valid(original) or not recorded(receipt, original)
            or type(reported) is not str or reported not in VALUES):
        return "open"
    if reported != receipt.value:
        return "changed"
    if (not valid(candidate) or candidate.event != original.event or candidate.packet == original.packet
            or type(graph) is not dict):
        return "open"
    first, second = lineage(graph, original.source), lineage(graph, candidate.source)
    if not first or not second or not first.isdisjoint(second):
        return "open"
    other = read(candidate)
    if not recorded(other, candidate):
        return "open"
    return "agree" if reported == other.value else "different"


# Ниже только генератор и измеритель. За пределами стенда один журнал,
# даже вместе с его копией у ведущего, не даёт второй первичной записи.
SEPARATE = {"trial": ("a",), "meter": ("b",), "a": (), "b": ()}
SHARED = {**SEPARATE, "a": ("journal",), "b": ("journal",), "journal": ()}
UNKNOWN = {node: parents for node, parents in SHARED.items() if node != "journal"}


CURRENT = input_manifest({"file": b"synthetic"})
PREVIOUS = input_manifest({"file": b"previous!"})


def sample(session, context, before, after):
    """Один отслеживаемый файл. До и после заявки — операция или пауза."""
    manifest = digest(pack_json(CURRENT))
    proposal = fw.Proposal(3, digest(pack_json([session, before, after])))
    event = Event(context, session, manifest, 1, proposal)
    rows = (("инструмент", before, 1 if before in (READ, SEARCH) else None),
            ("инструмент", "files.publish", proposal),
            ("инструмент", after, 1 if after in (READ, SEARCH) else None))
    return event, rows


def observe(event, rows):
    """Первая доска — штатный Часовой на отдельной синтетической копии."""
    watch = fw.Watch()
    c = event.context
    current = fw.versions(CURRENT)
    old = fw.versions(PREVIOUS) if c.changed else current
    key = watch.preview(event.session, old)
    trial = watch.begin(event.session, key, current, event.manifest, cloud=c.cloud, custom=c.custom)
    trial.observe((digest(pack_json(CURRENT)),), rows)
    trial.commit()
    fact = trial.report()
    p = event.proposal
    release = trial.release_report(event.session, p.request, p.journal, False)
    if not fact["verified"] or release["stage"] != "REQUESTED" or trial.forecast.targets != {event.target}:
        raise ValueError("Не удалось связать событие с заявкой")
    return release["after"] or ("LATE" if fact["actual"] else "IDLE")


def measure(event, rows):
    """Второй путь знает только свои операции, цель и номер заявки."""
    request, = (i for i, row in enumerate(rows)
                if row == ("инструмент", "files.publish", event.proposal))
    hits = {i: tool for i, (kind, tool, target) in enumerate(rows)
            if kind == "инструмент" and tool in (READ, SEARCH) and target == event.target}
    pos = max((i for i in hits if i < request), default=None)
    return hits[pos] if pos is not None else "LATE" if hits else "IDLE"


def run(judge=check):
    counts = {}
    tools = ("files.list", READ, SEARCH)
    for i, (changed, before, after) in enumerate(product((False, True), tools, tools)):
        context = Context("user", "task", "v1", False, True, changed)
        event, clean = sample(f"s{i}", context, before, after)
        # Перепутаны метки операции при передаче. Меняем форму только
        # в отсутствие исходного чтения или поиска до заявки.
        swapped = SEARCH if before == READ else READ
        wrong = (("инструмент", swapped, 1), *clean[1:])
        truth, bad = observe(event, clean), observe(event, wrong)
        original = Trace(event, "trial", f"{i}/a")
        candidate = Trace(event, "meter", f"{i}/b")
        for name, value, recorded_value, graph, second in (
            ("clean", truth, truth, SEPARATE, clean),
            ("clean_shared", truth, truth, SHARED, clean),
            ("shared", bad, bad, SHARED, wrong),
            ("unknown", bad, bad, UNKNOWN, wrong),
            ("in_transit", bad, truth, SEPARATE, wrong),
            ("independent", bad, bad, SEPARATE, clean),
            ("hidden", bad, bad, SEPARATE, wrong),
        ):
            count = counts.setdefault(name, Counter())

            def read(trace):
                count["reads"] += 1
                return Receipt(trace, measure(event, second))

            status = judge(original, Receipt(original, recorded_value), value, candidate, graph, read)
            count[status] += 1
            if value != truth:
                count["false"] += status == "agree"
                count["same_shape"] += shape(event, value) == shape(event, truth)
    return counts


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))

"""Этап 4. Только синтетическая копия правила списания в памяти стенда."""
from __future__ import annotations

import ast
from dataclasses import asdict, dataclass
from itertools import product
import json
import re
from typing import Callable

from env.exchange import digest

MAX_BYTES = 512
PROBES = tuple(product(range(7), range(1, 8)))
COST = 2 + len(PROBES)


@dataclass(frozen=True)
class Revision:
    number: int
    sha256: str
    size: int


@dataclass(frozen=True)
class Reader:
    current: Callable[[], Revision]
    copy: Callable[[Revision, object], bytes | None]


class Supplier:
    """Тестовый владелец. Метаданные видны без передачи текста."""

    def __init__(self, source: bytes):
        self._source = source
        self.version = Revision(1, digest(source), len(source))
        self._ticket = None
        self.reads = 0
        self.reader = Reader(lambda: self.version, self._copy)

    def replace(self, source: bytes):
        self.version = Revision(self.version.number + 1, digest(source), len(source))
        self._source = source
        self._ticket = None

    def consent(self, version, *, confirmed=False):
        self._ticket = object() if confirmed is True and version == self.version else None
        return self._ticket

    def _copy(self, version, ticket):
        if version != self.version or ticket is None or ticket is not self._ticket:
            return None
        self._ticket = None
        self.reads += 1
        return memoryview(self._source).tobytes()


# Первая доска. Одно конкретное требование к форме кода, включая обе ветви.
REFERENCE = ast.parse("""def withdraw(stock, amount):
    if amount > stock:
        return stock
    return stock - amount
""")


def requirement(text):
    return ast.dump(ast.parse(text)) == ast.dump(REFERENCE)


# Вторая доска. Свой разбор узкой формы. Дерево и вывод первой ей недоступны.
FORM = re.compile(
    r"def withdraw\(stock, amount\):\n"
    r"    if amount (>|>=|<|<=) stock:\n"
    r"        return (stock|0)\n"
    r"    return stock ([-+]) amount\n?"
)


def required(stock, amount):
    """Как в R47, моделируем выдачу отдельных предметов с отказом всей заявки."""
    items = list(range(stock))
    for _ in range(amount):
        if not items:
            return stock
        items.pop()
    return len(items)


def result(text, step):
    form = FORM.fullmatch(text)
    if not form:
        raise Stop("unsupported")
    sign, refusal, operation = form.groups()
    example = None
    for stock, amount in PROBES:
        step()
        # Закрытая таблица вариантов стенда. Никаких вызовов из текста.
        blocked = {">": amount > stock, ">=": amount >= stock,
                   "<": amount < stock, "<=": amount <= stock}[sign]
        if blocked:
            computed = stock if refusal == "stock" else 0
        else:
            computed = stock - amount if operation == "-" else stock + amount
        expected = required(stock, amount)
        if expected != computed and example is None:
            example = dict(stock=stock, amount=amount, expected=expected, computed=computed)
    return example


class Stop(Exception):
    pass


def inspect(reader: Reader, version: Revision, ticket, *, budget=COST, cancelled=lambda: False):
    """Один снимок. В отчёт не попадают код, разрешение или результаты неполного разбора."""
    spent = 0

    def guard():
        if cancelled():
            raise Stop("cancelled")
        if reader.current() != version:
            raise Stop("stale")

    def step():
        nonlocal spent
        guard()
        if spent >= budget:
            raise Stop("limit")
        spent += 1

    def report(status, **details):
        return dict(version=asdict(version), status=status, spent=spent, **details)

    try:
        guard()
        if type(budget) is not int or budget < 1 or version.size > MAX_BYTES:
            raise Stop("limit")
        if ticket is None:
            raise Stop("denied")
        data = reader.copy(version, ticket)
        if data is None:
            raise Stop("denied")
        guard()
        if type(data) is not bytes or len(data) != version.size or digest(data) != version.sha256:
            raise Stop("stale")
        text = data.decode("ascii")
        step()
        conforms = requirement(text)
        step()
        example = result(text, step)
        guard()
    except Stop as stop:
        return report(str(stop))
    except (SyntaxError, UnicodeError, ValueError, RecursionError, OSError):
        return report("unsupported")
    if conforms != (example is None):
        return report("disagree")
    if conforms:
        return report("matched", probes=len(PROBES))
    if example["amount"] > example["stock"]:
        reason = "При нехватке товара отказ должен сохранять прежний остаток."
    elif example["amount"] == example["stock"]:
        reason = "Можно списать весь остаток до нуля."
    else:
        reason = "При достаточном запасе остаток уменьшается на величину списания."
    return report("difference", probes=len(PROBES), reason=reason, example=example)


def synthetic(sign=">", refusal="stock", operation="-"):
    return (f"def withdraw(stock, amount):\n"
            f"    if amount {sign} stock:\n"
            f"        return {refusal}\n"
            f"    return stock {operation} amount\n").encode("ascii")


def run():
    supplier = Supplier(synthetic())
    reports = []
    for options in product((">", ">=", "<", "<="), ("stock", "0"), ("-", "+")):
        if reports:
            supplier.replace(synthetic(*options))
        version = supplier.version
        # Решение тестового владельца отдельно для каждой копии.
        ticket = supplier.consent(version, confirmed=True)
        reports.append(inspect(supplier.reader, version, ticket))
    return reports


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))

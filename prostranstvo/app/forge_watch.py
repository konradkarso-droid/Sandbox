"""Теневой часовой Кузницы. Только наблюдение за входом и оплаченными обращениями.

Зеркало повторяет четыре исхода RepairMirror.Check. Память ограничена
процессом экрана. Метки просмотра не являются полномочиями или согласием.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import secrets
from typing import Iterable

from env.exchange import digest

PREVIEWS = 32
WINDOW = 12
Versions = tuple[tuple[str, str], ...]
Event = tuple[str, str | None, int | None]


def versions(manifest: list[dict]) -> Versions:
    # Порядок задаёт input_manifest. Номер файла в журнале начинается с 1.
    return tuple((digest(item["name"].encode()), item["sha256"]) for item in manifest)


def compare(expected: bool | None, actual: bool | None) -> str:
    if expected is None:
        return "ABSTAIN"
    if actual is None:
        return "UNKNOWN"
    return "MATCH" if expected == actual else "MISS"


def predict(history: Iterable[bool]) -> bool | None:
    values = tuple(history)
    if len(values) < 3:
        return None
    if 4 * sum(values) >= 3 * len(values):
        return True
    if 4 * sum(values) <= len(values):
        return False
    return None


@dataclass(frozen=True)
class Forecast:
    manifest: str
    targets: frozenset[int]
    added: int
    changed: int
    removed: int
    samples: int
    expected: bool | None


@dataclass(frozen=True)
class Fact:
    accessed: bool
    proposed_after: bool


class Trial:
    def __init__(self, forecast: Forecast, history: deque[bool]):
        self.forecast = forecast
        self._history = history
        self._pending: Fact | None = None
        self._fact: Fact | None = None

    def observe(self, snapshots: tuple[str, ...], events: Iterable[Event]) -> None:
        # Доверяем только проверенному журналу с тем же единственным снимком.
        if snapshots != (self.forecast.manifest,):
            return
        accessed = proposed = False
        for kind, tool, ident in events:
            if kind != "инструмент":
                continue
            if tool in ("files.read", "files.search") and ident in self.forecast.targets:
                accessed = True
            if accessed and tool == "files.publish":
                proposed = True
        self._pending = Fact(accessed, proposed)

    def commit(self) -> None:
        # Один прогон даёт не более одного урока, независимо от опросов UI.
        if self._fact is None and self._pending is not None:
            self._fact = self._pending
            if self.forecast.targets:
                self._history.append(self._fact.accessed)

    def report(self) -> dict:
        f, fact = self.forecast, self._fact
        actual = fact.accessed if fact and f.targets else None
        return dict(added=f.added, changed=f.changed, removed=f.removed, tracked=len(f.targets),
                    samples=f.samples, expected=f.expected, actual=actual, verified=fact is not None,
                    proposed_after=fact.proposed_after if actual else None, verdict=compare(f.expected, actual))


class Watch:
    """Один App ведёт один прогон. Просмотры и старт сериализованы app.lock."""

    def __init__(self):
        self._previews: dict[str, tuple[str, Versions]] = {}
        self._history: dict[tuple[bool, bool, bool], deque[bool]] = {}

    def preview(self, session: str, entries: Versions) -> str:
        # Две вкладки могут видеть разные версии одного и того же входа.
        key = secrets.token_hex(16)
        if len(self._previews) >= PREVIEWS:
            del self._previews[next(iter(self._previews))]
        self._previews[key] = session, entries
        return key

    def begin(self, session: str, key: object, current: Versions, manifest: str, *,
              cloud: bool, custom: bool) -> Trial | None:
        reference = self._previews.get(key) if isinstance(key, str) else None
        if reference is None or reference[0] != session:
            return None
        before = dict(reference[1])
        added, changed = set(), set()
        for ident, (name, sha) in enumerate(current, 1):
            if name not in before:
                added.add(ident)
            elif before[name] != sha:
                changed.add(ident)
        # В облаке видна только подтверждённая часть. Остальные не «пропали».
        removed = 0 if cloud else len(before.keys() - dict(current).keys())
        drift = added | changed
        # При изменении следим только за новыми версиями. Без изменений
        # отдельно измеряем фон обращений ко всему входу.
        targets = drift if drift or removed else set(range(1, len(current) + 1))
        history = self._history.setdefault((cloud, custom, bool(drift)), deque(maxlen=WINDOW))
        forecast = Forecast(manifest, frozenset(targets), len(added), len(changed),
                            removed, len(history), predict(history) if targets else None)
        return Trial(forecast, history)

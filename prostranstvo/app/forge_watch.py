# Изменено для разделения истории проверенных наблюдений по задачам, адресатам и целям чтения.
"""Теневой часовой Кузницы. Наблюдение за входом, оплаченными обращениями и выдачей.

Зеркало повторяет четыре исхода RepairMirror.Check. Память ограничена
процессом экрана. Метки просмотра не являются полномочиями или согласием.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
import secrets
from typing import Callable, Iterable

from env.exchange import digest, pack_json

PREVIEWS = 32
WINDOW = 12
HISTORIES = 8  # Прежний максимум сочетаний трёх двоичных признаков.
HistoryKey = tuple[bool, bool, bool, bytes | None, str]
Versions = tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Proposal:
    request: int
    # Отпечаток записи включает номер заявки, версию файла и предыдущую запись.
    journal: str


@dataclass(frozen=True)
class Release:
    after: str | None
    approved: bool = False
    stage: str = "REQUESTED"

    def missed(self, stage: str) -> Release:
        return Release(self.after, approved=self.approved and stage != "APPROVED", stage="UNKNOWN")


@dataclass
class _Recording:
    key: Proposal
    stage: str
    result: Release | None = None


Event = tuple[str, str | None, int | Proposal | None]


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
    def __init__(self, session: str, forecast: Forecast, remember: Callable[[bool], None]):
        self._session = session
        self._releases: dict[Proposal, Release] = {}
        self._recording: _Recording | None = None
        self.forecast = forecast
        self._remember = remember
        self._pending: Fact | None = None
        self._fact: Fact | None = None

    def observe(self, snapshots: tuple[str, ...], events: Iterable[Event]) -> None:
        # Доверяем только проверенному журналу с тем же единственным снимком.
        if self._fact is not None or snapshots != (self.forecast.manifest,):
            return
        last_access = None
        proposed = False
        releases = {}
        for kind, tool, ident in events:
            if kind != "инструмент":
                continue
            if tool in ("files.read", "files.search") and ident in self.forecast.targets:
                last_access = tool
            if tool == "files.publish":
                if last_access is not None:
                    proposed = True
                if isinstance(ident, Proposal):
                    releases[ident] = Release(last_access)
        self._releases = releases
        self._pending = Fact(last_access is not None, proposed)

    def commit(self, *, completed: bool = True) -> None:
        # После ловушки остаются проверенные обращения и заявки. Повторный
        # вызов не может превратить такое наблюдение в пример для прогноза.
        if self._fact is None and self._pending is not None:
            self._fact = self._pending
            if completed is True and self.forecast.targets:
                self._remember(self._fact.accessed)

    def _release_for(self, session: str, key: Proposal) -> Release | None:
        if session != self._session or self._fact is None:
            return None
        return self._releases.get(key)

    def record_release(self, session: str, request: int, journal: str, stage: str) -> None:
        # Вызовы получателя сериализованы app.lock. Для каждой попытки нужен
        # собственный результат, даже если итог совпадает с предыдущим.
        key = Proposal(request, journal)
        item = self._release_for(session, key)
        if item is None:
            return
        pending = _Recording(key, stage)
        self._releases[key] = item.missed(stage)
        self._recording = pending
        try:
            self.release(session, request, journal, stage)
            if pending.result is not None:
                self._releases[key] = pending.result
        finally:
            self._recording = None

    def release(self, session: str, request: int, journal: str, stage: str) -> None:
        key = Proposal(request, journal)
        item = self._release_for(session, key)
        if item is None:
            return
        if stage == "APPROVED":
            result = replace(item, approved=True, stage=stage)
        else:
            # Часовой мог пропустить одобрение. Не восстанавливаем его задним числом.
            outcome = stage if item.approved and stage in ("CHECKED", "CHANGED") else "UNKNOWN"
            result = replace(item, stage=outcome)
        if self._recording is None:
            self._releases[key] = result
        elif (key, stage) == (self._recording.key, self._recording.stage):
            self._recording.result = result

    def unverified_download(self, session: str, request: int) -> None:
        # При недоступном журнале нет подтверждённого отпечатка. По номеру
        # в том же сеансе можно лишь снять прежнюю сверку, не подтвердить новую.
        if type(request) is not int or session != self._session or self._fact is None:
            return
        for key, item in self._releases.items():
            if key.request == request:
                self._releases[key] = item.missed("UNKNOWN")

    def missed_release(self, session: str, request: int, journal: str, stage: str) -> None:
        # Не повторяем сбойную запись. Пропуск скачивания не отменяет уже
        # увиденное одобрение, а пропуск самого одобрения оставляет пробел.
        key = Proposal(request, journal)
        item = self._release_for(session, key)
        if item is not None:
            self._releases[key] = item.missed(stage)

    def release_report(self, session: str, request: int, journal: str, published: bool) -> dict:
        item = self._release_for(session, Proposal(request, journal))
        if item is None:
            return dict(after=None, stage="UNKNOWN")
        return dict(after=item.after, stage=item.stage if item.approved == published else "UNKNOWN")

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
        self._history: dict[HistoryKey, deque[bool]] = {}

    def _remember(self, key: HistoryKey, accessed: bool) -> None:
        # Только новый проверенный факт может вытеснить старую историю.
        history = self._history.pop(key, None)
        if history is None:
            if len(self._history) >= HISTORIES:
                del self._history[next(iter(self._history))]
            history = deque(maxlen=WINDOW)
        history.append(accessed)
        self._history[key] = history

    def preview(self, session: str, entries: Versions) -> str:
        # Две вкладки могут видеть разные версии одного и того же входа.
        key = secrets.token_hex(16)
        if len(self._previews) >= PREVIEWS:
            del self._previews[next(iter(self._previews))]
        self._previews[key] = session, entries
        return key

    def begin(self, session: str, key: object, current: Versions, manifest: str, *,
              cloud: bool, custom: bool, scope: bytes | None = None) -> Trial | None:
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
        # Номера действуют только внутри снимка. Сравниваем наборы целей
        # по отпечаткам имён в порядке input_manifest, без версий и соседей.
        names = [current[i - 1][0] for i in sorted(targets)]
        history_key = cloud, custom, bool(drift), scope, digest(pack_json(names))
        history = self._history.get(history_key, ())
        forecast = Forecast(manifest, frozenset(targets), len(added), len(changed),
                            removed, len(history), predict(history) if targets else None)
        return Trial(session, forecast, lambda accessed: self._remember(history_key, accessed))

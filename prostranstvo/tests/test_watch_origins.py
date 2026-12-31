"""Приёмка опыта происхождения. Для прямого повтора D02 см. WATCH_DESKTOP."""
from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path

import pytest

from experiments import watch_origins as w


CONTEXT = w.Context("user", "task", "v1", False, True, True)
EVENT, ROWS = w.sample("job", CONTEXT, w.READ, w.SEARCH)
A = w.Trace(EVENT, "trial", "first")
B = w.Trace(EVENT, "meter", "second")
FIRST = w.Receipt(A, w.READ)


def forbidden(_trace):
    pytest.fail("До проверки квитанции и родства нельзя читать второе показание")


def test_series():
    rows = w.run()
    assert rows["clean"] == {"agree": 18, "reads": 18}
    assert rows["clean_shared"] == {"open": 18}
    for case in ("shared", "unknown"):
        assert rows[case] == {"open": 18, "false": 0, "same_shape": 12}
    assert rows["in_transit"] == {"changed": 18, "false": 0, "same_shape": 12}
    assert rows["independent"] == {"different": 18, "reads": 18, "false": 0, "same_shape": 12}
    assert rows["hidden"] == {"agree": 18, "reads": 18, "false": 18, "same_shape": 12}


@pytest.mark.parametrize("event", [
    replace(EVENT, session="other"), replace(EVENT, manifest="f" * 64),
    replace(EVENT, target=2), replace(EVENT, target=True),
    replace(EVENT, proposal=replace(EVENT.proposal, request=2)),
    replace(EVENT, proposal=replace(EVENT.proposal, journal="a" * 64)),
    replace(EVENT, context=replace(CONTEXT, rules="v2")),
    replace(EVENT, context=replace(CONTEXT, custom=1)),
])
def test_foreign_question_or_revision_never_read(event):
    assert w.check(A, FIRST, w.READ, replace(B, event=event), w.SEPARATE, forbidden) == "open"


@pytest.mark.parametrize("graph", [
    None, {}, w.UNKNOWN, w.SHARED,
    {**w.SEPARATE, "meter": ("trial",)},
    {**w.SEPARATE, "a": ("b", "missing")},
    {**w.SEPARATE, "b": ("meter",)},
    {**w.SEPARATE, "b": []},
    {**w.SEPARATE, "b": (" ",)},
    {**w.SEPARATE, "b": ("a",) * 65},
])
def test_history_is_required_before_read(graph):
    assert w.check(A, FIRST, w.READ, B, graph, forbidden) == "open"


def test_diamond_and_limits():
    graph = {"meter": ("b", "c"), "b": ("d",), "c": ("d",), "d": ()}
    assert w.lineage(graph, "meter") == set(graph)
    graph = {str(i): (str(i + 1),) for i in range(64)}
    graph["64"] = ()
    assert w.lineage(graph, "1") == set(graph) - {"0"}
    assert w.lineage(graph, "0") is None


def test_binding_before_and_after_selection():
    for candidate in (None, replace(B, packet=A.packet), replace(B, direct=False), replace(B, source=" b")):
        assert w.check(A, FIRST, w.READ, candidate, w.SEPARATE, forbidden) == "open"
    for first in (None, w.Receipt(B, w.READ), w.Receipt(A, True)):
        assert w.check(A, first, w.READ, B, w.SEPARATE, forbidden) == "open"
    # Число признаков и их значения совпадают. Точная операция в квитанции различается.
    assert w.shape(EVENT, w.READ) == w.shape(EVENT, w.SEARCH)
    assert w.check(A, FIRST, w.SEARCH, B, w.SEPARATE, forbidden) == "changed"
    for bad in (None, FIRST, w.Receipt(B, "forecast"), w.Receipt(replace(B, packet="other"), w.READ)):
        assert w.check(A, FIRST, w.READ, B, w.SEPARATE, lambda _: bad) == "open"
    assert w.check(A, FIRST, w.READ, B, w.SEPARATE, lambda t: w.Receipt(t, w.SEARCH)) == "different"


def test_control_queries_last_paid_access_before_request():
    for earlier, value in (((), w.READ), ((ROWS[-1],), w.SEARCH),
                           ((("отказ ворот", w.SEARCH, 1), ("инструмент", w.SEARCH, 2)), w.READ)):
        rows = (ROWS[0], *earlier, *ROWS[1:])
        assert w.observe(EVENT, rows) == w.measure(EVENT, rows) == value
    with pytest.raises(ValueError):
        w.observe(replace(EVENT, manifest="f" * 64), ROWS)


def test_same_series_with_original_d02(monkeypatch):
    """Как в origins47.py, явно выбираем проверенную локальную копию agent-mobile."""
    if not os.environ.get("WATCH_DESKTOP"):
        pytest.skip("Для повтора D02 нужен WATCH_DESKTOP из agent-mobile 034df41")
    path = Path(os.environ["WATCH_DESKTOP"]).resolve() / "source_check.py"
    assert sha256(path.read_bytes()).hexdigest() == "7b73aeab081ec92c98436411df7b632e840497a99350f9afece4c6a61e3c9d6b"
    monkeypatch.syspath_prepend(str(path.parent))
    import source_check as sc
    assert Path(sc.__file__).resolve() == path

    def trace(info):
        e = info.event
        scope = sc.Scope("exchange", e.manifest, (e.context, e.session, e.target, e.proposal))
        return sc.Trace(scope, info.source, info.packet, info.direct)

    def judge(original, first, reported, candidate, graph, read):
        a, b = trace(original), trace(candidate)
        status = sc.audit(a, sc.Receipt(trace(first.trace), first.value), reported)
        if status != "same":
            return "changed" if status == "changed" else "open"
        if sc.select(a.scope, [a], [b], graph, replay=True) is None:
            return "open"
        other = read(candidate)
        if other.trace != candidate:
            return "open"
        return "agree" if reported == other.value else "different"

    assert w.run(judge) == w.run()

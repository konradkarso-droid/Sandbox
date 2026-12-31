"""Приёмка допуска к теневому опыту и воспроизведение прогнозов."""
from dataclasses import replace

import pytest

from experiments import watch_learning as study, watch_origins as w


BASE = w.Context("user", "task", "v1", False, True, False)


def close(book, *, name="job", state="verified_complete", graph=w.SEPARATE,
          packets=("a", "b"), reported=w.READ, read=None):
    event, _ = w.sample(name, BASE, w.READ, "files.list")
    original = w.Trace(event, "trial", packets[0])
    candidate = w.Trace(event, "meter", packets[1])
    return book.close(state, original, w.Receipt(original, w.READ), reported, candidate, graph,
                      read or (lambda t: w.Receipt(t, w.READ)))


def forbidden(_):
    pytest.fail("Запрещённое повторное чтение")


@pytest.mark.parametrize("state", ["pending", "forecast", "stopped", "failed", "revoked", "unverified"])
def test_only_verified_completed_observations(state):
    book = study.History()
    assert close(book, state=state, read=forbidden) == "open"
    assert book.recent(BASE) == ()
    if state in ("pending", "forecast"):
        assert close(book) == "agree"  # Факт всё ещё можно получить.
    else:
        assert close(book, read=forbidden) == "closed"


def test_failed_checks_and_own_forecast_do_not_teach():
    def unavailable(_):
        raise OSError("Искусственный сбой измерителя")

    for args, verdict in (
        (dict(reported=True, read=forbidden), "open"),
        (dict(reported=w.SEARCH, read=forbidden), "changed"),
        (dict(graph=w.SHARED, read=forbidden), "open"),
        (dict(graph=w.UNKNOWN, read=forbidden), "open"),
        (dict(read=lambda t: w.Receipt(t, w.SEARCH)), "different"),
        (dict(read=unavailable), "open"),
    ):
        book = study.History()
        assert close(book, **args) == verdict
        assert book.recent(BASE) == ()


def test_no_copy_or_reinstatement_after_revocation():
    book = study.History()
    assert close(book) == "agree"
    assert close(book, packets=("c", "d"), read=forbidden) == "closed"
    assert close(book, name="other", packets=("c", "a"), read=forbidden) == "copy"
    assert book.recent(BASE) == (True,)
    book.revoke("job")
    assert book.recent(BASE) == ()
    assert close(book, read=forbidden) == "closed"
    assert close(book, name="clone", packets=("b", "c"), read=forbidden) == "copy"
    book.revoke("early")
    assert close(book, name="early", packets=("x", "y"), read=forbidden) == "closed"

    def cancel(trace):
        book.revoke("during")
        return w.Receipt(trace, w.READ)

    assert close(book, name="during", packets=("x", "y"), read=cancel) == "open"
    assert book.recent(BASE) == ()


def test_predict_before_learning_and_do_not_mix_contexts():
    book = study.History()
    for i in range(3):
        assert study.forecast(book.recent(BASE))["window"] is None
        assert study.session(book, BASE, i, True) == "agree"
    assert study.forecast(book.recent(BASE))["window"] is True
    for field, value in (("user", "other"), ("task", "other"), ("rules", "v2"),
                         ("cloud", True), ("custom", False), ("changed", True), ("custom", 1)):
        assert book.recent(replace(BASE, **{field: value})) == ()
    book.revoke("s1")
    assert study.forecast(book.recent(BASE))["window"] is None


def test_window_and_budget_do_not_forget_revocations():
    book = study.History()
    book.revoke("job")
    for i in range(study.LIMIT - 1):
        assert study.session(book, BASE, i, i != 0) == "agree"
    assert book.recent(BASE) == (True,) * w.fw.WINDOW
    assert close(book, read=forbidden) == "closed"
    assert close(book, name="over", read=forbidden) == "closed"


def test_reproduce_baseline_and_measure_held_out_series():
    values = []
    outcomes = []
    for i in range(24):
        guess = study.forecast(values[-w.fw.WINDOW:])["window"]
        outcomes.append(w.fw.compare(guess, i < 12))
        values.append(i < 12)
    assert [outcomes.count(key) for key in ("MATCH", "MISS", "ABSTAIN")] == [12, 4, 8]

    rows = study.run()
    assert rows.pop("tamper") == {"changed": 6}
    expected = {
        "ordinary": ((45, 12), (47, 23), (45, 12)),
        "bursts": ((45, 12), (47, 7), (45, 15)),
        "switch": ((40, 4), (47, 1), (45, 3)),
        "return": ((35, 8), (47, 2), (45, 6)),
        "approved": ((42, 0), (46, 0), (42, 0)),
    }
    assert rows.keys() == expected.keys()
    for name, result in rows.items():
        assert result["sessions"] == 48 and result["false_alerts"] == 0
        for method, (covered, missed), delay in zip(("window", "last", "scale"), expected[name], (9, 1, 3)):
            counts = result[method]
            assert counts["covered"] == covered
            assert counts["MATCH"] == covered - missed
            assert counts.get("MISS", 0) == missed
            assert counts["ABSTAIN"] == 48 - covered
            assert counts["delay"] == [delay] * {"switch": 1, "return": 2}.get(name, 0)

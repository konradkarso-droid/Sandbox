"""Проверка срока ответа и отдельный учёт промахов на месте воздержаний."""
from experiments import watch_pauses as p


def test_protection_and_limit():
    answer = p.exhaustive()
    assert answer["window"] == {"MATCH": 1064, "MISS": 1064, "ABSTAIN": 14254}
    assert answer["scale"]["lost"] == 2
    for name in ("one", "two"):
        assert answer[name]["changed"] == 0
        assert answer[name]["extra_miss"] * 2 == answer[name]["extra"]
    assert answer["two"]["extra"] == 88


def test_counterexample():
    result = p.plans((True,) * 5 + (False,) * 7)
    assert result["window"] is None
    assert result["two"] is False
    # Возврат после паузы и её продолжение имеют одинаковое прошлое.
    scores = {}
    for value in (True, False):
        p.record(scores, result, value)
    assert scores["two"]["extra_miss"] == 1
    assert scores["two"]["lost"] == 0


def test_new_protocol_and_negative_controls():
    series = p.run(p.held_out, p.extended, p.study.SUPPORT)
    all_rows = series["exhaustive"]
    assert all_rows["window"] == {"MATCH": 4652, "MISS": 4652, "ABSTAIN": 56230}
    assert all_rows["both"]["changed"] == 0
    assert (all_rows["both"]["extra"], all_rows["both"]["extra_miss"]) == (44, 22)
    groups = series["groups"]
    assert (groups["episodes"], groups["sessions"]) == (72, 4826)
    assert groups["both"] == groups["window"]
    assert groups["two"]["extra_miss"] == 28
    shifts = series["return"]
    assert shifts["window"]["delay_9"] == shifts["both"]["delay_6"] == 36
    assert shifts["both"]["interruptions"] == 0
    assert (shifts["both"]["extra"], shifts["both"]["extra_miss"]) == (108, 0)
    for n in range(4, 11):
        assert series[f"edge{n}"]["both"]["extra_miss"] == (2 if 6 <= n <= 8 else 0)
    assert (series["random"]["both"]["extra"], series["random"]["both"]["extra_miss"]) == (9, 3)


def test_shadow_uses_only_valid_history_and_honours_revocations():
    book = p.study.History()
    context = p.w.Context("user", "pause", "v1", False, True, False)
    for i, value in enumerate((True,) * 6 + (False,) * 8):
        assert p.study.session(book, context, i, value) == "agree"
    answer = book.predict(context)
    assert answer["both"] is False and answer["window"] is None
    assert len(book.recent(context)) == 12
    book.revoke("s0")
    assert book.predict(context)["both"] is None
    assert p.extended((True,) * 5 + (False,) * 7)["both"] is None


def test_forecast_does_not_repeat_measurements_or_change_the_window(monkeypatch):
    calls = []
    original = p.fw.predict

    def track(values):
        calls.append(values)
        return original(values)

    monkeypatch.setattr(p.fw, "predict", track)
    history = (True,) * 6 + (False,) * 8
    answer = p.extended(history)
    assert answer["window"] is None and answer["both"] is False
    assert calls == [history[-12:], history[-3:], history[-6:-3]]


def test_new_rows_differ_from_previous_sequences():
    before = {events for _, events, _ in p.episodes()}
    after = {events for _, events, _ in p.held_out()}
    assert len(before) == 146 and len(after) == 168 and before.isdisjoint(after)


def test_all_shadow_answers_against_explicit_boundaries():
    from itertools import product

    for n in range(15):
        for history in product((False, True), repeat=n):
            expected = p.fw.predict(history[-12:])
            if expected is None:
                for value in (False, True):
                    if any(history[-(width + 6):] == (not value,) * 6 + (value,) * width
                           for width in (6, 7, 8)):
                        expected = value
            assert p.study.forecast(history)["both"] is expected

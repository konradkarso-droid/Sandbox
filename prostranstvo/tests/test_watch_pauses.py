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

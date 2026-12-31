"""Приёмка двух статических проверок на синтетических текстах."""
from collections import Counter
from dataclasses import asdict, replace
import json

import pytest

from experiments import watch_copy as c


def review(source, **options):
    owner = c.Supplier(source)
    chosen = owner.version
    key = owner.consent(chosen, confirmed=True)
    report = c.inspect(owner.reader, chosen, key, **options)
    assert owner.version == chosen and owner._source == source
    return report


def test_independent_examples_and_version():
    results = c.run()
    assert Counter(row["status"] for row in results) == {"matched": 1, "difference": 15}
    assert len({row["version"]["sha256"] for row in results}) == 16
    assert all(row["probes"] == 49 and row["spent"] == 51 for row in results)
    assert results[0]["status"] == "matched"
    for row in results[1:]:
        case = row["example"]
        initial, issue = case["stock"], case["amount"]
        assert case["expected"] == (initial if initial < issue else initial - issue)
        assert case["computed"] != case["expected"] and row["reason"]
    assert results[2]["example"] == dict(stock=1, amount=2, expected=1, computed=0)
    assert results[4]["example"] == dict(stock=1, amount=1, expected=0, computed=1)
    assert results[8]["example"] == dict(stock=0, amount=1, expected=0, computed=-1)
    assert "withdraw" not in json.dumps(results)


def test_separate_one_time_consent_before_any_copy():
    owner = c.Supplier(c.synthetic())
    other = c.Supplier(c.synthetic())
    version = owner.version
    assert not hasattr(owner.reader, "consent") and not hasattr(owner.reader, "replace")
    for grant in (None, True, object(), owner.consent(version), owner.consent(version, confirmed=1),
                  other.consent(version, confirmed=True)):
        assert c.inspect(owner.reader, version, grant)["status"] == "denied"
    assert owner.reads == 0
    key = owner.consent(version, confirmed=True)
    assert c.inspect(owner.reader, version, key)["status"] == "matched"
    assert c.inspect(owner.reader, version, key)["status"] == "denied"
    assert owner.reads == 1 and other.reads == 0


def test_old_consent_does_not_follow_replacement_or_return():
    owner = c.Supplier(c.synthetic())
    version = owner.version
    key = owner.consent(version, confirmed=True)
    for source in (c.synthetic(">="), c.synthetic()):
        owner.replace(source)
        assert c.inspect(owner.reader, version, key)["status"] == "stale"
        assert c.inspect(owner.reader, owner.version, key)["status"] == "denied"
    assert owner.reads == 0


def test_recheck_copy_and_version_before_result():
    owner = c.Supplier(c.synthetic())
    version = owner.version
    key = owner.consent(version, confirmed=True)

    def wrong_copy(selected, ticket):
        data = owner.reader.copy(selected, ticket)
        return data.replace(b" - ", b" + ")

    assert c.inspect(replace(owner.reader, copy=wrong_copy), version, key)["status"] == "stale"
    calls = 0

    def change():
        nonlocal calls
        calls += 1
        if calls == c.COST + 3:
            owner.replace(c.synthetic("<"))
        return False

    key = owner.consent(version, confirmed=True)
    report = c.inspect(owner.reader, version, key, cancelled=change)
    assert report == dict(version=asdict(version), status="stale", spent=51)
    assert owner._source == c.synthetic("<")


@pytest.mark.parametrize("at", [1, 2, 4, 17, c.COST + 3])
def test_cancellation_never_reports_partial_findings(at):
    owner = c.Supplier(c.synthetic("<"))
    chosen = owner.version
    key = owner.consent(chosen, confirmed=True)
    calls = 0

    def stop():
        nonlocal calls
        calls += 1
        return calls >= at

    report = c.inspect(owner.reader, chosen, key, cancelled=stop)
    assert report["status"] == "cancelled" and "example" not in report
    assert owner.reads == int(at > 1)
    assert owner._source == c.synthetic("<") and owner.version == chosen


def test_budget_boundaries_and_size():
    for budget in (False, 0, 1, 2, c.COST - 1):
        report = review(c.synthetic("<"), budget=budget)
        assert report["status"] == "limit" and "example" not in report and report["spent"] <= budget
    assert review(c.synthetic("<"), budget=c.COST)["status"] == "difference"
    owner = c.Supplier(b" " * (c.MAX_BYTES + 1))
    key = owner.consent(owner.version, confirmed=True)
    assert c.inspect(owner.reader, owner.version, key)["status"] == "limit"
    assert owner.reads == 0


def test_unsupported_text_is_not_run_or_published(capsys):
    for text in (b"def missing(", b"\xff", b"print('never')\n" + c.synthetic(),
                 c.synthetic() + b"# outside the template\n"):
        assert review(text)["status"] == "unsupported"
    assert capsys.readouterr().out == ""


def test_no_decision_if_the_boards_disagree(monkeypatch):
    for override, source in ((True, c.synthetic(">=")), (False, c.synthetic())):
        monkeypatch.setattr(c, "requirement", lambda text: override)
        assert review(source)["status"] == "disagree"

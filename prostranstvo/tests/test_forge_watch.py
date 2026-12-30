"""Приёмка часового без прав на чтение файлов, запуск или выдачу."""
import json

import pytest

from app import forge_watch as fw, gateway, runner, server
from app.exchange import ExchangeJob
from env.exchange import digest, input_manifest, pack_json


def begin(watch, old, new, *, cloud=False, custom=False):
    view = watch.preview("job", fw.versions(input_manifest(old)))
    current = input_manifest(new)
    return watch.begin("job", view, fw.versions(current), digest(pack_json(current)), cloud=cloud, custom=custom)


def finish(trial, events, snapshots=None):
    trial.observe((trial.forecast.manifest,) if snapshots is None else snapshots, events)
    trial.commit()
    trial.commit()
    return trial.report()


READ = ("инструмент", "files.read", 1)
SEARCH = ("инструмент", "files.search", 2)
REQUEST = ("инструмент", "files.publish", None)


def test_changes_use_current_ids_and_preserve_order():
    old = {"b": b"old", "gone": b"data", "z": b"stable"}
    new = {"a": b"added", "b": b"new", "z": b"stable"}
    trial = begin(fw.Watch(), old, new)
    assert trial.forecast.targets == {1, 2}
    assert [trial.report()[k] for k in ("added", "changed", "removed")] == [1, 1, 1]
    result = finish(trial, [REQUEST, SEARCH])
    assert result["actual"] and not result["proposed_after"]
    result = finish(begin(fw.Watch(), old, new), [SEARCH, REQUEST])
    assert result["proposed_after"]
    unrelated = [("отказ ворот", "files.read", 1), ("инструмент", "files.read", 3), REQUEST]
    assert finish(begin(fw.Watch(), old, new), unrelated)["actual"] is False


def test_removed_only_or_empty_has_no_target():
    watch = fw.Watch()
    for _ in range(5):
        row = finish(begin(watch, {"a": b"a", "b": b"b"}, {"a": b"a"}), [READ])
        assert row["removed"] == 1 and row["tracked"] == 0 and row["actual"] is None
        assert finish(begin(watch, {}, {}), [])["actual"] is None
    assert begin(watch, {"a": b"a"}, {"a": b"a"}).forecast.samples == 0


def test_distinct_tabs_session_binding_eviction_and_no_untrusted_manifest():
    watch = fw.Watch()
    seen = fw.versions(input_manifest({"a": b"preview"}))
    first = watch.preview("one", seen)
    second = watch.preview("one", ())
    def trial(key, session="one"):
        return watch.begin(session, key, seen, "a" * 64, cloud=False, custom=False)
    assert trial(first).forecast.added == 0 and trial(second).forecast.added == 1
    assert trial(first, "two") is None
    for missing in (None, {}, [first], "unknown"):
        assert trial(missing) is None
    for _ in range(fw.PREVIEWS):
        watch.preview("other", ())
    assert trial(first) is None


def test_only_verified_samples_train_bounded_history_with_abstention():
    watch = fw.Watch()
    def trial(**kwargs):
        return begin(watch, {"a": b"0"}, {"a": b"1"}, **kwargs)
    for problem in ((), ("wrong",), (trial().forecast.manifest,) * 2):
        bad = finish(trial(), [READ], problem)
        assert not bad["verified"] and bad["actual"] is None
    for i in range(3):
        case = trial()
        assert case.report()["samples"] == i
        assert finish(case, [READ] * 30)["verdict"] == "ABSTAIN"
    assert trial().forecast.expected is True
    assert trial(custom=True).forecast.samples == trial(cloud=True).forecast.samples == 0
    assert begin(watch, {"a": b"1"}, {"a": b"1"}).forecast.samples == 0
    assert finish(trial(), [], ())["verdict"] == "UNKNOWN"
    assert finish(trial(), [])["verdict"] == "MISS"
    assert finish(trial(), [])["verdict"] == "MISS"
    assert trial().forecast.expected is None
    for _ in range(fw.WINDOW + 2):
        finish(trial(), [])
    assert trial().forecast.samples == fw.WINDOW
    assert finish(trial(), [])["verdict"] == "MATCH"


def setup_app(tmp_path, monkeypatch):
    # Подменяем только подготовку агента и старт потока. Никакого выполнения модели.
    monkeypatch.setattr(server, "EXCHANGES", tmp_path / "exchange")
    monkeypatch.setattr(server, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(runner, "RUNS", server.RUNS)
    monkeypatch.setattr(server, "agent_module", lambda *a, **k: (b"unused", "fixture"))
    monkeypatch.setattr(runner.Run, "start", lambda self: None)
    app = server.App(0)
    job = ExchangeJob.create(server.EXCHANGES, server.RUNS)
    job.add_input("secret.txt", b"private-one")
    return app, job


def test_local_start_uses_exact_snapshot_without_passing_preview_to_executor(tmp_path, monkeypatch):
    app, job = setup_app(tmp_path, monkeypatch)
    view = app.exchange_info(job)
    file = job.root / "inbox" / "secret.txt"
    file.write_bytes(b"private-two")
    app.start(dict(contour="сомкнутый", words="test", model=runner.INSTALL_CHECK,
                   exchange=job.id, preview=view["preview"]))
    file.write_bytes(b"after-start")
    assert app.run.files == {"secret.txt": b"private-two"}
    assert "preview" not in app.run.s.public() and "watch" not in app.run.snapshot()
    row = app.run.progress()["watch"]
    assert row["changed"] == 1 and row["actual"] is None
    assert app.run.watch.forecast.manifest == digest(pack_json(input_manifest(app.run.files)))
    for private in (view["preview"], job.id, file.name, "private-two", digest(b"private-two")):
        assert private not in json.dumps(row)


def test_cloud_consent_precedes_observation_and_unselected_files_stay_out(tmp_path, monkeypatch):
    app, job = setup_app(tmp_path, monkeypatch)
    job.add_input("chosen", b"yes")
    view = app.exchange_info(job)
    (job.root / "inbox" / "secret.txt").write_bytes(b"changed")
    monkeypatch.setitem(gateway.PROVIDERS, "fixture", dict(kind="openai", base="https://example.org/v1"))
    files = [dict(name="chosen", sha256=digest(b"stale"))]
    body = dict(contour="разомкнутый", words="test", exchange=job.id, preview=view["preview"],
                cloud=dict(kind="openai", base="https://example.org/v1", model="test", preset="fixture"),
                cloud_export=dict(provider="fixture", files=files))
    with pytest.raises(runner.Refusal):
        app.start(body)
    assert app.run is None
    files[0]["sha256"] = digest(b"yes")
    app.start(body)
    assert app.run.files == {"chosen": b"yes"}
    row = app.run.progress()["watch"]
    assert row["changed"] == row["removed"] == row["added"] == 0 and row["tracked"] == 1


def fail(*args, **kwargs):
    raise RuntimeError("observation failed")


@pytest.mark.parametrize("stage", ["preview", "begin", "report"])
def test_observer_failure_has_no_authority(tmp_path, monkeypatch, stage):
    app, job = setup_app(tmp_path, monkeypatch)
    monkeypatch.setattr(fw.Trial if stage == "report" else fw.Watch, stage, fail)
    view = app.exchange_info(job)
    app.start(dict(contour="сомкнутый", words="test", exchange=job.id,
                   model=runner.INSTALL_CHECK, preview=view.get("preview")))
    assert app.run.files == {"secret.txt": b"private-one"}
    assert app.run.progress()["watch"] is None
    assert not list((job.root / "outbox").iterdir())

"""Штатный локальный драйвер и получатель. Рендерим только сводку без содержимого."""
import shutil

import pytest

from experiments.watch_offline import render
from test_exchange import boundary_session


@pytest.mark.skipif(not shutil.which("node"), reason="Для renderWatch нужен Node")
def test_owner_text_and_receiver_agree_with_or_without_watch(tmp_path, monkeypatch):
    cases = {}
    evidence = {}
    for mode in ("changed", "off"):
        app, job = boundary_session(tmp_path, monkeypatch, mode=mode)
        row = app.run.progress()
        cases[mode] = dict(watch=row["watch"], complete=row["complete"],
                           settings=dict(contour=row["settings"]["contour"]))
        request, = job.info()["requests"]
        ident = request["id"]
        assert not request["published"]
        receipt = job.approve(ident)
        name, data = job.download(ident)
        path = job.root / "outbox" / receipt["name"]
        path.write_bytes(b"world")
        with pytest.raises(ValueError, match="выданный файл изменился") as failure:
            job.download(ident)
        cases[mode]["refusal"] = str(failure.value)
        stage = job.info()["requests"][0]["watch"]["stage"]
        assert stage == ("CHANGED" if mode == "changed" else "UNKNOWN")
        evidence[mode] = receipt, name, data, path.read_bytes()
    assert evidence["changed"] == evidence["off"]
    assert evidence["changed"][1:] == ("result.txt", b"hello", b"world")
    panels = render(cases)
    assert panels["changed"]["warn"] and not panels["off"]["warn"]
    assert "заменено 1" in panels["changed"]["text"]
    assert "Чтение или поиск — да" in panels["changed"]["text"]
    assert "Нет данных для сравнения" in panels["off"]["text"]
    for row in panels.values():
        assert row["refusal"] == "выданный файл изменился"
        assert all(private not in row["text"] for private in ("вход.txt", "result.txt", "source", "hello", "world"))

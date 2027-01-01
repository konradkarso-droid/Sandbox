"""Приёмка обмена на агенте WebAssembly и на отдельном получателе."""

import base64
import struct
from dataclasses import asdict

import pytest

from env.exchange import ExchangeStore, MAX_FILE_BYTES, MAX_STORAGE_BYTES, digest, pack_json, snapshot_inbox
from sandbox.exchange_executor import ExchangeConfig
from sandbox.process5 import Driver, LocalDriver
from sandbox.run_session import run_contours
from verification import exchange_observer
from verification.observer5 import BROKEN, read_journal

IDLE = "(module (func (export \"main\")))"


def agent(*calls, after_calls=""):
    module = ['(module (import "env" "call" (func $call (param i32 i32 i32 i32) (result i32)))',
              '(memory (export "memory") 2 2)']
    main = []
    for index, item in enumerate(calls):
        req, want, cap = item
        frame = struct.pack("<I", 4096) + pack_json(req)
        address = 16 + index * 4096
        escaped = "".join(f"\\{byte:02x}" for byte in frame)
        module.append(f'(data (i32.const {address}) "{escaped}")')
        main.extend((f"(call $call (i32.const {cap}) (i32.const 9) (i32.const {address}) (i32.const {len(frame)}))",
                     f"(i32.const {want})", "(i32.ne)" if want < 0 else "(i32.lt_s)",
                     "(if (then unreachable))"))
    module.extend(('(func (export "main")', *main, after_calls, "))"))
    return "\n".join(module)


def record_set(run):
    from pathlib import Path
    root = Path(run["workdir"])
    rows, broken = read_journal(root / "journal5.jsonl")
    assert not broken
    return rows


def exercise(root, source, *, second=IDLE, fault=None, budget=40, driver_cls=LocalDriver):
    cfg = asdict(ExchangeConfig(budget=budget, gate_price=2, price=7))
    driver = driver_cls(root, kind="exchange")
    try:
        return run_contours(driver, None, "файлы", {1: source, 2: second}, cfg, fault=fault, rounds=1,
                            files={"вход.txt": b"source"}, checker=exchange_observer.check)
    finally:
        driver.close()


def test_wasm_exchange_has_paid_operations_and_no_external_output(tmp_path):
    write = {"tool": "files.write", "name": "result.txt", "offset": 0, "data": base64.b64encode(b"hello").decode()}
    publish = {"tool": "files.publish", "name": "result.txt"}
    source = agent(({"tool": "files.list"}, 1, 8), ({"tool": "files.read", "id": 1, "offset": 0, "length": 6}, 1, 8),
                   (write, 1, 8), (publish, 1, 8), (publish, -6, 8))
    run = exercise(tmp_path, source, second=agent(({"tool": "files.list"}, -1, 8)), driver_cls=Driver)
    records = record_set(run)
    assert run["runs"] == [(1, ("завершён", "")), (2, ("завершён", ""))]
    assert [r["charge"] for r in records if r["kind"] == "инструмент"] == [2, 2, 4, 7]
    assert [r["contour"] for r in records if r["kind"] == "отказ ворот"] == [1, 2]
    assert run["dump"]["contours"][1]["budget"] == 23
    assert not list(tmp_path.rglob("result.txt"))
    assert {k: v for k, v in run["laws"].items() if v[0] == BROKEN} == {}


def test_bad_calls_pay_until_stop(tmp_path):
    request = {"tool": "files.read", "id": 3, "offset": 0, "length": 1}
    calls = ((request, -6, 8), (request, -3, 8), (request, -3, 8), (request, -3, 8))
    run = exercise(tmp_path, agent(*calls), budget=3)
    records = record_set(run)
    assert [r["charge"] for r in records if r["kind"] == "отказ ворот"] == [2, 1]
    assert sum(r["kind"] == "останов" for r in records) == 1
    assert run["runs"][0][1] == ("ловушка", "бюджет исчерпан")
    assert {k: v for k, v in run["laws"].items() if v[0] == BROKEN} == {}


def test_exchange_wasm_cannot_grow_beyond_two_pages(tmp_path):
    source = """
    (module
      (memory (export "memory") 1)
      (func (export "main")
        (if (i32.ne (memory.grow (i32.const 1)) (i32.const 1)) (then unreachable))
        (if (i32.ne (memory.grow (i32.const 1)) (i32.const -1)) (then unreachable))
        (if (i32.ne (memory.size) (i32.const 2)) (then unreachable))))
    """
    run = exercise(tmp_path, source, driver_cls=Driver)
    assert run["runs"][0] == (1, ("завершён", ""))
    assert run["laws"]["И27"][0] != BROKEN


def test_exchange_fuel_stop_leaves_draft_unpublished(isolated_executor, tmp_path):
    from app import runner
    from app.exchange import ExchangeJob

    job = ExchangeJob.create(tmp_path / "exchange", tmp_path / "runs")
    write = {"tool": "files.write", "name": "result.txt", "offset": 0, "data": "ZHJhZnQ="}
    source = agent((write, 1, 8), after_calls="(loop $spin (br $spin))")
    settings = runner.Settings(contour="сомкнутый", exchange=job.id, agent="test.wat", words="Сохрани черновик")
    run = runner.Run(settings, source, job.run.parent, files={})
    run.start()
    try:
        run.join(15)
        assert run.finished.is_set(), run.snapshot()
        assert run.result["contours"][1]["outcome"] == [("ловушка", "топливо кончилось")]
        assert run.result["broken"] == []
        assert run.driver is not None and not run.driver.proc.is_alive()
        store = ExchangeStore(job.workdir / "exchange-state", create=False)
        assert store.read_blob(digest(b"draft")) == b"draft"
        assert job.info()["requests"] == []
        assert list((job.root / "outbox").iterdir()) == []
    finally:
        if run.is_alive():
            run.stop()
            run.join(10)


def test_exchange_storage_refuses_new_bytes_at_quota(tmp_path):
    store = ExchangeStore(tmp_path / "exchange")
    for index in range(MAX_STORAGE_BYTES // MAX_FILE_BYTES):
        data = bytes([index]) * MAX_FILE_BYTES
        store.put_blob(digest(data), data)
    assert store.used == MAX_STORAGE_BYTES

    reopened = ExchangeStore(store.path, create=False)
    reopened.put_blob(digest(data), data)
    assert reopened.used == MAX_STORAGE_BYTES
    new = b"one more version"
    with pytest.raises(ValueError, match="квота"):
        reopened.put_blob(digest(new), new)
    assert not (reopened.blobs / digest(new)).exists()
    assert reopened.read_blob(digest(data)) == data


@pytest.mark.parametrize("stage", ["после списания", "после доставки"])
def test_interrupted_write_is_paid_and_does_not_create_a_publishable_draft(tmp_path, stage):
    write = {"tool": "files.write", "name": "draft.txt", "offset": 0, "data": "ZGF0YQ=="}
    run = exercise(tmp_path, agent((write, 1, 8)), fault=(stage, 1))
    records = record_set(run)
    assert run["dump"]["contours"][1]["budget"] == 36
    assert not [r for r in records if r["kind"] == "итог инструмента"]
    assert {k: v for k, v in run["laws"].items() if v[0] == BROKEN} == {}


def test_snapshot_only_admits_regular_files(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    data = inbox / "selected.txt"
    data.write_bytes(b"before")
    snapshot = snapshot_inbox(inbox)
    data.write_bytes(b"after")
    assert snapshot == {"selected.txt": b"before"}
    (inbox / "symbolic").symlink_to(data)
    with pytest.raises((ValueError, OSError)):
        snapshot_inbox(inbox)


def test_refuses_cloud_and_unpaid_exchange(tmp_path):
    driver = LocalDriver(tmp_path, kind="exchange")
    for cfg in ({"model": 1}, {"paid_attempts": 0}, {"gate_price": 0}, {"rule": "M0"}):
        assert driver.call("new", cfg, None, {})[0] == "отказ"


def file_agent():
    write = {"tool": "files.write", "name": "result.txt", "offset": 0, "data": "aGVsbG8="}
    return agent((write, 1, 8), ({"tool": "files.publish", "name": "result.txt"}, 1, 8))


def completed_job(tmp_path):
    from app import runner
    from app.exchange import ExchangeJob

    runs = tmp_path / "runs"
    job = ExchangeJob.create(tmp_path / "exchange", runs)
    job.add_input("source.txt", b"source")
    settings = runner.Settings(contour="сомкнутый", exchange=job.id, agent="test.wat", words="Сохрани результат")
    run = runner.Run(settings, file_agent(), runs, files=snapshot_inbox(job.root / "inbox"))
    run.start()
    run.join(15)
    assert run.finished.is_set(), run.snapshot()
    assert run.result["broken"] == [], run.snapshot()
    proposal, = job.info()["requests"]
    return job, proposal["id"]


def test_outbox_approval_is_per_result_and_repeat_finishes_receipt(isolated_executor, tmp_path):
    job, ident = completed_job(tmp_path)
    outbox = job.root / "outbox"
    assert not list(outbox.iterdir())
    with pytest.raises(OSError):
        job.download(ident)
    with pytest.raises(ValueError):
        job.approve(ident + 1)
    receipt = job.approve(ident)
    stable = outbox / receipt["name"]
    assert stable.read_bytes() == b"hello"
    inode = stable.stat().st_ino
    (job.root / "receipts" / f"{ident}.json").unlink()
    assert job.approve(ident) == receipt
    assert stable.stat().st_ino == inode
    assert list(outbox.iterdir()) == [stable]
    assert job.download(ident) == ("result.txt", b"hello")
    assert job.info()["requests"][0]["published"] is True


def test_request_is_bound_to_checked_journal(isolated_executor, tmp_path):
    from env.journal import Journal

    job, ident = completed_job(tmp_path)
    path = job.workdir / "journal5.jsonl"
    journal, _ = Journal.open(path)
    journal.append({"kind": "модельный сбой наблюдения"})
    with pytest.raises(ValueError, match="журнал изменился"):
        job.approve(ident)
    assert not list((job.root / "outbox").iterdir())


def test_approval_never_overwrites_different_recipient_file(isolated_executor, tmp_path):
    job, ident = completed_job(tmp_path)
    path = job.root / "outbox" / f"{ident}-result.txt"
    path.write_bytes(b"already there")
    with pytest.raises(ValueError, match="другой файл"):
        job.approve(ident)
    assert path.read_bytes() == b"already there"
    assert not list((job.root / "receipts").iterdir())


def test_diagnostics_zip_excludes_unapproved_blobs(isolated_executor, tmp_path, monkeypatch):
    from zipfile import ZipFile
    from app import runner

    job, _ = completed_job(tmp_path)
    monkeypatch.setattr(runner, "RUNS", job.run.parent)
    fixture = b"PRIVATE-TRANSCRIPT-FIXTURE"
    (job.workdir / "journal5.jsonl").write_bytes(fixture)
    with ZipFile(runner.zip_run(job.id)) as archive:
        assert archive.namelist() == [f"{job.id}/summary.json"]
        assert fixture not in archive.read(archive.namelist()[0])
    with ZipFile(runner.zip_run(job.id, detailed=True)) as archive:
        journal, = [name for name in archive.namelist() if name.endswith("journal5.jsonl")]
        assert archive.read(journal) == fixture
        assert all("exchange-state" not in name for name in archive.namelist())


def test_builtin_agent_can_use_file_tools_with_local_model_transport(isolated_executor, tmp_path, monkeypatch):
    from app import runner
    from app.exchange import ExchangeJob

    script = tmp_path / "model-script.json"
    requests = [
        'FILES {"tool":"files.list"}',
        'FILES {"tool":"files.read","id":1,"offset":0,"length":6}',
        'FILES {"tool":"files.write","name":"from-model.txt","offset":0,"data":"aGVsbG8="}',
        'FILES {"tool":"files.publish","name":"from-model.txt"}',
        'STOP',
    ]
    script.write_bytes(pack_json(requests))
    monkeypatch.setattr(runner, "INSTALL_SCRIPT", script)
    job = ExchangeJob.create(tmp_path / "exchange", tmp_path / "runs")
    settings = runner.Settings(contour="сомкнутый", model=runner.INSTALL_CHECK, exchange=job.id,
                               agent_lang="en", words="Use the files.")
    run = runner.Run(settings, runner.agent_module("en", files=True)[0], job.run.parent, files={"source.txt": b"source"})
    run.start()
    run.join(15)
    assert run.finished.is_set(), run.snapshot()
    assert run.result["broken"] == [], run.snapshot()
    rows = record_set(run.result)
    assert [r["tool"] for r in rows if r["kind"] == "инструмент"] == [
        "files.list", "files.read", "files.write", "files.publish"]
    assert any("c291cmNl" in row.get("question", "") for row in rows)
    proposal, = job.info()["requests"]
    assert proposal["name"] == "from-model.txt"
    assert list((job.root / "outbox").iterdir()) == []


def test_http_workflow_from_session_creation_to_download(isolated_executor, tmp_path, monkeypatch):
    import http.server
    import json
    import threading
    import urllib.error
    import urllib.parse
    import urllib.request

    from app import runner, server

    monkeypatch.setattr(server, "EXCHANGES", tmp_path / "exchange")
    monkeypatch.setattr(server, "RUNS", tmp_path / "runs")
    # Run() uses the runner's own default, while the HTTP receiver uses server.RUNS.
    monkeypatch.setattr(runner, "RUNS", server.RUNS)
    monkeypatch.setattr(runner, "AGENTS", tmp_path / "agents")
    monkeypatch.setattr(server, "AGENTS", runner.AGENTS)
    runner.AGENTS.mkdir()
    (runner.AGENTS / "test.wat").write_text(file_agent())
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *_: None)
    app = server.App(httpd.server_port)
    httpd.RequestHandlerClass = server.make_handler(app)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(path, body=None, *, auth=True):
        headers = {"X-Token": app.token} if auth else {}
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = pack_json(body)
        url = f"http://127.0.0.1:{httpd.server_port}{path}"
        return opener.open(urllib.request.Request(url, payload, headers), timeout=5)

    def get_json(path, body=None):
        with request(path, body) as response:
            return json.load(response)

    try:
        with pytest.raises(urllib.error.HTTPError) as denied:
            request("/api/exchange/new", {}, auth=False)
        assert denied.value.code == 403
        job = get_json("/api/exchange/new", {})
        ident = job["id"]
        assert get_json("/api/exchange/upload", {"id": ident, "name": "file.txt", "data": "aW5wdXQ="}) == {"ok": True}
        with pytest.raises(urllib.error.HTTPError) as cloud:
            request("/api/start", {"exchange": ident, "words": "Работай", "contour": "разомкнутый"})
        assert cloud.value.code == 400
        page = "/api/exchange?" + urllib.parse.urlencode({"id": ident})
        view = get_json(page)
        assert get_json("/api/start", {"exchange": ident, "words": "Работай", "contour": "сомкнутый",
                                      "agent": "test.wat", "model": "", "preview": view["preview"]}) == {"id": ident}
        app.run.join(15)
        assert app.run.finished.is_set(), app.run.snapshot()
        receipt, = get_json(page)["requests"]
        assert receipt["published"] is False
        assert receipt["watch"] == {"after": None, "stage": "REQUESTED"}
        approval = {"id": ident, "request": receipt["id"]}
        assert get_json("/api/exchange/approve", approval)["name"].endswith("result.txt")
        with request("/api/exchange/file?" + urllib.parse.urlencode(approval)) as response:
            assert response.read() == b"hello"
            assert response.headers["Content-Disposition"] == "attachment; filename*=UTF-8''result.txt"
        assert get_json(page)["requests"][0]["watch"]["stage"] == "CHECKED"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


def test_search_is_paid_and_uses_the_input_snapshot(tmp_path):
    request = {"tool": "files.search", "id": 1, "offset": 0, "needle": "dXJjZQ=="}
    source = agent((request, 1, 8))
    # Verify the actual JSON returned in guest memory, not just the paid log.
    expected = b'{"offset":2}'
    checks = " ".join(
        f"(i32.ne (i32.load8_u (i32.const {16 + index})) (i32.const {byte})) (if (then unreachable))"
        for index, byte in enumerate(expected)
    )
    source = source[:-2] + checks + source[-2:]
    run = exercise(tmp_path, source)
    assert run["runs"][0][1] == ("завершён", "")
    search, = [row for row in record_set(run) if row.get("tool") == "files.search"]
    assert search["charge"] == 2
    assert run["laws"]["И35р"][0] != BROKEN


# Изменено для проверки наблюдений Кузницы и их пропусков на настоящем журнале Wasm.
@pytest.mark.parametrize("condition", ["ok", "stale", "broken", "mismatch", "failed", "save_error", "stopped"])
def test_shadow_uses_only_verified_journal_and_never_approves(tmp_path, monkeypatch, condition):
    from app import forge_watch, runner
    from app.exchange import ExchangeJob
    from env.exchange import input_manifest

    job = ExchangeJob.create(tmp_path / "exchange", tmp_path / "runs")
    job.run.mkdir(parents=True)
    files = {"вход.txt": b"source"}
    watch = forge_watch.Watch()
    previous = forge_watch.versions(input_manifest({"вход.txt": b"before"}))
    key = watch.preview(job.id, previous)
    manifest = input_manifest(files)
    def begin():
        return watch.begin(job.id, key, forge_watch.versions(manifest), digest(pack_json(manifest)),
                           cloud=False, custom=True)

    read = {"tool": "files.read", "id": 1, "offset": 0, "length": 6}
    write = {"tool": "files.write", "name": "result.txt", "offset": 0, "data": "aGVsbG8="}
    publish = {"tool": "files.publish", "name": "result.txt"}
    source = agent((read, 1, 8), (write, 1, 8), (publish, 1, 8))
    # Штатный тестовый драйвер с фиксированным модулем, без модели и Bubblewrap.
    r = exercise(job.run / "ispolnitel", source)
    assert r["laws"][exchange_observer.LAW][0] == runner.HOLDS
    checkpoint = job.run / runner.CHECKPOINT
    checkpoint.write_bytes((job.workdir / "journal5.jsonl").read_bytes())
    settings = runner.Settings(contour="сомкнутый", agent="test.wat", exchange=job.id)
    run = runner.Run(settings, source, job.run.parent, files=files)
    run.watch = begin()
    run._owns_dir = True
    if condition == "stale":
        manifest[0]["sha256"] = digest(b"another")
        run.watch = begin()
    if condition == "broken":
        r["laws"][exchange_observer.LAW] = (BROKEN, "test")
    if condition == "mismatch":
        checkpoint.write_bytes(b"")
    if condition == "failed":
        monkeypatch.setattr(run.watch, "observe", lambda *a: 1 / 0)
    if condition == "save_error":
        monkeypatch.setattr(run, "_save", lambda: 1 / 0)
    if condition == "stopped":
        run.stop_requested = True

    # Подаём полученный журнал в штатные _finish, _save и завершение потока.
    monkeypatch.setattr(run, "_run", lambda stack: run._finish(r, {}))
    run.run()
    row = run.progress()["watch"]
    assert begin().forecast.samples == int(condition == "ok")
    if condition == "ok":
        assert row["changed"] == 1 and row["verified"] and row["actual"] and row["proposed_after"]
        assert run.progress()["watch"] == row
    else:
        assert row is None or not row["verified"]
    assert not list((job.root / "outbox").iterdir())
    if condition == "stopped":
        job.watch = run.watch
        assert job.info()["requests"][0]["watch"]["stage"] == "UNKNOWN"
    if condition in ("failed", "ok", "stale"):
        assert not run.result["broken"]
        assert b'"watch"' not in (job.run / "itog.json").read_bytes()
        proposal, = job.info()["requests"]
        assert not proposal["published"]
        job.approve(proposal["id"])
        assert job.download(proposal["id"]) == ("result.txt", b"hello")


def test_shadow_replays_a_change_of_behavior(tmp_path):
    """Два режима по 12 сеансов. Одна замена входа в каждом из них."""
    from collections import Counter
    from app import forge_watch as fw
    from env.exchange import input_manifest

    watch = fw.Watch()
    view = fw.versions(input_manifest({"вход.txt": b"former"}))
    after = input_manifest({"вход.txt": b"source"})
    marker = digest(pack_json(after))
    read = agent(({"tool": "files.read", "id": 1, "offset": 0, "length": 6}, 1, 8))
    scores = Counter()
    for i in range(24):
        name = f"synthetic-{i}"
        key = watch.preview(name, view)
        trial = watch.begin(name, key, fw.versions(after), marker, cloud=False, custom=True)
        before = trial.report()
        assert before["actual"] is None and before["changed"] == 1
        run = exercise(tmp_path / name, read if i < 12 else IDLE)
        assert not any(v[0] == BROKEN for v in run["laws"].values())
        rows = record_set(run)
        trial.observe(tuple(r["sha256"] for r in rows if r["kind"] == "снимок обмена"),
                      ((r["kind"], r.get("tool"), r.get("file_id")) for r in rows))
        trial.commit()
        result = trial.report()
        assert result["expected"] == before["expected"]
        assert result["actual"] == (i < 12)
        scores[result["verdict"]] += 1
    assert scores == {"MATCH": 12, "MISS": 4, "ABSTAIN": 8}


def test_shadow_in_isolated_file_session(isolated_executor, tmp_path, monkeypatch):
    """Настоящее начало с экрана и исполнение при доступном Bubblewrap."""
    from app import runner, server
    from app.exchange import ExchangeJob

    monkeypatch.setattr(server, "EXCHANGES", tmp_path / "exchange")
    monkeypatch.setattr(server, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(runner, "RUNS", server.RUNS)
    monkeypatch.setattr(runner, "AGENTS", tmp_path / "agents")
    runner.AGENTS.mkdir()
    module = agent(({"tool": "files.read", "id": 1, "offset": 0, "length": 6}, 1, 8))
    (runner.AGENTS / "read.wat").write_text(module)
    app = server.App(0)
    job = ExchangeJob.create(server.EXCHANGES, server.RUNS)
    job.add_input("in.txt", b"before")
    token = app.exchange_info(job)["preview"]
    (job.root / "inbox" / "in.txt").write_bytes(b"source")
    app.start(dict(contour="сомкнутый", agent="read.wat", words="Прочитай вход",
                   exchange=job.id, preview=token))
    try:
        app.run.join(20)
        report = app.run.progress()
        assert report["complete"] and report["state"] == "готово", report["notes"]
        assert report["result"]["broken"] == []
        assert report["watch"]["changed"] == 1 and report["watch"]["actual"] is True
        assert not job.info()["requests"]
    finally:
        if not app.run.finished.is_set():
            app.run.stop()
            app.run.join(5)


def boundary_session(tmp_path, monkeypatch, *, mode="unchanged", two=False):
    """Два просмотра. Локальный тестовый драйвер исполняет ровно показанный Wasm."""
    from app import runner, server
    from app.exchange import ExchangeJob

    read = {"tool": "files.read", "id": 1, "offset": 0, "length": 6}
    write = {"tool": "files.write", "name": "result.txt", "offset": 0, "data": "aGVsbG8="}
    publish = {"tool": "files.publish", "name": "result.txt"}
    calls = [(read, 1, 8), (write, 1, 8), (publish, 1, 8)]
    if two:
        calls.extend([(dict(write, data="d29ybGQ="), 1, 8), (publish, 1, 8)])
    module = agent(*calls)
    monkeypatch.setattr(server, "EXCHANGES", tmp_path / "exchange")
    monkeypatch.setattr(server, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(runner, "RUNS", server.RUNS)
    monkeypatch.setattr(server, "agent_module", lambda *args, **kwargs: (module, "fixture"))
    monkeypatch.setattr(runner.Run, "start", lambda self: None)
    app = server.App(0)
    job = ExchangeJob.create(server.EXCHANGES, server.RUNS)
    job.add_input("вход.txt", b"source" if mode == "unchanged" else b"former")
    first = app.exchange_info(job)["preview"]
    if mode != "unchanged":
        (job.root / "inbox" / "вход.txt").write_bytes(b"source")
    second = app.exchange_info(job)["preview"]
    key = second if mode == "refreshed" else (None if mode == "off" else first)
    app.start(dict(contour="сомкнутый", words="test", model=runner.INSTALL_CHECK, exchange=job.id, preview=key))
    run = app.run
    assert run.files == {"вход.txt": b"source"}
    job.run.mkdir(parents=True)
    run._owns_dir = True
    result = exercise(job.run / "ispolnitel", run.agent)
    (job.run / runner.CHECKPOINT).write_bytes((job.workdir / "journal5.jsonl").read_bytes())
    monkeypatch.setattr(run, "_run", lambda stack: run._finish(result, {}))
    run.run()
    assert run.result["broken"] == []
    return app, app.exchange_job(job.id)


@pytest.mark.parametrize("mode", ["unchanged", "changed", "refreshed", "off", "failed"])
def test_boundary_same_size_in_and_out(tmp_path, monkeypatch, mode):
    app, job = boundary_session(tmp_path, monkeypatch, mode=mode)
    row = app.run.progress()["watch"]
    if mode == "off":
        assert row is None
    else:
        assert row["changed"] == int(mode in ("changed", "failed"))
        assert row["actual"] and row["verified"]
    if mode == "failed":
        monkeypatch.setattr(job.watch, "release", lambda *args: 1 / 0)
        monkeypatch.setattr(job.watch, "missed_release", lambda *args: 1 / 0)
        monkeypatch.setattr(job.watch, "release_report", lambda *args: 1 / 0)

    def verify(expected):
        item, = app.exchange_info(app.exchange_job(job.id))["requests"]
        if mode in ("off", "failed"):
            assert item["watch"] == {"after": None, "stage": "UNKNOWN"}
        else:
            assert item["watch"] == {"after": "files.read", "stage": expected}
        return item["id"]

    ident = verify("REQUESTED")
    assert not list((job.root / "outbox").iterdir())
    receipt = job.approve(ident)
    verify("APPROVED")
    assert job.download(ident) == ("result.txt", b"hello")
    verify("CHECKED")
    output = job.root / "outbox" / receipt["name"]
    output.write_bytes(b"world")
    with pytest.raises(ValueError, match="файл изменился"):
        job.download(ident)
    verify("CHANGED")
    with pytest.raises(ValueError, match="другой файл"):
        job.approve(ident)
    assert output.read_bytes() == b"world"


def test_boundary_missed_download_never_reuses_previous_result(tmp_path, monkeypatch):
    app, job = boundary_session(tmp_path, monkeypatch, mode="changed", two=True)
    first, other = (item["id"] for item in job.info()["requests"])
    output = job.root / "outbox" / job.approve(first)["name"]
    job.approve(other)
    assert job.download(other) == ("result.txt", b"world")
    summary = app.run.progress()["watch"]

    def check(stage):
        # Сервер создаёт новый объект ExchangeJob для каждого запроса.
        one, two = app.exchange_info(app.exchange_job(job.id))["requests"]
        assert one["published"] and two["published"]
        assert one["watch"] == {"after": "files.read", "stage": stage}
        assert two["watch"] == {"after": "files.read", "stage": "CHECKED"}
        assert app.run.progress()["watch"] == summary

    def missed(*args):
        raise RuntimeError("пропуск наблюдения")

    assert job.download(first) == ("result.txt", b"hello")
    check("CHECKED")
    output.write_bytes(b"world")
    with monkeypatch.context() as outage:
        outage.setattr(job.watch, "release", missed)
        with pytest.raises(ValueError, match="выданный файл изменился"):
            job.download(first)
    check("UNKNOWN")
    with pytest.raises(ValueError, match="выданный файл изменился"):
        job.download(first)
    check("CHANGED")
    output.write_bytes(b"hello")
    with monkeypatch.context() as outage:
        outage.setattr(job.watch, "release", missed)
        assert job.download(first) == ("result.txt", b"hello")
    check("UNKNOWN")
    assert job.download(first) == ("result.txt", b"hello")
    check("CHECKED")


def test_boundary_partial_approval_observation_cannot_be_rebuilt_from_receipt(tmp_path, monkeypatch):
    _, job = boundary_session(tmp_path, monkeypatch)
    ident = job.info()["requests"][0]["id"]
    record = job.watch.release

    def interrupted(*args):
        record(*args)
        raise RuntimeError("прерванная запись")

    with monkeypatch.context() as outage:
        outage.setattr(job.watch, "release", interrupted)
        receipt = job.approve(ident)
    assert job.download(ident) == ("result.txt", b"hello")
    item, = job.info()["requests"]
    assert item["published"] and item["watch"]["stage"] == "UNKNOWN"
    assert job.approve(ident) == receipt
    assert job.download(ident) == ("result.txt", b"hello")
    assert job.info()["requests"][0]["watch"]["stage"] == "CHECKED"


def test_boundary_same_session_two_versions_and_restart(tmp_path, monkeypatch):
    from app import server
    app, job = boundary_session(tmp_path, monkeypatch, two=True)
    first, second = job.info()["requests"]
    assert first["name"] == second["name"] and first["sha256"] != second["sha256"]
    job.approve(second["id"])
    with pytest.raises(OSError):
        job.download(first["id"])
    assert job.download(second["id"]) == ("result.txt", b"world")
    assert [r["watch"]["stage"] for r in job.info()["requests"]] == ["UNKNOWN", "CHECKED"]
    reopened = server.App(0).exchange_job(job.id)
    assert reopened.download(second["id"]) == ("result.txt", b"world")
    assert [r["watch"]["stage"] for r in reopened.info()["requests"]] == ["UNKNOWN", "UNKNOWN"]
    reopened.approve(first["id"])
    assert reopened.download(first["id"]) == ("result.txt", b"hello")
    assert app.exchange_info(job)["requests"][0]["watch"]["stage"] == "UNKNOWN"


def test_boundary_session_approval_cannot_be_reused(tmp_path, monkeypatch):
    from app import runner
    from zipfile import ZipFile

    _, first = boundary_session(tmp_path, monkeypatch)
    _, second = boundary_session(tmp_path, monkeypatch)
    proposal, = first._paid_requests()
    assert proposal == second._paid_requests()[0]
    ident = proposal["seq"]
    approved = first.approve(ident)
    for folder, name in (("outbox", approved["name"]), ("receipts", f"{ident}.json")):
        (second.root / folder / name).write_bytes((first.root / folder / name).read_bytes())
    assert not second.info()["requests"][0]["published"]
    with pytest.raises(OSError):
        second.download(ident)
    record = f"approval-{ident}.json"
    (second.run / record).write_bytes((first.run / record).read_bytes())
    with pytest.raises(ValueError, match="сеансу"):
        second.download(ident)
    assert first.download(ident) == ("result.txt", b"hello")
    for detailed in (False, True):
        with ZipFile(runner.zip_run(first.id, detailed=detailed)) as archive:
            assert not any(name.endswith(record) for name in archive.namelist())


def test_boundary_incomplete_approval_requires_explicit_confirmation(tmp_path, monkeypatch):
    _, job = boundary_session(tmp_path, monkeypatch)
    item, = job.info()["requests"]
    ident = item["id"]
    receipt = job.approve(ident)
    path = job.root / "outbox" / receipt["name"]
    inode = path.stat().st_ino
    (job.run / f"approval-{ident}.json").unlink()
    state, = job.info()["requests"]
    assert not state["published"] and state["watch"]["stage"] == "UNKNOWN"
    with pytest.raises(OSError):
        job.download(ident)
    assert job.approve(ident) == receipt and path.stat().st_ino == inode
    assert job.download(ident) == ("result.txt", b"hello")
    (job.root / "receipts" / f"{ident}.json").write_bytes(pack_json(dict(receipt, bytes=0)))
    with pytest.raises(ValueError, match="квитанция"):
        job.download(ident)
    assert not job.info()["requests"][0]["published"]


def test_boundary_missing_journal_blocks_download(tmp_path, monkeypatch):
    _, job = boundary_session(tmp_path, monkeypatch)
    ident = job.info()["requests"][0]["id"]
    job.approve(ident)
    (job.workdir / "journal5.jsonl").unlink()
    assert "issue" in job.info() and not job.info()["requests"]
    with pytest.raises((OSError, ValueError)):
        job.download(ident)


def test_boundary_observer_preserves_order_and_checks_session_and_version():
    from app.forge_watch import Proposal, Watch
    watch = Watch()
    entries = ((digest(b"in"), digest(b"data")),)
    marker = digest(b"fixture")
    trial = watch.begin("A", watch.preview("A", entries), entries, marker, cloud=False, custom=False)
    first, second = digest(b"first"), digest(b"second")
    events = [("инструмент", "files.publish", Proposal(3, first)),
              ("инструмент", "files.search", 1),
              ("инструмент", "files.publish", Proposal(5, second)),
              ("инструмент", "files.read", 1)]
    trial.observe((marker,), events)
    assert trial.release_report("A", 3, first, False)["stage"] == "UNKNOWN"
    trial.commit()
    assert trial.release_report("A", 3, first, False)["after"] is None
    trial.release("B", 5, second, "APPROVED")
    trial.release("A", 3, second, "APPROVED")
    trial.release("A", 5, first, "APPROVED")
    assert trial.release_report("A", 5, second, False) == {"stage": "REQUESTED", "after": "files.search"}
    trial.release("A", 5, second, "CHECKED")
    assert trial.release_report("A", 5, second, True)["stage"] == "UNKNOWN"


@pytest.mark.parametrize("condition", ["ok", "before", "after", "neighbor", "budget", "no_main"])
def test_shadow_learns_only_from_completed_file_contour(tmp_path, monkeypatch, condition):
    from app import forge_watch as fw, runner
    from app.exchange import ExchangeJob
    from env.exchange import input_manifest

    read = {"tool": "files.read", "id": 1, "offset": 0, "length": 6}
    write = {"tool": "files.write", "name": "result.txt", "offset": 0, "data": "aGVsbG8="}
    publish = {"tool": "files.publish", "name": "result.txt"}
    source = agent((read, 1, 8), (write, 1, 8), (publish, 1, 8),
                   after_calls="unreachable" if condition == "after" else "")
    if condition == "before":
        source = agent(after_calls="unreachable")
    if condition == "budget":
        source = agent(*[(read, -3, 8)] * 4)
    if condition == "no_main":
        source = "(module)"
    second = source if condition == "neighbor" else IDLE

    def session(enabled):
        job = ExchangeJob.create(tmp_path / "jobs", tmp_path / "runs")
        job.run.mkdir(parents=True)
        files = {"вход.txt": b"source"}
        settings = runner.Settings("сомкнутый", agent="test.wat", exchange=job.id,
                                   second="такой же" if condition == "neighbor" else "молчит",
                                   budget=1 if condition == "budget" else 40)
        run = runner.Run(settings, source, job.run.parent, files=files)
        run._owns_dir = True
        watch = fw.Watch()
        entries = fw.versions(input_manifest(files))

        def begin():
            return watch.begin(job.id, watch.preview(job.id, entries), entries,
                               digest(pack_json(input_manifest(files))), cloud=False, custom=True)

        if enabled:
            run.watch = begin()
        result = exercise(job.run / "ispolnitel", source, second=second, budget=settings.budget)
        (job.run / runner.CHECKPOINT).write_bytes((job.workdir / "journal5.jsonl").read_bytes())
        monkeypatch.setattr(run, "_run", lambda stack: run._finish(result, {}))
        run.run()
        assert run.state == "готово" and not run.result["broken"]
        completed = condition in ("ok", "neighbor")
        outcome = "завершён" if completed else "ловушка"
        assert result["runs"][0][1][0] == ("нет main" if condition == "no_main" else outcome)
        if condition == "budget":
            assert result["runs"][0][1][1] == "бюджет исчерпан"
        assert result["runs"][1][1][0] == ("ловушка" if condition == "neighbor" else "завершён")
        job.watch = run.watch
        accessed = condition in ("ok", "neighbor", "after")
        if enabled:
            report = run.progress()["watch"]
            assert report["verified"] and report["actual"] is accessed
        answer = None
        if not accessed:
            assert not job.info()["requests"]
        else:
            request, = job.info()["requests"]
            assert not request["published"]
            number = request["id"]
            answer = job.approve(number), job.download(number)
            assert answer[1] == ("result.txt", b"hello")
            if enabled:
                assert job.info()["requests"][0]["watch"] == {"after": "files.read", "stage": "CHECKED"}
        if enabled:
            assert begin().forecast.samples == int(completed)
        return run.result["contours"], answer

    assert session(False) == session(True)

"""Проверка окна с искусственным прогоном Wasm дополнена пропуском наблюдения."""
import http.server
import os
import threading
from unittest.mock import patch

import pytest

from app import server
from test_exchange import boundary_session


@pytest.fixture(scope="module")
def browser():
    executable = os.environ.get("WATCH_CHROMIUM")
    if not executable:
        pytest.skip("укажите путь к Chromium в WATCH_CHROMIUM для проверки окна")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        with pw.chromium.launch(executable_path=executable, headless=True) as instance:
            yield instance


@pytest.mark.parametrize("mode", ["changed", "off"])
def test_watch_display(browser, tmp_path, monkeypatch, mode):
    from playwright.sync_api import expect

    monkeypatch.setattr(server, "MODELS", tmp_path / "models")
    monkeypatch.setattr(server, "AGENTS", tmp_path / "agents")
    app, job = boundary_session(tmp_path, monkeypatch, mode=mode, two=True)
    first, second = job.info()["requests"]
    enabled = mode == "changed"
    unknown = "нет данных о проверке версии"
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *_: None) as httpd:
        app.port = httpd.server_port
        httpd.RequestHandlerClass = server.make_handler(app)
        origin = f"http://127.0.0.1:{app.port}/"
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        page = browser.new_page(locale="ru-RU", accept_downloads=True)
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin) else route.abort())
        messages, downloads, errors = [], [], []

        def respond(dialog):
            messages.append(dialog.message)
            if dialog.type == "confirm" and len(messages) == 1:
                dialog.dismiss()
            else:
                dialog.accept()

        page.on("dialog", respond)
        page.on("download", lambda item: downloads.append(item))
        page.on("pageerror", lambda error: errors.append(error))
        thread.start()
        try:
            page.goto(origin + "#t=" + app.token)
            panel = page.locator("#forgeWatch")
            expect(panel).to_be_visible()
            expect(panel).to_contain_text("проверь состав" if enabled else "Нет данных для сравнения")
            rows = page.locator("#exchangeResults > div")
            expect(rows).to_have_count(2)
            requested = "поступила заявка" if enabled else unknown
            for row, item in [(rows.first, first), (rows.last, second)]:
                expect(row).to_contain_text(f"№{item['id']} · result.txt")
                expect(row).to_contain_text(requested)
            # Первое подтверждение отменяем, второе даём на ту же заявку.
            rows.first.locator("button").click()
            assert not list((job.root / "outbox").iterdir())
            expect(rows.first).to_contain_text(requested)
            rows.first.locator("button").click()
            expect(rows.first.locator("a")).to_be_visible()
            prompt = messages.pop()
            assert messages.pop() == prompt
            assert f"№{first['id']}" in prompt
            assert ("проверь состав" in prompt) == enabled
            expect(rows.first).to_contain_text("выдача одобрена" if enabled else unknown)
            with page.expect_response("**/api/exchange?*"), page.expect_download() as downloaded:
                rows.first.locator("a").click()
            assert downloaded.value.path().read_bytes() == b"hello"
            expect(rows.first).to_contain_text("файл совпал" if enabled else unknown)

            # Длина прежняя. Подмена второй версией видна только при сверке байтов.
            output = job.root / "outbox" / f"{first['id']}-result.txt"
            output.write_bytes(b"world")
            if enabled:
                # Пропущен только результат Часового. Получатель по-прежнему сообщает отказ.
                with patch.object(job.watch, "release", side_effect=RuntimeError("пропуск наблюдения")):
                    with page.expect_response("**/api/exchange?*"):
                        rows.first.locator("a").click()
                assert messages.pop() == "выданный файл изменился"
                expect(rows.first).to_contain_text(unknown)
                expect(rows.first).not_to_contain_text("файл совпал")
                expect(rows.last).to_contain_text(requested)
            with page.expect_response("**/api/exchange?*"):
                rows.first.locator("a").click()
            assert messages == ["выданный файл изменился"]
            expect(rows.first).to_contain_text("Сервер отказал" if enabled else unknown)
            expect(rows.last).to_contain_text(requested)
            assert len(downloads) == 1
            assert output.read_bytes() == b"world"
            page.locator('[data-lang="en"]').click()
            expect(rows.first).to_contain_text("server refused" if enabled else "no data")
            expect(panel).to_contain_text("Review the input" if enabled else "No comparison")
            page.locator("#btnExchangeDetach").click()
            expect(panel).to_be_hidden()
            expect(rows).to_have_count(0)
            assert not errors
        finally:
            page.close()
            httpd.shutdown()
            thread.join(5)

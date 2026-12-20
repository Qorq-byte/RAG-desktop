"""Native controls, real SQLite/FTS and Chroma, offline embeddings, local HTTP chat double."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog

from ragdb.application.evaluation import OfflineEmbedding
from ragdb.auth import account_settings
from ragdb.config import load_settings
from ragdb.desktop.theme import ThemeManager
from ragdb.desktop.window import MainWindow
from ragdb.runtime import ApplicationRuntime


APP = QApplication.instance() or QApplication([])


def wait_until(predicate):
    deadline = monotonic() + 25
    while not predicate() and monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


def click(button):
    assert button.isVisible() and button.isEnabled(), button.text()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    APP.processEvents()


@pytest.fixture
def local_chat():
    """Record actual request envelopes. Return fixed replies, never call a hosted model."""
    requests = []
    available, block, entered, release = Event(), Event(), Event(), Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, data))
            if not available.is_set():
                self.send_error(503, "synthetic-unavailable")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            if block.is_set():
                entered.set()
                release.wait(15)
            text = data["messages"][-1]["content"]
            answer = "西门领取" if "西门" in text else "南门领取" if "南门" in text else "东门领取"
            for part, done in ((answer, False), (" [1]", True)):
                record = {"message": {"content": part}, "done": done}
                self.wfile.write((json.dumps(record, ensure_ascii=False) + "\n").encode())
                self.wfile.flush()

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests, available, block, entered, release
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_native_first_use_retry_cancellation_version_scope_and_restart(tmp_path, monkeypatch, local_chat):
    url, requests, available, block, entered, release = local_chat
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("ragdb.runtime.create_embedding_provider", lambda _: OfflineEmbedding())
    config = tmp_path / "user.toml"
    config.write_text("[storage]\ndata_dir = 'data'\n", encoding="utf8")
    user_id = uuid4()
    theme = ThemeManager(QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat))
    theme.set_reduce_motion(True)
    theme.set_mode("light")
    files = [tmp_path / "资料%20A.txt", tmp_path / "资料B.txt"]
    files[0].write_text("春季培训凭证在东门领取。", encoding="utf8")
    files[1].write_text("春季培训凭证在西门领取。", encoding="utf8")
    names = iter(("甲班", "乙班"))
    paths = iter(files)
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: (next(names), True))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(next(paths)), ""))

    def open_window():
        runtime = ApplicationRuntime.from_config(config, settings=account_settings(load_settings(config), user_id))
        win = MainWindow(runtime, theme)
        win.resize(800, 600)
        win.show()
        APP.processEvents()
        return win

    def close_window(win):
        release.set()
        win.cancel_pending_work()
        wait_until(lambda: not win.has_pending_work())
        assert win.close()
        win.deleteLater()
        APP.processEvents()

    def ingest_from_home(win):
        win.navigation.select_page(0)
        assert win.overview_page.primary_button.property("action") == "import"
        click(win.overview_page.primary_button)
        wait_until(lambda: not win.collections_page._import_in_flight)
        assert win.collections_page.sources.rowCount() == 1
        assert "已索引" in win.collections_page.sources.item(0, 2).text()

    def search_from_home(win, expected, excluded):
        win.navigation.select_page(0)
        click(win.overview_page.secondary_button)
        search = win.pages.currentWidget()
        search.query.setText("春季培训凭证")
        click(search.search_button)
        wait_until(lambda: not search._active_task)
        assert search.results.count() == 1, search.feedback.text()
        search.results.setCurrentRow(0)
        hit = search.results.currentItem().data(Qt.ItemDataRole.UserRole)
        assert expected in hit.text and excluded not in hit.text
        assert hit.scores.keyword is not None and hit.scores.semantic is not None
        click(win.top_bar.detail_button)
        assert expected in win._dialog_panel.content.toPlainText()
        win._detail_dialog.reject()
        return hit

    window = open_window()
    try:
        home, library, chat = window.overview_page, window.collections_page, window.chat_page
        click(home.settings_button)
        settings = window.model_settings_page
        settings.chat.fields["local_base_url"].setText(url)
        settings.chat.local_model.setCurrentText("synthetic-chat")
        click(settings.chat.apply)
        wait_until(lambda: not settings.busy)
        assert load_settings(config).chat.local_base_url == url

        window.navigation.select_page(0)
        click(home.primary_button)
        first = window.collection_context.collection_id
        assert first and library.compact_collections.currentText() == "甲班"
        ingest_from_home(window)
        old = search_from_home(window, "东门", "西门")
        window.navigation.select_page(0)
        click(home.primary_button)
        chat.question.setPlainText("春季培训凭证在哪领取？")
        click(chat.ask_button)
        wait_until(lambda: not chat.busy)
        bubble = chat.transcript.messages[-1]
        assert "503" in bubble.state.text() and "未保存" in bubble.state.text()
        assert not window.runtime.conversations.list_for_collection(first)
        available.set()
        click(bubble.retry)
        wait_until(lambda: not chat.busy)
        assert "东门领取" in bubble.content
        session = chat.session_id
        assert len(window.runtime.conversations.list_messages(session)) == 2
        assert requests[-1][0] == "/api/chat" and requests[-1][1]["model"] == "synthetic-chat"
        assert requests[-1][1]["stream"] is True
        assert "资料%2520" not in requests[-1][1]["messages"][-1]["content"]
        click(bubble.references)
        assert "东门领取" in window._dialog_panel.content.toPlainText()
        window._detail_dialog.reject()

        block.set()
        chat.question.setPlainText("再说一次领取地点。")
        click(chat.ask_button)
        wait_until(entered.is_set)
        click(chat.ask_button)
        release.set()
        block.clear()
        wait_until(lambda: not chat.busy)
        assert "未保存" in chat.transcript.messages[-1].state.text()
        assert len(window.runtime.conversations.list_messages(session)) == 2
        click(chat.transcript.messages[-1].retry)
        wait_until(lambda: not chat.busy)
        assert len(window.runtime.conversations.list_messages(session)) == 4
        assert "东门" in requests[-1][1]["messages"][-2]["content"]

        window.navigation.select_page(1)
        files[0].write_text("春季培训凭证改在南门领取。", encoding="utf8")
        library.sources.selectRow(0)
        click(library.reindex_button)
        wait_until(lambda: not library._import_in_flight)
        assert not window.pages.widget(2).results.count()
        fresh = search_from_home(window, "南门", "东门")
        assert fresh.source_id == old.source_id and fresh.source_generation == old.source_generation + 1
        assert fresh.chunk_id != old.chunk_id
        window.navigation.select_page(1)
        library.sources.selectRow(0)
        click(library.preview_button)
        assert "南门领取" in library.preview_dialog.content.toPlainText()
        library.preview_dialog.reject()

        window.navigation.select_page(3)
        click(chat.new)
        window.navigation.select_page(1)
        click(library.create_button)
        second = window.collection_context.collection_id
        assert second != first
        ingest_from_home(window)
        search_from_home(window, "西门", "南门")
        window.navigation.select_page(3)
        assert chat.sessions.count() == 1
        chat.question.setPlainText("春季培训凭证在哪里领取？")
        click(chat.ask_button)
        wait_until(lambda: not chat.busy)
        assert chat.session_id and chat.session_id != session
        prompt = requests[-1][1]["messages"]
        assert len(prompt) == 2 and "西门" in prompt[-1]["content"]
        assert "东门" not in str(prompt) and "南门" not in str(prompt)
        assert "西门" in chat.transcript.messages[-1]._citations
        assert window.top_bar.task_status.text() == "后台空闲"
    finally:
        close_window(window)

    reopened = open_window()
    try:
        assert reopened.runtime.settings.chat.local_model == "synthetic-chat"
        assert reopened.runtime.collections.count() == 2
        reopened.navigation.select_page(1)
        choice = reopened.collections_page.compact_collections
        choice.setCurrentIndex(choice.findText("甲班"))
        assert reopened.collection_context.collection_id == first
        assert search_from_home(reopened, "南门", "东门").chunk_id == fresh.chunk_id
        reopened.navigation.select_page(3)
        chat = reopened.chat_page
        assert chat.sessions.count() == 2
        chat.sessions.setCurrentIndex(1)
        assert chat.session_id == session
        wait_until(lambda: chat.transcript.messages[-1].references.isVisible())
        click(chat.transcript.messages[-1].references)
        restored = reopened._dialog_panel.content.toPlainText()
        assert "东门领取" in restored and "南门" not in restored and "西门" not in restored
        reopened._detail_dialog.reject()
    finally:
        close_window(reopened)

"""Native Qt controls with a temporary SQLite library and deterministic model responses."""

import gc
import os
from threading import Event
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4
import weakref

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSettings, QThread, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QTextBrowser

from ragdb.application.generation import GenerationService
from ragdb.config import AppSettings
from ragdb.desktop.theme import ThemeManager
from ragdb.desktop.workers import BackgroundTask
from ragdb.desktop.window import MainWindow
from ragdb.diagnostics import DiagnosticResult, DiagnosticStatus
from ragdb.domain.enums import ArtifactType
from ragdb.domain.models import ChatCompletion, Conversation, SearchHit, SourcePosition
from ragdb.runtime import ApplicationRuntime


APP = QApplication.instance() or QApplication([])


def wait_until(predicate):
    deadline = monotonic() + 6
    while not predicate() and monotonic() < deadline:
        QTest.qWait(5)
    APP.processEvents()
    assert predicate()


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    theme = ThemeManager(QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat))
    theme.set_reduce_motion(True)
    runtime = ApplicationRuntime.from_config(
        tmp_path / "config.toml", settings=AppSettings(storage={"data_dir": tmp_path / "data"})
    )
    first = runtime.collection_service().create("A")
    runtime.collection_service().create("B")
    widget = MainWindow(runtime, theme)
    widget.resize(1280, 720)
    widget.show()
    widget.collections_page.refresh(selected_id=first.id)
    APP.processEvents()
    yield widget
    widget.close()
    APP.processEvents()


def hit(text="可核查的原文"):
    return SearchHit(
        rank=1, chunk_id="test", source_id=uuid4(), source_uri="manual://test",
        source_title="讲义", text=text, routes=("keyword",), scores={"keyword": 0.5},
        position=SourcePosition(page=8, line_start=2, line_end=4),
    )


@pytest.mark.parametrize(("kind", "payload"), [
    (ArtifactType.SUMMARY, "摘要 [1]"),
    (ArtifactType.OUTLINE, "提纲 [1]"),
    (ArtifactType.NOTES, "笔记 [1]"),
    (ArtifactType.QUIZ, '{"questions":[{"question":"什么是证据？","answer":"可核查的原文 [1]"}]}'),
    (ArtifactType.CARDS, '{"cards":[{"front":"证据","back":"可核查的原文 [1]"}]}'),
])
def test_generate_preview_and_clear_citations_on_scope_change(window, monkeypatch, kind, payload):
    model = SimpleNamespace(
        model_name="fixture", provider_name="fixture",
        complete=lambda *_: ChatCompletion(content=payload),
    )
    search = SimpleNamespace(search=lambda *args, **kwargs: [hit()])
    runtime = window.runtime
    service = GenerationService(search, model, runtime.artifacts)
    closed = Event()
    monkeypatch.setattr(service, "close", closed.set, raising=False)
    monkeypatch.setattr(runtime, "generation_service", lambda: service)
    window.select_page(4)
    page = window.artifacts_page
    page.topic.setText("讲义中的证据")
    page.kind.setCurrentIndex(page.kind.findData(kind.value))
    page.generate_button.click()
    wait_until(lambda: not page._tasks)

    saved = runtime.artifacts.list_for_collection(page.collection_id)
    assert len(saved) == 1 and saved[0].artifact_type is kind
    assert closed.is_set()
    assert page.items.currentItem().data(Qt.ItemDataRole.UserRole).id == saved[0].id
    assert page.content.toPlainText()
    assert not page.content.openLinks()
    assert "第 8 页" in window.details.toPlainText()
    window.collections_page.collections.setCurrentRow(1)
    assert page.items.count() == 0 and not page.content.toPlainText()
    assert not window.details.toPlainText()


@pytest.mark.parametrize("outcome", ["empty", "failure", "switched"])
def test_generation_outcome_does_not_masquerade_as_success(window, monkeypatch, outcome):
    started, release, closed = Event(), Event(), Event()

    def generate(*_):
        started.set()
        assert release.wait(4)
        if outcome == "failure":
            raise RuntimeError("无法生成")
        return None

    monkeypatch.setattr(
        window.runtime, "generation_service", lambda: SimpleNamespace(generate=generate, close=closed.set)
    )
    window.select_page(4)
    page = window.artifacts_page
    page.topic.setText("无此主题")
    page.generate_button.click()
    try:
        assert started.wait(2)
        if outcome == "switched":
            window.collections_page.collections.setCurrentRow(1)
    finally:
        release.set()
        wait_until(lambda: not page._tasks)
    assert page.generate_button.isEnabled() and page.items.count() == 0
    if outcome == "empty":
        assert "证据不足" in page.feedback.text() and page.feedback.property("status") == "warning"
    elif outcome == "failure":
        assert "失败" in page.feedback.text() and page.feedback.property("status") == "failure"
    else:
        assert "处理中" not in page.feedback.text() and "已生成" not in page.feedback.text()
    assert closed.is_set()


def test_edited_query_supersedes_inflight_result_and_highlights_literal_text(window, monkeypatch):
    started, release = Event(), Event()

    def search(_collection, query, **kwargs):
        if query == "过期":
            started.set()
            assert release.wait(5)
        return [hit("前文" * 150 + f"<b>{query}</b>")]

    monkeypatch.setattr(window.runtime, "search_service", lambda: SimpleNamespace(search=search))
    window.select_page(2)
    page = window.pages.widget(2)
    page.query.setText("过期")
    page.search_button.click()
    try:
        assert started.wait(2)
        page.query.setText("当前")
        QTest.keyClick(page.query, Qt.Key.Key_Return)
    finally:
        release.set()
        wait_until(lambda: not page._tasks)
    assert page.results.count() == 1
    row = page.results.item(0)
    card = page.results.itemWidget(row)
    preview = " ".join(label.text() for label in card.findChildren(QLabel))
    assert "当前" in preview and "过期" not in preview
    page.results.setCurrentRow(0)
    assert card.property("activeResult") is True
    page.results.setCurrentRow(-1)
    assert card.property("activeResult") is False
    page.results.setCurrentRow(0)
    text = window.details.toPlainText()
    assert "<b>当前</b>" in text and "第 8 页" in text
    assert "第 2–4 行" in text and "{'" not in text
    assert any(mark.cursor.selectedText() == "当前" for mark in window.details.extraSelections())
    page.query.clear()
    assert page.results.count() == 0 and not window.details.toPlainText()


def test_wide_details_belong_to_each_page(window):
    window.select_page(2)
    search = window.pages.widget(2)
    search.show_results([hit()])
    search.results.setCurrentRow(0)
    APP.processEvents()
    assert window.detail_panel.width() >= 280
    window.select_page(3)
    assert not window.details.toPlainText()
    window.chat_page.details_requested.emit("本轮引用")
    window.select_page(4)
    assert not window.details.toPlainText()
    window.select_page(2)
    assert "可核查的原文" in window.details.toPlainText()
    window.select_page(3)
    assert window.details.toPlainText() == "本轮引用"
    window.chat_page.new_session()
    assert not window.details.toPlainText()


@pytest.mark.parametrize(("uri", "expected"), [
    ("manual://" + "cdef1234" * 8, "手动文本 · cdef1234"),
    ("file:///D:/synthetic/%E8%AE%B2%E4%B9%89%20A%2520B.txt", "讲义 A%20B.txt"),
])
def test_search_card_shows_readable_source_and_details_retain_original_uri(window, uri, expected):
    window.select_page(2)
    search = window.pages.widget(2)
    search.show_results([hit().model_copy(update={"source_uri": uri})])
    search.results.setCurrentRow(0)
    APP.processEvents()
    card = search.results.itemWidget(search.results.currentItem())
    labels = " ".join(label.text() for label in card.findChildren(QLabel))
    assert expected in labels and uri not in labels
    assert uri in window.details.toPlainText()


def test_artifact_details_use_only_snapshotted_excerpts_and_guard_deletion(window, monkeypatch):
    window.select_page(4)
    page = window.artifacts_page
    assert not page.delete_button.isEnabled()
    artifact = SimpleNamespace(
        id=uuid4(), title="学习记录", artifact_type=ArtifactType.NOTES,
        content="原文引用 [1] [2]",
    )
    citations = [
        SimpleNamespace(display_index=1, source_title="第一章", source_uri="manual://one",
                        position=SourcePosition(page=2), excerpt="该版本的原文"),
        SimpleNamespace(display_index=2, source_title="历史记录", source_uri="manual://two",
                        position=SourcePosition()),
    ]
    repo = type(window.runtime.artifacts)
    monkeypatch.setattr(repo, "list_for_collection", lambda *_: [artifact])
    monkeypatch.setattr(repo, "list_citations", lambda *_: citations)
    page.refresh(artifact.id)
    assert page.delete_button.isEnabled()
    assert "该版本的原文" in window.details.toPlainText()
    assert "原文片段不可用" in window.details.toPlainText()
    page.refresh()
    assert not page.delete_button.isEnabled()
    assert not window.details.toPlainText()


def test_narrow_detail_can_be_reopened_without_changing_wide_preference(window):
    window.resize(800, 600)
    window.select_page(2)
    search = window.pages.widget(2)
    search.show_results([hit()])
    search.results.setCurrentRow(0)
    APP.processEvents()
    assert not window.detail_panel.isVisible()
    for _ in range(2):
        window.top_bar.detail_button.click()
        APP.processEvents()
        dialog = next(dialog for dialog in window.findChildren(QDialog) if dialog.isVisible())
        assert "可核查的原文" in dialog.findChild(QTextBrowser).toPlainText()
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        assert not dialog.isVisible()
    window.select_page(3)
    window.chat_page.details_requested.emit("查看引用内容")
    APP.processEvents()
    dialog = next(dialog for dialog in window.findChildren(QDialog) if dialog.isVisible())
    assert "查看引用内容" in dialog.findChild(QTextBrowser).toPlainText()
    window.resize(1280, 720)
    APP.processEvents()
    assert not dialog.isVisible()
    assert window.theme_manager.detail_panel_visible() and window.detail_panel.isVisible()


def test_deleted_archive_releases_active_session_without_losing_unsent_draft(window):
    window.select_page(3)
    chat = window.chat_page
    original = chat.collection_id
    window.runtime.conversations.create(Conversation(
        collection_id=original, provider="test", model="test", title="归档",
    ))
    chat.refresh_sessions()
    chat.sessions.setCurrentIndex(1)
    assert chat.session_id is not None
    chat._add_bubble("assistant", "将被级联删除的历史")
    chat.question.setPlainText("草稿")
    window.runtime.collections.delete(original)
    other = window.runtime.collections.list_all()[0]
    window.collections_page.refresh(selected_id=other.id)
    assert chat.session_id is None and not chat.transcript.messages
    assert chat.question.toPlainText() == "草稿"
    assert chat.sessions.currentIndex() == 0


def test_transient_history_read_failure_does_not_break_selection(window, monkeypatch):
    window.select_page(3)
    chat = window.chat_page
    repo = window.runtime.conversations
    conversation = repo.create(Conversation(collection_id=chat.collection_id, provider="test", model="test"))

    def fail(*_):
        raise OSError("private-marker")

    with monkeypatch.context() as patch:
        patch.setattr(type(repo), "list_for_collection", fail)
        chat.refresh_sessions()
        assert not chat.sessions.signalsBlocked()
        assert "失败" in chat.feedback.text() and "private-marker" not in chat.feedback.text()
    chat.refresh_sessions()
    with monkeypatch.context() as patch:
        patch.setattr(type(repo), "list_messages", fail)
        chat.sessions.setCurrentIndex(1)
        assert chat.session_id is None and chat.sessions.currentIndex() == 0
    chat.sessions.setCurrentIndex(1)
    assert chat.session_id == conversation.id


def test_diagnostics_stay_global_and_show_remedy_when_collection_changes(window, monkeypatch):
    started, release = Event(), Event()
    effective = []

    def diagnose(_path, *, settings=None):
        effective.append(settings)
        started.set()
        assert release.wait(4)
        return [DiagnosticResult("OCR", DiagnosticStatus.FAILURE, "缺少语言包", "安装中文语言包")]

    monkeypatch.setattr("ragdb.desktop.operations_page.run_diagnostics", diagnose)
    window.select_page(5)
    page = window.operations_page
    page.diagnose()
    try:
        assert started.wait(2)
        window.collections_page.collections.setCurrentRow(1)
    finally:
        release.set()
        wait_until(lambda: not page._tasks)
    assert page._tabs.currentWidget() is page.diagnostics_view
    assert "安装中文语言包" in page.diagnostics_view.toPlainText()
    assert "失败" in page.feedback.text()
    assert effective == [window.runtime.settings]


def test_diagnostics_can_recover_from_worker_failure_without_echoing_private_data(window, monkeypatch):
    calls = []

    def diagnose(_path, *, settings, quick=False):
        calls.append((settings, quick))
        if len(calls) == 1:
            raise OSError("private-marker")
        return [DiagnosticResult("账号配置", DiagnosticStatus.WARNING, "未配置", "补充服务配置")]

    monkeypatch.setattr("ragdb.desktop.operations_page.run_diagnostics", diagnose)
    window.select_page(5)
    page = window.operations_page
    page.diagnose()
    wait_until(lambda: not page._tasks)
    assert "失败" in page.diagnostics_view.toPlainText()
    assert "private-marker" not in page.diagnostics_view.toPlainText() + page.feedback.text()
    page.quick_button.click()
    wait_until(lambda: not page._tasks)
    assert calls == [(window.runtime.settings, False), (window.runtime.settings, True)]
    assert "补充服务配置" in page.diagnostics_view.toPlainText()
    assert page.feedback.property("status") == "warning"
    assert page.quick_button.isEnabled() and page.diagnose_button.isEnabled()


@pytest.mark.parametrize("size", [(720, 520), (800, 600)])
def test_compact_task_tabs_keep_horizontal_text_and_all_five_targets(window, size):
    window.resize(*size)
    window.select_page(5)
    APP.processEvents()
    tabs = window.operations_page._tabs
    bar = tabs.tabBar()
    assert tabs.count() == 5
    for index in range(tabs.count()):
        rect = bar.tabRect(index)
        assert rect.width() > bar.fontMetrics().horizontalAdvance(tabs.tabText(index))
        assert bar.rect().contains(rect)
        QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=rect.center())
        assert tabs.currentIndex() == index


@pytest.mark.parametrize("size", [(720, 520), (800, 600), (1120, 540)])
def test_short_chat_keeps_send_controls_and_answer_visible(window, size):
    window.resize(*size)
    window.select_page(3)
    chat = window.chat_page
    chat._add_bubble("assistant", "请核对回答与引用原文。" * 36)
    chat.latest.show()
    APP.processEvents()
    assert window.size().toTuple() == size
    assert chat.transcript.viewport().height() >= 120
    assert chat.question.height() >= chat.question.fontMetrics().height() * 2
    for button in (chat.ask_button, chat.switch_collection):
        assert button.height() >= button.sizeHint().height()
        assert not button.geometry().intersects(chat.question.geometry())
        assert button.visibleRegion().boundingRect().size() == button.size()


def test_finished_async_tasks_release_workers_and_keep_ui_callbacks_on_gui_thread(window, monkeypatch):
    workers = []
    callback_threads = []

    class TrackedTask(BackgroundTask):
        def __init__(self, token, operation):
            super().__init__(token, operation)
            workers.append(weakref.ref(self))

    monkeypatch.setattr("ragdb.desktop.study_pages.BackgroundTask", TrackedTask)
    page = window.pages.widget(2)
    for _ in range(4):
        assert page.run_task(lambda: "result", lambda _: callback_threads.append(QThread.currentThread()))
        wait_until(lambda: not page._tasks)
    assert callback_threads == [APP.thread()] * 4
    gc.collect()
    assert len(workers) == 4 and all(ref() is None for ref in workers)

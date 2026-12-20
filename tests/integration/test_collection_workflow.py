"""Workbench actions use the real ingestion service, SQLite and queued Qt signals."""

import os
from threading import Event
from time import monotonic

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox
import pytest

from ragdb.config import AppSettings
from ragdb.desktop.theme import ThemeManager
from ragdb.desktop.window import MainWindow
from ragdb.domain.enums import TaskStatus
from ragdb.runtime import ApplicationRuntime


APP = QApplication.instance() or QApplication([])


def wait_for(predicate):
    deadline = monotonic() + 8
    while not predicate() and monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = AppSettings(storage={"data_dir": tmp_path / "app"})
    runtime = ApplicationRuntime.from_config(tmp_path / "config.toml", settings=settings)
    monkeypatch.setattr(runtime, "_embedding_context", lambda: (runtime.settings.embedding, None, None))
    monkeypatch.setattr("ragdb.runtime.create_embedding_provider", lambda _: None)
    theme = ThemeManager(QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat))
    theme.set_reduce_motion(True)
    window = MainWindow(runtime, theme)
    window.resize(800, 600)
    window.show()
    APP.processEvents()
    yield window, window.collections_page, runtime
    window.cancel_pending_work()
    wait_for(lambda: not window.has_pending_work())
    window.close()
    window.deleteLater()


def test_new_collection_is_selected_then_preview_and_reindex_use_active_text(workbench, tmp_path, monkeypatch):
    window, page, runtime = workbench
    monkeypatch.setattr(QInputDialog, "getText", lambda *args: ("中文资料", True))
    window.navigation.select_page(1)
    page.create_collection()
    collection = runtime.collections.get_by_name("中文资料")
    assert window.collection_context.collection_id == collection.id
    assert page.compact_collections.currentText() == "中文资料"
    path = tmp_path / "资料%20A.txt"
    path.write_text("第一版可检索正文", encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    page.import_file()
    wait_for(lambda: not page._import_in_flight)
    assert page.sources.rowCount() == 1
    assert "已索引" in page.sources.item(0, 2).text()
    assert "文本" in page.sources.item(0, 1).text()
    page.sources.selectRow(0)
    page.preview_button.click()
    assert page.preview_dialog.isVisible()
    assert "第一版可检索正文" in page.preview_dialog.content.toPlainText()
    page.preview_dialog.close()
    path.write_text("第二版可检索正文", encoding="utf-8")
    page.reindex_button.click()
    wait_for(lambda: not page._import_in_flight)
    source, = runtime.source_service().list_for_collection(collection)
    assert source.current_generation == 2
    page.sources.selectRow(0)
    page.preview_button.click()
    assert "第二版可检索正文" in page.preview_dialog.content.toPlainText()
    assert "第一版" not in page.preview_dialog.content.toPlainText()
    page.preview_dialog.close()


def test_busy_import_has_current_file_cancel_and_recovery(workbench, tmp_path, monkeypatch):
    window, page, runtime = workbench
    collection = runtime.collection_service().create("取消后重试")
    page.refresh(selected_id=collection.id)
    window.navigation.select_page(1)
    paths = [tmp_path / "first.txt", tmp_path / "second.txt"]
    for path in paths:
        path.write_text(path.stem, encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_: ([str(p) for p in paths], ""))
    service = runtime.ingestion_service()
    monkeypatch.setattr(runtime, "ingestion_service", lambda: service)
    entered, release = Event(), Event()
    get_parser = service.parser_registry.get_parser

    def slow(source):
        if source.title == "second":
            entered.set()
            assert release.wait(8)
        return get_parser(source)

    monkeypatch.setattr(service.parser_registry, "get_parser", slow)
    busy = []
    page.busy_changed.connect(busy.append)
    try:
        page.import_files()
        wait_for(lambda: entered.is_set() and "second.txt" in page.progress_label.text())
        assert not page.delete_collection_button.isEnabled()
        assert not page.import_button.isEnabled()
        assert page.progress_bar.value() == 1 and page.progress_bar.maximum() == 2
        assert "新增 1" in page.feedback.text()
        assert page.cancel_button.isVisible()
        page.cancel_button.click()
        assert not page.cancel_button.isEnabled()
    finally:
        release.set()
    wait_for(lambda: not page._import_in_flight)
    assert "取消" in page.feedback.text()
    assert busy == [True, False]
    task, = runtime.tasks.list_for_collection(collection.id)
    assert task.status == TaskStatus.CANCELLED and task.succeeded == 1 and not task.failed
    assert page.sources.rowCount() == 1 and page.import_button.isEnabled()
    page.import_files()
    wait_for(lambda: not page._import_in_flight)
    assert page.sources.rowCount() == 2
    assert "新增 1" in page.feedback.text() and "跳过 1" in page.feedback.text()
    assert window.top_bar.task_status.text() == "后台空闲"


def test_partial_failure_keeps_collectable_reasons_isolated_by_collection(workbench, tmp_path, monkeypatch):
    window, page, runtime = workbench
    first = runtime.collection_service().create("部分失败")
    other = runtime.collection_service().create("其他集合")
    page.refresh(selected_id=first.id)
    window.navigation.select_page(1)
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "good.txt").write_text("正常资料", encoding="utf-8")
    (folder / "broken.pdf").write_bytes(b"not a PDF")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(folder))
    page.import_directory()
    wait_for(lambda: not page._import_in_flight)
    assert "部分导入失败" in page.feedback.text()
    assert page.error_button.isVisible()
    assert "broken.pdf" in page.error_button.toolTip()
    assert "可检索 1" in page.source_summary.text()
    assert "异常 1" in page.source_summary.text()
    page.refresh(selected_id=other.id)
    assert not page.error_button.isVisible()
    assert not page.error_button.toolTip()
    assert "失败" not in page.feedback.text()


def test_partial_delete_refreshes_the_authoritative_catalog(workbench, monkeypatch):
    window, page, runtime = workbench
    collection = runtime.collection_service().create("删除")
    runtime.ingestion_service().ingest_text(collection, "仅此一条")
    page.refresh(selected_id=collection.id)
    page.sources.selectRow(0)
    service = runtime.source_service()
    monkeypatch.setattr(runtime, "source_service", lambda: service)
    messages = []
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: messages.append(args[-1]))

    def partial_delete(identifier):
        service.repository.delete(identifier)
        raise RuntimeError("清理未完成")

    monkeypatch.setattr(service, "delete", partial_delete)
    page.delete_source()
    assert messages == ["清理未完成"]
    assert page.sources.rowCount() == 0
    assert window.collection_context.collection_id == collection.id

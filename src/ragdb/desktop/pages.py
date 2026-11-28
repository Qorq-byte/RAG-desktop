"""Overview and knowledge-library pages for the desktop workbench."""

from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QThreadPool, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ragdb.desktop.components import PageShell, StatCard, StatusBadge
from ragdb.desktop.metadata_dialog import edit_metadata
from ragdb.desktop.workers import BackgroundTask
from ragdb.desktop.import_feedback import import_feedback


class OverviewPage(PageShell):
    def __init__(self, runtime) -> None:
        super().__init__("概览", "从资料进入学习，再把证据沉淀为可复用的知识。")
        self.runtime = runtime
        self.collection_id = None
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.source_count = StatCard("资料", "—")
        self.session_count = StatCard("问答会话", "—")
        self.artifact_count = StatCard("学习产物", "—")
        self.task_count = StatCard("最近任务（最多 20 条）", "—")
        self.session_count.setToolTip("当前集合下归档的全部会话；跨集合提问不会移动会话归档。")
        for card in (
            self.source_count,
            self.session_count,
            self.artifact_count,
            self.task_count,
        ):
            cards.addWidget(card)
        layout.addLayout(cards)
        activity = QFrame()
        activity.setProperty("card", True)
        activity_layout = QVBoxLayout(activity)
        activity_layout.setContentsMargins(18, 16, 18, 16)
        activity_layout.addWidget(QLabel("当前知识空间"))
        self.summary = QLabel("请选择或创建知识集合。")
        self.summary.setStyleSheet("font-size: 20px; font-weight: 650;")
        self.guidance = QLabel("在“集合与资料”中选择集合后，这里会显示它的学习进度。")
        self.guidance.setProperty("muted", True)
        self.guidance.setWordWrap(True)
        activity_layout.addWidget(self.summary)
        activity_layout.addWidget(self.guidance)
        layout.addWidget(activity)
        layout.addStretch()
        self.set_content(content)
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(2000)
        self.refresh_timer.timeout.connect(self.refresh)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        self.refresh_timer.start()

    def hideEvent(self, event) -> None:
        self.refresh_timer.stop()
        super().hideEvent(event)

    def show_collection(self, collection_id, name: str, _generation: int) -> None:
        self.collection_id = collection_id
        self.refresh()

    def _unavailable(self, summary: str, guidance: str) -> None:
        self.summary.setText(summary)
        self.guidance.setText(guidance)
        for card in (self.source_count, self.session_count, self.artifact_count, self.task_count):
            card.value.setText("—")

    def refresh(self) -> None:
        collection_id = self.collection_id
        if collection_id is None:
            self._unavailable("请选择或创建知识集合。", "在“集合与资料”中选择集合后，这里会显示它的学习进度。")
            return
        try:
            collections = self.runtime.collection_service().list_all()
        except Exception:
            self._unavailable("读取集合失败", "请检查数据目录是否可访问；概览会自动重试。")
            return
        collection = next(
            (item for item in collections if item.id == collection_id), None
        )
        if collection is None:
            self._unavailable("当前集合已不存在", "请在“集合与资料”中重新选择知识集合。")
            return
        self.summary.setText(f"当前集合：{collection.name}")
        readers = (
            (self.source_count, lambda: self.runtime.source_service().list_for_collection(collection)),
            (self.session_count, lambda: self.runtime.conversations.list_for_collection(collection_id, limit=None)),
            (self.artifact_count, lambda: self.runtime.artifacts.list_for_collection(collection_id)),
            (self.task_count, lambda: self.runtime.tasks.list_for_collection(collection_id)),
        )
        failed = False
        for card, read in readers:
            try:
                card.value.setText(str(len(read())))
            except Exception:
                card.value.setText("—")
                failed = True
        self.guidance.setText(
            "部分统计读取失败，已显示为 —；请检查数据目录，概览会自动重试。"
            if failed else "显示当前集合的资料、归档会话和学习产物总数，以及最近 20 条任务数量。页面打开时每 2 秒自动刷新。"
        )


class CollectionsPage(PageShell):
    collection_selected = Signal(object, str)
    records_changed = Signal()

    def __init__(self, runtime) -> None:
        super().__init__("集合与资料", "组织证据源，并跟踪每份资料的处理状态。")
        self.runtime = runtime
        self._tasks = set()
        self._import_in_flight = False
        self._import_metadata = {}
        self._metadata_collection_id = None
        create = QPushButton("新建集合")
        create.setProperty("primary", True)
        delete = QPushButton("删除集合")
        delete.setProperty("danger", True)
        refresh = QPushButton("刷新")
        self.import_button = QToolButton()
        self.import_button.setText("导入资料")
        self.import_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.import_button)
        self._metadata_action = menu.addAction("设置本次导入元数据…", self.configure_import_metadata)
        menu.addSeparator()
        for label, callback in (
            ("文件", self.import_file),
            ("目录", self.import_directory),
            ("文本", self.import_text),
            ("网页", self.import_web),
            ("GitHub 仓库", self.import_repository),
        ):
            menu.addAction(label, callback)
        self.import_button.setMenu(menu)
        self.feedback = StatusBadge("就绪", "success")
        for widget in (self.feedback, refresh, delete, self.import_button, create):
            self.actions.addWidget(widget)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._content_splitter = splitter
        collection_panel = QFrame()
        collection_panel.setProperty("card", True)
        collection_panel.setMinimumWidth(220)
        collection_panel.setMaximumWidth(320)
        left = QVBoxLayout(collection_panel)
        left.addWidget(QLabel("知识集合"))
        self.collections = QListWidget()
        self.collections.setSpacing(3)
        left.addWidget(self.collections, 1)
        source_panel = QFrame()
        source_panel.setProperty("card", True)
        right = QVBoxLayout(source_panel)
        source_header = QHBoxLayout()
        source_header.addWidget(QLabel("资料清单"))
        source_header.addStretch()
        delete_source = QPushButton("删除资料")
        delete_source.setProperty("danger", True)
        source_header.addWidget(delete_source)
        right.addLayout(source_header)
        self.sources = QTableWidget(0, 3)
        self.sources.setHorizontalHeaderLabels(("资料", "类型", "状态"))
        self.sources.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.sources.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sources.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.sources.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self.sources.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents
        )
        right.addWidget(self.sources, 1)
        self._collection_panel = collection_panel
        self._source_panel = source_panel
        splitter.addWidget(collection_panel)
        splitter.addWidget(source_panel)
        splitter.setStretchFactor(1, 1)
        self.set_content(splitter)

        create.clicked.connect(self.create_collection)
        delete.clicked.connect(self.delete_collection)
        refresh.clicked.connect(self.refresh)
        delete_source.clicked.connect(self.delete_source)
        self.collections.currentItemChanged.connect(self._select)
        self.refresh()

    def set_compact(self, compact: bool) -> None:
        super().set_compact(compact)
        self._content_splitter.setOrientation(
            Qt.Orientation.Vertical if compact else Qt.Orientation.Horizontal
        )
        self._collection_panel.setMinimumWidth(0)
        self._collection_panel.setMaximumWidth(16777215 if compact else 320)
        self._collection_panel.setMinimumHeight(120 if compact else 0)

    def refresh(self, *, selected_id=None) -> bool:
        current = self.collections.currentItem()
        if selected_id is None and current is not None:
            selected_id = current.data(Qt.ItemDataRole.UserRole).id
        # Read before clearing, so a failed refresh preserves the visible selection.
        collections = self.runtime.collection_service().list_all()
        with QSignalBlocker(self.collections):
            self.collections.clear()
            for collection in collections:
                item = QListWidgetItem(collection.name)
                item.setData(Qt.ItemDataRole.UserRole, collection)
                self.collections.addItem(item)
                if collection.id == selected_id:
                    self.collections.setCurrentItem(item)
        self._select(self.collections.currentItem(), None)
        self.feedback.setText(f"{self.collections.count()} 个集合")
        return self.collections.currentItem() is not None

    def create_collection(self) -> None:
        name, accepted = QInputDialog.getText(self, "新建集合", "集合名称")
        if accepted and name.strip():
            try:
                self.runtime.collection_service().create(name.strip())
            except Exception as error:
                QMessageBox.critical(self, "创建失败", str(error))
            self.refresh()

    def delete_collection(self) -> None:
        item = self.collections.currentItem()
        if (
            item is None
            or QMessageBox.question(
                self, "确认删除", "将删除集合及其全部索引，是否继续？"
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            self.runtime.collection_service().delete_by_name(item.text())
        except Exception as error:
            QMessageBox.critical(self, "删除失败", str(error))
        self.refresh()

    def _select(self, current, _previous) -> None:
        self.sources.setRowCount(0)
        collection = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        if self._metadata_collection_id != (collection.id if collection else None):
            self._metadata_collection_id = collection.id if collection else None
            self._set_import_metadata({})
        if current is None:
            self.collection_selected.emit(None, "未选择集合")
            return
        self.collection_selected.emit(collection.id, collection.name)
        for source in self.runtime.source_service().list_for_collection(collection):
            row = self.sources.rowCount()
            self.sources.insertRow(row)
            title = QTableWidgetItem(source.title)
            title.setData(Qt.ItemDataRole.UserRole, source)
            self.sources.setItem(row, 0, title)
            self.sources.setItem(row, 1, QTableWidgetItem(source.source_type.value))
            self.sources.setItem(row, 2, QTableWidgetItem(source.status.value))

    def _collection(self):
        item = self.collections.currentItem()
        if item is None:
            QMessageBox.information(self, "请选择集合", "请先选择一个知识集合。")
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def configure_import_metadata(self) -> None:
        if self._collection() is None:
            return
        metadata = edit_metadata(self, self._import_metadata)
        if metadata is not None:
            self._set_import_metadata(metadata)

    def _set_import_metadata(self, metadata) -> None:
        self._import_metadata = metadata
        self._metadata_action.setText("本次导入元数据（已设置）…" if metadata else "设置本次导入元数据…")
        self.import_button.setToolTip("下一次导入将使用已设置的元数据" if metadata else "导入资料")

    def _run_import(self, collection, function, kind: str = "file") -> None:
        metadata = self._import_metadata
        if self._run(collection, lambda: function(metadata), kind):
            self._set_import_metadata({})

    def _run(self, collection, function, kind: str = "file") -> bool:
        if self._import_in_flight:
            self.feedback.setText("当前导入尚未完成")
            self.feedback.setProperty("status", "warning")
            return False
        self._import_in_flight = True
        self.import_button.setEnabled(False)
        self.feedback.setText("正在导入…")
        self.feedback.setProperty("status", "warning")
        self.feedback.style().unpolish(self.feedback)
        self.feedback.style().polish(self.feedback)
        task = BackgroundTask(collection.id, lambda: self.runtime.run_import(collection, kind, function))
        self._tasks.add(task)
        task.signals.succeeded.connect(self._import_finished)
        task.signals.failed.connect(self._import_failed)
        def finished(_token, current=task) -> None:
            self._tasks.discard(current)
            self._import_in_flight = False
            self.import_button.setEnabled(True)
            self.records_changed.emit()

        task.signals.finished.connect(finished)
        QThreadPool.globalInstance().start(task)
        return True

    def _import_failed(self, _token, error: str) -> None:
        item = self.collections.currentItem()
        current = item.data(Qt.ItemDataRole.UserRole) if item else None
        if current is None or current.id != _token:
            return
        self.feedback.setText(f"导入失败：{error}")
        self.feedback.setProperty("status", "failure")

    def _import_finished(self, collection_id, _result) -> None:
        item = self.collections.currentItem()
        current = item.data(Qt.ItemDataRole.UserRole) if item else None
        if current is not None and current.id == collection_id:
            self._select(item, None)
            text, status = import_feedback(_result)
            self.feedback.setText(text)
            self.feedback.setProperty("status", status)
            self.feedback.style().unpolish(self.feedback)
            self.feedback.style().polish(self.feedback)

    def import_file(self) -> None:
        collection = self._collection()
        if collection is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "导入文件")
        if path:
            self._run_import(
                collection,
                lambda metadata: self.runtime.ingestion_service().ingest_file(
                    collection, Path(path), metadata
                ),
            )

    def import_directory(self) -> None:
        collection = self._collection()
        if collection is None:
            return
        path = QFileDialog.getExistingDirectory(self, "导入目录")
        if path:
            self._run_import(
                collection,
                lambda metadata: self.runtime.ingestion_service().ingest_directory(
                    collection, Path(path), metadata
                ),
                kind="directory",
            )

    def import_text(self) -> None:
        collection = self._collection()
        if collection is None:
            return
        text, accepted = QInputDialog.getMultiLineText(self, "导入文本", "内容")
        if accepted and text.strip():
            self._run_import(
                collection,
                lambda metadata: self.runtime.ingestion_service().ingest_text(
                    collection, text, "手动文本", metadata
                ),
                kind="text",
            )

    def import_web(self) -> None:
        collection = self._collection()
        if collection is None:
            return
        url, accepted = QInputDialog.getText(self, "导入网页", "URL")
        if accepted and url.strip():
            self._run_import(
                collection, lambda metadata: self.runtime.ingest_web(collection, url.strip(), metadata), kind="web",
            )

    def import_repository(self) -> None:
        collection = self._collection()
        if collection is None:
            return
        url, accepted = QInputDialog.getText(self, "导入 GitHub", "公开仓库 URL")
        if accepted and url.strip():
            self._run_import(
                collection,
                lambda metadata: self.runtime.ingest_repository(collection, url.strip(), metadata),
                kind="repository",
            )

    def delete_source(self) -> None:
        row = self.sources.currentRow()
        item = self.sources.item(row, 0) if row >= 0 else None
        if (
            item is None
            or QMessageBox.question(self, "确认删除", "将删除资料及其索引，是否继续？")
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            self.runtime.source_service().delete(item.data(Qt.ItemDataRole.UserRole).id)
            self._select(self.collections.currentItem(), None)
        except Exception as error:
            QMessageBox.critical(self, "删除失败", str(error))

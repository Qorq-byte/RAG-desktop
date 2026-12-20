"""Overview and knowledge-library pages for the desktop workbench."""

from html import escape
from pathlib import Path
from threading import Event

from PySide6.QtCore import QSignalBlocker, QThreadPool, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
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
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ragdb.desktop.components import PageShell, StatCard, StatusBadge
from ragdb.desktop.metadata_dialog import edit_metadata
from ragdb.desktop.source_preview import SourcePreview
from ragdb.desktop.workers import BackgroundTask
from ragdb.desktop.import_feedback import format_counts, import_feedback, source_type_label, source_status_label
from ragdb.domain.enums import SourceStatus, TaskStatus
from ragdb.infrastructure.parsers._common import source_path


class OverviewPage(PageShell):
    action_requested = Signal(str)

    def __init__(self, runtime) -> None:
        super().__init__("概览", "选择一个知识集合，导入资料后即可检索和提问。")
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
        self.task_count = StatCard("近期任务", "—")
        self.task_count.setToolTip("仅统计当前集合最近的 20 条任务。")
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
        activity_layout.setSpacing(10)
        self.step = QLabel("开始使用")
        self.step.setProperty("muted", True)
        activity_layout.addWidget(self.step)
        self.summary = QLabel("请选择或创建知识集合。")
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("font-size: 20px; font-weight: 650;")
        self.guidance = QLabel("在“集合与资料”中选择集合后，这里会显示它的学习进度。")
        self.guidance.setProperty("muted", True)
        self.guidance.setWordWrap(True)
        activity_layout.addWidget(self.summary)
        activity_layout.addWidget(self.guidance)
        actions = QHBoxLayout()
        self.primary_button = QPushButton()
        self.primary_button.setProperty("primary", True)
        self.secondary_button = QPushButton()
        self.settings_button = QPushButton("模型设置")
        self.settings_button.setToolTip("选择嵌入模型和问答模型，测试能否连接服务")
        for button in (self.primary_button, self.secondary_button, self.settings_button):
            button.clicked.connect(lambda _checked=False, b=button: self.action_requested.emit(b.property("action")))
            actions.addWidget(button)
        self.settings_button.setProperty("action", "settings")
        actions.addStretch()
        activity_layout.addLayout(actions)
        self._actions(("新建集合", "create"), ("选择集合", "collections"))
        layout.insertWidget(0, activity)
        layout.addStretch()
        self.set_content(content)
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(2000)
        self.refresh_timer.timeout.connect(self.refresh)

    def _actions(self, primary, secondary) -> None:
        for button, (text, action) in zip((self.primary_button, self.secondary_button), (primary, secondary)):
            button.setText(text)
            button.setProperty("action", action)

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
        self.step.setText("开始使用")
        self._actions(("新建集合", "create"), ("选择集合", "collections"))
        self.summary.setText(summary)
        self.guidance.setText(guidance)
        for card in (self.source_count, self.session_count, self.artifact_count, self.task_count):
            card.value.setText("—")

    def refresh(self) -> None:
        collection_id = self.collection_id
        if collection_id is None:
            self._unavailable("请选择或创建知识集合。", "把同一主题的文件放进一个集合。首次使用可先在模型设置中测试连接。")
            try:
                if self.runtime.collections.count():
                    self._actions(("选择集合", "collections"), ("新建集合", "create"))
            except Exception:
                self._unavailable("读取集合失败", "请检查数据目录是否可访问，概览会自动重试。")
            return
        try:
            collection = self.runtime.collections.get(collection_id)
        except Exception:
            self._unavailable("读取集合失败", "请检查数据目录是否可访问；概览会自动重试。")
            return
        if collection is None:
            self._unavailable("当前集合已不存在", "请在“集合与资料”中重新选择知识集合。")
            return
        self.summary.setText(f"当前集合：{collection.name}")
        failed = False
        try:
            total, ready, errors = self.runtime.sources.counts_for_collection(collection_id)
            self.source_count.value.setText(str(total))
        except Exception:
            total = ready = errors = 0
            self.source_count.value.setText("—")
            failed = True
        for card, store in (
            (self.session_count, self.runtime.conversations),
            (self.artifact_count, self.runtime.artifacts),
            (self.task_count, self.runtime.tasks),
        ):
            try:
                card.value.setText(str(store.count_for_collection(collection_id)))
            except Exception:
                card.value.setText("—")
                failed = True
        if ready:
            self.step.setText(f"{ready} 份资料可检索")
            self._actions(("向资料提问", "ask"), ("检索原文", "search"))
            guidance = "输入问题后，点击回答中的引用即可核对原文。"
        else:
            self.step.setText("准备资料")
            self._actions(("导入文件", "import"), ("管理资料", "collections"))
            guidance = "请导入第一份文件，也可以在“集合与资料”里粘贴文本或导入整个目录。"
            if total:
                guidance = "当前还没有可检索的资料，请在资料清单中检查索引状态。"
        if errors:
            guidance = f"有 {errors} 份资料需要检查，请在资料清单中查看原因。"
            self._actions(("检查资料", "collections"), ("向资料提问", "ask") if ready else ("导入文件", "import"))
        if failed:
            guidance = "部分统计读取失败，已显示为 —，请检查数据目录。概览会自动重试。"
        self.guidance.setText(guidance)


class CollectionsPage(PageShell):
    collection_selected = Signal(object, str)
    records_changed = Signal()
    busy_changed = Signal(bool)

    def __init__(self, runtime) -> None:
        super().__init__("集合与资料", "选择集合后导入资料，双击资料查看索引原文和位置。")
        self.runtime = runtime
        self._tasks = set()
        self._import_in_flight = False
        self._import_metadata = {}
        self._metadata_collection_id = None
        self._stop = Event()
        self._cancelled = False
        self._failures = []
        self._last_counts = ""
        self.preview_dialog = None
        self._compact = False
        create = QPushButton("新建集合")
        self.create_button = create
        delete = QPushButton("删除集合")
        self.delete_collection_button = delete
        delete.setProperty("danger", True)
        refresh = QPushButton("刷新")
        self.refresh_button = refresh
        self.import_button = QToolButton()
        self.import_button.setProperty("primary", True)
        self.import_button.setText("导入资料")
        self.import_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.import_button)
        self._metadata_action = menu.addAction("设置本次导入元数据…", self.configure_import_metadata)
        menu.addSeparator()
        for label, callback in (
            ("文件", self.import_file),
            ("多个文件", self.import_files),
            ("目录", self.import_directory),
            ("文本", self.import_text),
            ("网页", self.import_web),
            ("GitHub 仓库", self.import_repository),
        ):
            menu.addAction(label, callback)
        self.import_button.setMenu(menu)
        for widget in (refresh, delete, create, self.import_button):
            self.actions.addWidget(widget)

        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)
        self.compact_collections = QComboBox()
        self.compact_collections.setAccessibleName("当前知识集合")
        self.compact_collections.setPlaceholderText("选择知识集合")
        self.compact_collections.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.compact_collections.hide()
        body.addWidget(self.compact_collections)
        notice = QHBoxLayout()
        self.feedback = StatusBadge("就绪", "success")
        self.feedback.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.feedback.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.feedback.setWordWrap(True)
        self.error_button = QPushButton("失败详情")
        self.error_button.clicked.connect(self._show_errors)
        self.error_button.hide()
        self.cancel_button = QPushButton("取消导入")
        self.cancel_button.clicked.connect(self.cancel_import)
        self.cancel_button.hide()
        self.progress_bar = QProgressBar()
        self.progress_bar.setAccessibleName("文件导入进度")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(5)
        self.progress_bar.hide()
        self.progress_label = QLabel()
        self.progress_label.setTextFormat(Qt.TextFormat.PlainText)
        self.progress_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.progress_label.hide()
        notice.addWidget(self.feedback, 1)
        notice.addWidget(self.error_button)
        notice.addWidget(self.cancel_button)
        body.addLayout(notice)
        body.addWidget(self.progress_label)
        body.addWidget(self.progress_bar)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._content_splitter = splitter
        collection_panel = QFrame()
        collection_panel.setProperty("card", True)
        collection_panel.setMinimumWidth(220)
        collection_panel.setMaximumWidth(320)
        left = QVBoxLayout(collection_panel)
        left.addWidget(QLabel("知识集合"))
        self.collections = QListWidget()
        self.collections.setObjectName("collectionList")
        self.collections.setSpacing(3)
        self.collections.setAccessibleName("知识集合")
        self.collections.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left.addWidget(self.collections, 1)
        source_panel = QFrame()
        source_panel.setProperty("card", True)
        right = QVBoxLayout(source_panel)
        source_header = QHBoxLayout()
        self.source_summary = QLabel("资料清单")
        self.source_summary.setWordWrap(True)
        source_header.addWidget(self.source_summary, 1)
        self.preview_button = QPushButton("查看原文")
        self.preview_button.clicked.connect(self.preview_source)
        self.reindex_button = QPushButton("重新索引")
        self.reindex_button.setToolTip("使用当前切分设置重新解析所选本地文件，失败时保留可用旧版")
        self.reindex_button.clicked.connect(self.reindex_source)
        source_header.addWidget(self.preview_button)
        source_header.addWidget(self.reindex_button)
        delete_source = QPushButton("删除资料")
        self.delete_source_button = delete_source
        delete_source.setProperty("danger", True)
        source_header.addWidget(delete_source)
        right.addLayout(source_header)
        self.sources = QTableWidget(0, 3)
        self.sources.setAccessibleName("资料清单")
        self.sources.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.sources.setAlternatingRowColors(True)
        self.sources.setShowGrid(False)
        self.sources.verticalHeader().hide()
        self.sources.verticalHeader().setDefaultSectionSize(37)
        self.sources.setWordWrap(False)
        self.sources.setMinimumHeight(92)
        self.sources.setHorizontalHeaderLabels(("资料", "类型", "状态"))
        self.sources.horizontalHeader().setMinimumSectionSize(82)
        self.sources.horizontalHeaderItem(0).setTextAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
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
        self.source_empty = QLabel()
        self.source_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.source_empty.setWordWrap(True)
        self.source_empty.setProperty("muted", True)
        right.addWidget(self.source_empty, 1)
        right.addWidget(self.sources, 1)
        self._collection_panel = collection_panel
        self._source_panel = source_panel
        splitter.addWidget(collection_panel)
        splitter.addWidget(source_panel)
        splitter.setStretchFactor(1, 1)
        body.addWidget(splitter, 1)
        self.set_content(content)

        create.clicked.connect(self.create_collection)
        delete.clicked.connect(self.delete_collection)
        refresh.clicked.connect(self._refresh_ui)
        delete_source.clicked.connect(self.delete_source)
        self.sources.itemSelectionChanged.connect(self._update_actions)
        self.sources.cellDoubleClicked.connect(self.preview_source)
        self.collections.currentItemChanged.connect(self._select)
        self.compact_collections.currentIndexChanged.connect(self.collections.setCurrentRow)
        self.refresh()

    def set_compact(self, compact: bool) -> None:
        super().set_compact(compact)
        self._compact = compact
        self.subtitle.setVisible(not compact)
        self.compact_collections.setVisible(compact)
        self._collection_panel.setVisible(not compact)
        self._content_splitter.setOrientation(
            Qt.Orientation.Vertical if compact else Qt.Orientation.Horizontal
        )
        self._collection_panel.setMinimumWidth(0 if compact else 175)
        self._collection_panel.setMaximumWidth(16777215 if compact else 320)

    def _refresh_ui(self) -> None:
        try:
            self.refresh()
        except Exception as error:
            self._feedback("集合读取失败，请重试。", "failure", str(error))

    def refresh(self, *, selected_id=None) -> bool:
        current = self.collections.currentItem()
        if selected_id is None and current is not None:
            selected_id = current.data(Qt.ItemDataRole.UserRole).id
        # Read before clearing, so a failed refresh preserves the visible selection.
        collections = self.runtime.collection_service().list_all()
        with QSignalBlocker(self.collections), QSignalBlocker(self.compact_collections):
            self.collections.clear()
            self.compact_collections.clear()
            for collection in collections:
                item = QListWidgetItem(collection.name)
                item.setToolTip(escape(collection.name))
                item.setData(Qt.ItemDataRole.UserRole, collection)
                self.collections.addItem(item)
                self.compact_collections.addItem(collection.name)
                if collection.id == selected_id:
                    self.collections.setCurrentItem(item)
        self._select(self.collections.currentItem(), None)
        if not self._import_in_flight and self.collections.currentItem() is None:
            self._feedback("请选择一个知识集合。" if collections else "点击“新建集合”，开始导入资料。", "info")
        return self.collections.currentItem() is not None

    def create_collection(self) -> None:
        if self._import_in_flight:
            return
        name, accepted = QInputDialog.getText(self, "新建集合", "集合名称")
        if accepted and name.strip():
            try:
                collection = self.runtime.collection_service().create(name.strip())
            except Exception as error:
                QMessageBox.critical(self, "创建失败", str(error))
                return
            self.refresh(selected_id=collection.id)
            self.records_changed.emit()

    def delete_collection(self) -> None:
        if self._import_in_flight:
            return
        item = self.collections.currentItem()
        if (
            item is None
            or QMessageBox.question(
                self, "确认删除", f"将删除集合“{item.text()}”及其全部资料、会话和学习产物。此操作无法撤销，是否继续？"
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            self.runtime.collection_service().delete_by_name(item.text())
        except Exception as error:
            QMessageBox.critical(self, "删除失败", str(error))
        self._refresh_ui()
        self.records_changed.emit()

    def _select(self, current, _previous) -> None:
        with QSignalBlocker(self.compact_collections):
            self.compact_collections.setCurrentIndex(self.collections.currentRow())
        self.compact_collections.setToolTip(escape(current.text()) if current else "")
        self.sources.setRowCount(0)
        collection = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        if self._metadata_collection_id != (collection.id if collection else None):
            self._reset_errors()
            self._metadata_collection_id = collection.id if collection else None
            self._set_import_metadata({})
            if not self._import_in_flight:
                self._feedback("可以导入文件、目录、文本、网页或公开仓库。", "info")
            else:
                self._feedback("另一集合正在导入资料。", "warning")
                self.progress_label.clear()
                self.progress_label.setToolTip("")
        self._update_actions()
        self.source_summary.setText("资料清单")
        self.source_empty.setVisible(True)
        self.sources.setVisible(False)
        if current is None:
            self.source_empty.setText("选择集合后可查看资料和索引状态。")
            self.collection_selected.emit(None, "未选择集合")
            return
        self.collection_selected.emit(collection.id, collection.name)
        try:
            sources = self.runtime.source_service().list_for_collection(collection)
        except Exception as error:
            self._feedback("资料读取失败，请检查数据目录后刷新。", "failure", str(error))
            self.source_empty.setText("资料清单暂时不可用。")
            return
        ready = sum(s.status == SourceStatus.READY and s.current_generation > 0 for s in sources)
        errors = sum(bool(s.error_message) or s.status in (SourceStatus.FAILED, SourceStatus.OCR_REQUIRED) for s in sources)
        self.source_summary.setText(f"{len(sources)} 份资料  ·  可检索 {ready}  ·  异常 {errors}")
        self.source_empty.setText("集合里还没有资料。点击“导入资料”添加文件，也可直接粘贴文本。")
        self.source_empty.setVisible(not sources)
        self.sources.setVisible(bool(sources))
        self.sources.setRowCount(len(sources))
        for row, source in enumerate(sources):
            title = QTableWidgetItem(source.title)
            title.setData(Qt.ItemDataRole.UserRole, source)
            title.setToolTip(escape(f"{source.title}\n{source.uri}"))
            self.sources.setItem(row, 0, title)
            kind = QTableWidgetItem(source_type_label(source))
            kind.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.sources.setItem(row, 1, kind)
            status = QTableWidgetItem(source_status_label(source))
            status.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            status.setToolTip(escape(source.error_message or f"索引版本 {source.current_generation}"))
            self.sources.setItem(row, 2, status)
        self._update_actions()

    def _collection(self):
        item = self.collections.currentItem()
        if item is None:
            QMessageBox.information(self, "请选择集合", "请先选择一个知识集合。")
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _selected_source(self):
        row = self.sources.currentRow()
        item = self.sources.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _update_actions(self) -> None:
        idle = not self._import_in_flight
        selected = self.collections.currentItem() is not None
        self.create_button.setEnabled(idle)
        self.delete_collection_button.setEnabled(idle and selected)
        self.refresh_button.setEnabled(idle)
        self.import_button.setEnabled(idle and selected)
        self.collections.setEnabled(idle)
        self.compact_collections.setEnabled(idle)
        source = self._selected_source()
        self.preview_button.setEnabled(source is not None)
        self.reindex_button.setEnabled(idle and source is not None and source.uri.startswith("file://"))
        self.delete_source_button.setEnabled(idle and source is not None)

    def preview_source(self) -> None:
        source = self._selected_source()
        if source is None:
            return
        if self.preview_dialog:
            self.preview_dialog.close()
            self.preview_dialog.deleteLater()
        self.preview_dialog = SourcePreview(self, self.runtime, source)
        self.preview_dialog.open()

    def reindex_source(self) -> None:
        source = self._selected_source()
        collection = self._collection()
        if collection and source and source.uri.startswith("file://") and source.collection_id == collection.id:
            self._run(collection, lambda: self.runtime.ingestion_service().ingest_file(
                collection, source_path(source), source.metadata, force_reindex=True,
            ), kind="reindex")

    def _feedback(self, message, status, details="") -> None:
        self.feedback.setText(message)
        self.feedback.setToolTip(escape(details or message))
        if self.feedback.property("status") != status:
            self.feedback.setProperty("status", status)
            self.feedback.style().unpolish(self.feedback)
            self.feedback.style().polish(self.feedback)

    def _reset_errors(self):
        self._failures.clear()
        self.error_button.hide()
        self.error_button.setToolTip("")

    def _add_error(self, message):
        if not self._failures or self._failures[-1] != message:
            self._failures.append(message)
        self.error_button.setToolTip(escape(self._failures[0][:350]))
        self.error_button.show()

    def _show_errors(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("导入失败详情")
        layout = QVBoxLayout(dialog)
        reasons = QPlainTextEdit()
        reasons.setReadOnly(True)
        reasons.setPlainText("\n\n".join(self._failures))
        layout.addWidget(reasons)
        close = QPushButton("关闭")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.resize(min(650, self.window().width() - 64), min(460, self.window().height() - 80))
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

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
        self._cancelled = False
        self._stop = Event()
        self._last_counts = ""
        self._reset_errors()
        self._update_actions()
        self._feedback("正在导入…", "warning")
        self.progress_bar.setRange(0, 0)
        self.progress_bar.show()
        self.progress_label.setText("正在准备…")
        self.progress_label.show()
        self.cancel_button.setEnabled(True)
        self.cancel_button.show()

        def execute():
            return self.runtime.run_import(
                collection, kind, function, should_cancel=self._stop.is_set,
                on_progress=lambda snapshot: task.signals.progress.emit(collection.id, kind, snapshot),
            )

        task = BackgroundTask(collection.id, execute)
        self._tasks.add(task)
        task.signals.progress.connect(self._import_progress)
        task.signals.succeeded.connect(self._import_finished)
        task.signals.failed.connect(self._import_failed)
        task.signals.finished.connect(self._import_complete)
        self.busy_changed.emit(True)
        QThreadPool.globalInstance().start(task)
        return True

    @Slot(object)
    def _import_complete(self, collection_id):
        self._tasks.clear()
        self._import_in_flight = False
        self.progress_bar.hide()
        self.progress_label.hide()
        self.cancel_button.hide()
        self._update_actions()
        if collection_id != self._metadata_collection_id:
            self._feedback("另一集合的导入任务已结束，请在对应集合查看记录。", "info")
        self.busy_changed.emit(False)
        self.records_changed.emit()

    def cancel_import(self):
        if self._import_in_flight:
            self._stop.set()
            self.cancel_button.setEnabled(False)
            self.progress_label.setText("正在取消，等待当前解析或模型请求结束…")

    @Slot(object, str, object)
    def _import_progress(self, collection_id, kind, snapshot):
        if collection_id != self._metadata_collection_id:
            return
        task = snapshot.task
        self._cancelled = task.status == TaskStatus.CANCELLED
        self._last_counts = format_counts(task.model_dump())
        total = snapshot.total or (1 if kind in {"file", "reindex", "text"} else None)
        prefix = "正在导入"
        if total:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(task.processed_count)
            prefix += f" {task.processed_count}/{total}"
        self._feedback(f"{prefix} · {self._last_counts}", "warning")
        if not self._stop.is_set():
            text = "  ·  ".join(filter(None, (snapshot.stage, snapshot.current)))
            self.progress_label.setText(text)
            self.progress_label.setToolTip(escape(text))
        if snapshot.error:
            self._add_error("  ·  ".join(filter(None, (snapshot.current, snapshot.error))))

    @Slot(object, str)
    def _import_failed(self, _token, error: str) -> None:
        item = self.collections.currentItem()
        current = item.data(Qt.ItemDataRole.UserRole) if item else None
        if current is None or current.id != _token:
            return
        self._select(item, None)
        if self._cancelled:
            self._feedback(f"已取消，保留已完成项 · {self._last_counts}", "warning")
        else:
            if not self._failures:
                self._add_error(error)
            self._feedback(f"导入失败 · {self._last_counts}  请查看失败详情。", "failure", error)

    @Slot(object, object)
    def _import_finished(self, collection_id, _result) -> None:
        item = self.collections.currentItem()
        current = item.data(Qt.ItemDataRole.UserRole) if item else None
        if current is not None and current.id == collection_id:
            self._select(item, None)
            text, status = import_feedback(_result)
            self._feedback(text, status)

    def import_files(self) -> None:
        collection = self._collection()
        if collection is None:
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "选择多个文件")
        if paths:
            self._run_import(collection, lambda metadata: self.runtime.ingestion_service().ingest_files(
                collection, tuple(Path(path) for path in paths), metadata,
            ), kind="files")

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
        if self._import_in_flight:
            return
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
        except Exception as error:
            QMessageBox.critical(self, "删除失败", str(error))
        self._select(self.collections.currentItem(), None)
        self.records_changed.emit()

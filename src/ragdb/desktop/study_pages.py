"""Search, chat, and learning artifact pages."""

from PySide6.QtCore import QThreadPool, Qt, Signal, QSize
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ragdb.desktop.components import PageShell, ResultCard, StatusBadge
from ragdb.desktop.metadata_dialog import edit_metadata
from ragdb.desktop.workers import BackgroundTask
from ragdb.desktop.chat_page import ChatPage
from ragdb.domain.enums import ArtifactType


class AsyncPage(PageShell):
    details_requested = Signal(str)

    def __init__(self, runtime, title: str, description: str) -> None:
        super().__init__(title, description)
        self.runtime = runtime
        self.collection_id = None
        self.generation = 0
        self._tasks = set()
        self._active_task = None
        self.feedback = StatusBadge("等待操作", "success")
        self.actions.addWidget(self.feedback)

    def set_collection(self, collection_id, _name: str, generation: int) -> None:
        self.collection_id, self.generation = collection_id, generation

    def _set_feedback(self, text: str, status: str) -> None:
        self.feedback.setText(text)
        self.feedback.setProperty("status", status)
        self.feedback.style().unpolish(self.feedback)
        self.feedback.style().polish(self.feedback)

    def run_task(self, function, success, trigger=None, success_message: str = "已完成", *, on_failure=None) -> bool:
        if self._active_task is not None:
            self._set_feedback("当前操作尚未完成", "warning")
            return False
        token = (self.collection_id, self.generation)
        if trigger is not None:
            trigger.setEnabled(False)
        self._set_feedback("处理中…", "warning")
        task = BackgroundTask(token, function)
        self._active_task = task
        self._tasks.add(task)

        def completed(current, result):
            if self._active_task is task and current == (self.collection_id, self.generation):
                success(result)
                self._set_feedback(success_message, "success")

        def failed(current, error):
            if self._active_task is task and current == (self.collection_id, self.generation):
                if on_failure is not None:
                    on_failure()
                self._set_feedback(f"失败：{error}", "failure")

        task.signals.succeeded.connect(completed)
        task.signals.failed.connect(failed)
        def finished(_token):
            self._tasks.discard(task)
            if self._active_task is task:
                self._active_task = None
                if trigger is not None:
                    trigger.setEnabled(True)

        task.signals.finished.connect(finished)
        QThreadPool.globalInstance().start(task)
        return True

    def require_collection(self) -> bool:
        if self.collection_id is None:
            self._set_feedback("请先选择知识集合", "warning")
            return False
        return True


class SearchPage(AsyncPage):
    details_cleared = Signal()

    def __init__(self, runtime) -> None:
        super().__init__(runtime, "检索", "用关键词定位资料中的原始证据。")
        self.filters = {}
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        search_bar = QFrame()
        search_bar.setProperty("card", True)
        row = QHBoxLayout(search_bar)
        self.query = QLineEdit()
        self.query.setPlaceholderText("搜索概念、事实或代码符号")
        self.search_button = QPushButton("检索")
        self.search_button.setProperty("primary", True)
        self.filter_button = QPushButton("筛选")
        row.addWidget(self.query, 1)
        row.addWidget(self.filter_button)
        row.addWidget(self.search_button)
        layout.addWidget(search_bar)
        self.result_caption = QLabel("请选择知识集合后开始检索。")
        self.result_caption.setTextFormat(Qt.TextFormat.PlainText)
        self.result_caption.setProperty("muted", True)
        layout.addWidget(self.result_caption)
        self.results = QListWidget()
        self.results.setSpacing(8)
        layout.addWidget(self.results, 1)
        self.set_content(content)
        self.search_button.clicked.connect(self.search)
        self.filter_button.clicked.connect(self.configure_filters)
        self.query.returnPressed.connect(self.search)
        self.results.currentItemChanged.connect(self.show_details)

    def set_collection(self, collection_id, name: str, generation: int) -> None:
        if (collection_id, generation) == (self.collection_id, self.generation):
            return
        super().set_collection(collection_id, name, generation)
        self._reset_search()

    def configure_filters(self) -> None:
        filters = edit_metadata(self, self.filters, for_search=True)
        if filters is None or filters == self.filters:
            return
        self.filters = filters
        self.filter_button.setText(f"筛选 ({len(filters)})" if filters else "筛选")
        self._reset_search()
        if self.collection_id and self.query.text().strip():
            self.search()

    def _reset_search(self) -> None:
        self._active_task = None
        self.search_button.setEnabled(True)
        self._set_feedback("等待操作", "success")
        self._clear_results("输入关键词开始检索。" if self.collection_id else "请选择知识集合后开始检索。")

    def search(self) -> None:
        if not self.require_collection() or not self.query.text().strip():
            return
        query, collection_id = self.query.text().strip(), self.collection_id
        filters = self.filters
        started = self.run_task(
            lambda: self.runtime.search_service().search(collection_id, query, filters=filters),
            self.show_results,
            self.search_button,
            "检索完成",
            on_failure=lambda: self._clear_results("检索失败，可使用当前关键词重试。"),
        )
        if started:
            self._clear_results(f"正在检索「{query}」…")

    def _clear_results(self, caption: str) -> None:
        self.results.clear()
        self.result_caption.setText(caption)
        self.details_cleared.emit()

    def show_results(self, hits) -> None:
        self._clear_results(f"找到 {len(hits)} 条证据")
        for hit in hits:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, hit)
            item.setSizeHint(QSize(0, 104))
            self.results.addItem(item)
            metadata = f"#{hit.rank}  ·  {hit.source_uri}"
            self.results.setItemWidget(
                item, ResultCard(hit.source_title, hit.text[:190], metadata)
            )
        if not hits:
            self.result_caption.setText("没有找到匹配资料。请调整筛选条件或关键词。" if self.filters
                                        else "没有找到证据。请尝试更具体的关键词，或先导入相关资料。")

    def show_details(self, current, _previous) -> None:
        if current is None:
            self.details_cleared.emit()
            return
        hit = current.data(Qt.ItemDataRole.UserRole)
        self.details_requested.emit(
            f"{hit.source_title}\n{hit.source_uri}\n\n{hit.text}\n\n位置：{hit.position.model_dump(exclude_none=True)}\n评分：{hit.scores.model_dump(exclude_none=True)}"
        )


class ArtifactsPage(AsyncPage):
    count_changed = Signal()

    def __init__(self, runtime) -> None:
        super().__init__(runtime, "学习产物", "把检索证据整理为提纲、卡片和复习材料。")
        self.kind = QComboBox()
        for kind in ArtifactType:
            self.kind.addItem(kind.value, kind)
        self.topic = QLineEdit()
        self.topic.setPlaceholderText("生成主题")
        self.topic.setMinimumWidth(200)
        self.generate_button = QPushButton("生成")
        self.generate_button.setProperty("primary", True)
        delete = QPushButton("删除")
        delete.setProperty("danger", True)
        for widget in (self.kind, self.topic, self.generate_button, delete):
            self.actions.addWidget(widget)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._content_splitter = splitter
        history = QFrame()
        history.setProperty("card", True)
        history_layout = QVBoxLayout(history)
        history_layout.addWidget(QLabel("产物历史"))
        self.items = QListWidget()
        history_layout.addWidget(self.items, 1)
        preview = QFrame()
        preview.setProperty("card", True)
        preview_layout = QVBoxLayout(preview)
        preview_layout.addWidget(QLabel("内容预览"))
        self.content = QTextBrowser()
        self.content.setPlaceholderText("选择产物后查看内容与引用。")
        preview_layout.addWidget(self.content, 1)
        self._history_panel = history
        self._preview_panel = preview
        splitter.addWidget(history)
        splitter.addWidget(preview)
        splitter.setStretchFactor(1, 2)
        self.set_content(splitter)
        self.generate_button.clicked.connect(self.generate)
        delete.clicked.connect(self.delete)
        self.items.currentItemChanged.connect(self.show_artifact)

    def set_compact(self, compact: bool) -> None:
        super().set_compact(compact)
        self._content_splitter.setOrientation(
            Qt.Orientation.Vertical if compact else Qt.Orientation.Horizontal
        )
        self._history_panel.setMinimumWidth(0)
        self._history_panel.setMinimumHeight(120 if compact else 0)

    def set_collection(self, collection_id, name: str, generation: int) -> None:
        super().set_collection(collection_id, name, generation)
        self.refresh()

    def refresh(self) -> None:
        self.items.clear()
        self.content.clear()
        if self.collection_id:
            for artifact in self.runtime.artifacts.list_for_collection(
                self.collection_id
            ):
                item = QListWidgetItem(
                    f"{artifact.artifact_type.value}  ·  {artifact.title}"
                )
                item.setData(Qt.ItemDataRole.UserRole, artifact)
                self.items.addItem(item)
        self.count_changed.emit()

    def generate(self) -> None:
        if not self.require_collection() or not self.topic.text().strip():
            return
        topic, kind, collection_id = (
            self.topic.text().strip(),
            self.kind.currentData(),
            self.collection_id,
        )
        self.run_task(
            lambda: self.runtime.generation_service().generate(
                collection_id, kind, topic
            ),
            self.generated,
            self.generate_button,
            "已生成学习产物",
        )

    def generated(self, artifact) -> None:
        if artifact is None:
            self._set_feedback("证据不足，请补充资料或缩小主题", "warning")
            return
        self.refresh()

    def show_artifact(self, current, _previous) -> None:
        if current is None:
            return
        artifact = current.data(Qt.ItemDataRole.UserRole)
        self.content.setMarkdown(artifact.content)
        citations = self.runtime.artifacts.list_citations(artifact.id)
        self.details_requested.emit(
            "\n".join(
                f"[{c.display_index}] {c.source_title}\n{c.source_uri}"
                for c in citations
            )
        )

    def delete(self) -> None:
        item = self.items.currentItem()
        if (
            item is None
            or QMessageBox.question(self, "确认删除", "确认删除该学习产物？")
            != QMessageBox.StandardButton.Yes
        ):
            return
        self.runtime.artifacts.delete(item.data(Qt.ItemDataRole.UserRole).id)
        self.refresh()

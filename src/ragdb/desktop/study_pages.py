"""Search, chat, and learning artifact pages."""

from collections.abc import Callable
from dataclasses import dataclass
from html import escape
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname
from uuid import UUID, uuid4

from PySide6.QtCore import QSize, QThreadPool, Qt, Signal, Slot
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
    QVBoxLayout,
    QWidget,
)

from ragdb.desktop.components import PageShell, ResultCard, StatusBadge
from ragdb.desktop.metadata_dialog import edit_metadata
from ragdb.desktop.workers import BackgroundTask
from ragdb.desktop.chat_page import ChatPage as ChatPage
from ragdb.desktop.chat_widgets import ModelText
from ragdb.domain.enums import ArtifactType
from ragdb.presentation import format_source_position


ARTIFACT_LABELS = {
    ArtifactType.SUMMARY: "摘要", ArtifactType.OUTLINE: "提纲", ArtifactType.NOTES: "笔记",
    ArtifactType.QUIZ: "习题", ArtifactType.CARDS: "学习卡片",
}


@dataclass(slots=True)
class _PageRequest:
    worker: BackgroundTask
    scope: tuple | None
    success: Callable
    trigger: QPushButton | None
    success_message: str | None
    on_failure: Callable | None


class AsyncPage(PageShell):
    details_requested = Signal(str)
    details_cleared = Signal()
    busy_changed = Signal(bool)

    def __init__(self, runtime, title: str, description: str) -> None:
        super().__init__(title, description)
        self.runtime = runtime
        self.collection_id = None
        self.generation = 0
        self._tasks: dict[UUID, _PageRequest] = {}
        self._active_task = None
        self.feedback = StatusBadge("等待操作", "success")
        self.feedback.setMaximumWidth(260)
        self.actions.addWidget(self.feedback)

    def set_collection(self, collection_id, _name: str, generation: int) -> None:
        self.collection_id, self.generation = collection_id, generation

    def _set_feedback(self, text: str, status: str) -> None:
        self.feedback.setWordWrap(self.feedback.fontMetrics().horizontalAdvance(text) > 236)
        self.feedback.setText(text if len(text) <= 56 else text[:55] + "…")
        self.feedback.setToolTip(f"<qt>{escape(text)}</qt>")
        self.feedback.setProperty("status", status)
        self.feedback.style().unpolish(self.feedback)
        self.feedback.style().polish(self.feedback)

    def run_task(self, function, success, trigger=None, success_message: str | None = "已完成",
                 *, on_failure=None, collection_bound: bool = True) -> bool:
        if self._active_task is not None:
            self._set_feedback("当前操作尚未完成", "warning")
            return False
        token = uuid4()
        scope = (self.collection_id, self.generation) if collection_bound else None
        if trigger is not None:
            trigger.setEnabled(False)
        self._set_feedback("处理中…", "warning")
        task = BackgroundTask(token, function)
        self._active_task = token
        self._tasks[token] = _PageRequest(task, scope, success, trigger, success_message, on_failure)
        self.busy_changed.emit(True)
        # Bound QObject slots avoid a C++ signal retaining a Python closure
        # that owns its own task, the page and the entire account runtime.
        task.signals.succeeded.connect(self._completed)
        task.signals.failed.connect(self._failed)
        task.signals.finished.connect(self._finished)
        QThreadPool.globalInstance().start(task)
        return True

    def _current_request(self, token) -> _PageRequest | None:
        request = self._tasks.get(token)
        if token != self._active_task or request is None:
            return None
        if request.scope is not None and request.scope != (self.collection_id, self.generation):
            return None
        return request

    @Slot(object, object)
    def _completed(self, token, result):
        request = self._current_request(token)
        if request is not None:
            request.success(result)
            if request.success_message is not None:
                self._set_feedback(request.success_message, "success")

    @Slot(object, str)
    def _failed(self, token, error):
        request = self._current_request(token)
        if request is not None:
            if request.on_failure is not None:
                request.on_failure()
            self._set_feedback(f"失败：{error}", "failure")

    @Slot(object)
    def _finished(self, token):
        request = self._tasks.pop(token, None)
        if request is None:
            return
        if self._active_task == token:
            self._active_task = None
            if request.trigger is not None:
                request.trigger.setEnabled(True)
        if not self._tasks:
            self.busy_changed.emit(False)

    def require_collection(self) -> bool:
        if self.collection_id is None:
            self._set_feedback("请先选择知识集合", "warning")
            return False
        return True


def _source_label(uri: str) -> str:
    """Present a compact label without accessing files or changing the stored URI."""
    if uri.startswith("manual://"):
        return f"手动文本 · {uri.removeprefix('manual://')[:8]}"
    if uri.lower().startswith("file:"):
        try:
            return Path(url2pathname(urlsplit(uri).path)).name or uri
        except (ValueError, OSError):
            return uri
    return uri


class SearchPage(AsyncPage):
    stack_compact_actions = False

    def __init__(self, runtime) -> None:
        super().__init__(runtime, "检索", "在当前集合中查找原文，可按标签、课程和日期筛选。")
        self.filters = {}
        self._submitted_query = None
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
        self.query.textChanged.connect(self._query_changed)
        self.results.currentItemChanged.connect(self.show_details)

    def _query_changed(self, text):
        if self._submitted_query is not None and text.strip() != self._submitted_query:
            self._reset_search()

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
        self._submitted_query = None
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
            self._submitted_query = query
            self._clear_results(f"正在检索「{query[:40]}」…")

    def _clear_results(self, caption: str) -> None:
        self.results.clear()
        self.result_caption.setText(caption)
        self.details_cleared.emit()

    def show_results(self, hits) -> None:
        self._clear_results(f"找到 {len(hits)} 条证据，选择结果后可查看详情。")
        for hit in hits:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, hit)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{hit.source_title}，{hit.text[:100]}")
            self.results.addItem(item)
            position = format_source_position(hit.position)
            metadata = "  ·  ".join(part for part in (f"#{hit.rank}", position, _source_label(hit.source_uri)) if part)
            card = ResultCard(hit.source_title, hit.text, metadata, query=self.query.text().strip())
            self.results.setItemWidget(item, card)
            item.setSizeHint(QSize(0, max(96, card.sizeHint().height())))
        if not hits:
            self.result_caption.setText("没有找到匹配资料。请调整筛选条件或关键词。" if self.filters
                                        else "没有找到证据。请尝试更具体的关键词，或先导入相关资料。")

    def show_details(self, current, previous) -> None:
        # The result card covers the native delegate's selection fill.
        for item, selected in ((previous, False), (current, True)):
            if item is not None:
                card = self.results.itemWidget(item)
                if card is not None:
                    card.setProperty("activeResult", selected)
                    card.style().unpolish(card)
                    card.style().polish(card)
                    card.update()
        if current is None:
            self.details_cleared.emit()
            return
        hit = current.data(Qt.ItemDataRole.UserRole)
        lines = [hit.source_title]
        position = format_source_position(hit.position)
        if position:
            lines.append(position)
        lines.extend(("", hit.text))
        scores = [
            f"{name} {value:.4g}" for name, value in (
                ("语义", hit.scores.semantic), ("关键词", hit.scores.keyword),
                ("融合", hit.scores.fusion), ("重排", hit.scores.rerank),
            ) if value is not None
        ]
        if scores:
            lines.extend(("", "  ·  ".join(scores)))
        lines.extend(("", "来源地址", hit.source_uri))
        self.details_requested.emit("\n".join(lines))


class ArtifactsPage(AsyncPage):
    count_changed = Signal()

    def __init__(self, runtime) -> None:
        super().__init__(runtime, "学习产物", "把检索证据整理为提纲、卡片和复习材料。")
        self.kind = QComboBox()
        for kind in ArtifactType:
            self.kind.addItem(ARTIFACT_LABELS[kind], kind.value)
        self.kind.setAccessibleName("学习产物类型")
        self.topic = QLineEdit()
        self.topic.setPlaceholderText("生成主题")
        self.topic.setMaxLength(128)
        self.topic.setMinimumWidth(100)
        self.generate_button = QPushButton("生成")
        self.generate_button.setProperty("primary", True)
        self.delete_button = QPushButton("删除产物")
        self.delete_button.setProperty("danger", True)
        self.delete_button.setEnabled(False)
        self.actions.addStretch()
        self.actions.addWidget(self.delete_button)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QHBoxLayout()
        form.addWidget(self.kind)
        form.addWidget(self.topic, 1)
        form.addWidget(self.generate_button)
        layout.addLayout(form)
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
        self.content = ModelText()
        self.content.setPlaceholderText("选择产物后查看内容与引用。")
        preview_layout.addWidget(self.content, 1)
        self._history_panel = history
        self._preview_panel = preview
        splitter.addWidget(history)
        splitter.addWidget(preview)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)
        self.set_content(content)
        self.generate_button.clicked.connect(self.generate)
        self.topic.returnPressed.connect(self.generate)
        self.delete_button.clicked.connect(self.delete)
        self.items.currentItemChanged.connect(self.show_artifact)

    def set_compact(self, compact: bool) -> None:
        super().set_compact(compact)
        self._content_splitter.setOrientation(
            Qt.Orientation.Vertical if compact else Qt.Orientation.Horizontal
        )
        self._history_panel.setMinimumWidth(0)
        self._history_panel.setMinimumHeight(88 if compact else 0)

    def set_collection(self, collection_id, name: str, generation: int) -> None:
        if (collection_id, generation) != (self.collection_id, self.generation):
            self._active_task = None
            self.generate_button.setEnabled(True)
            self._set_feedback("等待操作", "success")
        super().set_collection(collection_id, name, generation)
        self.refresh()

    def refresh(self, selected_id=None) -> None:
        self.items.clear()
        self.content.clear()
        self.details_cleared.emit()
        if self.collection_id:
            try:
                artifacts = self.runtime.artifacts.list_for_collection(self.collection_id)
            except Exception:
                self._set_feedback("读取产物失败，请刷新集合后重试", "failure")
                return
            for artifact in artifacts:
                label = ARTIFACT_LABELS.get(artifact.artifact_type.value, artifact.artifact_type.value)
                item = QListWidgetItem(f"{label}  ·  {artifact.title}")
                item.setData(Qt.ItemDataRole.UserRole, artifact)
                self.items.addItem(item)
                if selected_id is not None and artifact.id == selected_id:
                    self.items.setCurrentItem(item)
        self.count_changed.emit()

    def generate(self) -> None:
        if not self.require_collection():
            return
        topic = self.topic.text().strip()
        if not topic:
            self._set_feedback("请输入生成主题", "warning")
            self.topic.setFocus()
            return
        # Qt converts StrEnum values to str when they cross a QVariant boundary.
        kind, collection_id = ArtifactType(self.kind.currentData()), self.collection_id

        def generate():
            service = self.runtime.generation_service()
            try:
                return service.generate(collection_id, kind, topic)
            finally:
                if hasattr(service, "close"):
                    service.close()

        self.run_task(generate, self.generated, self.generate_button, success_message=None)

    def generated(self, artifact) -> None:
        if artifact is None:
            self._set_feedback("证据不足，请补充资料或缩小主题", "warning")
            return
        self._set_feedback("已生成学习产物", "success")
        self.refresh(selected_id=artifact.id)

    def show_artifact(self, current, _previous) -> None:
        self.details_cleared.emit()
        self.delete_button.setEnabled(current is not None)
        if current is None:
            self.content.clear()
            return
        artifact = current.data(Qt.ItemDataRole.UserRole)
        self.content.set_model_text(artifact.content)
        try:
            citations = self.runtime.artifacts.list_citations(artifact.id)
        except Exception:
            self._set_feedback("读取引用失败，请重新选择产物", "failure")
            return
        details = []
        for citation in citations:
            lines = [f"[{citation.display_index}] {citation.source_title}", citation.source_uri]
            position = format_source_position(citation.position)
            if position:
                lines.append(position)
            # Older archives may lack a snapshot. Do not substitute an excerpt
            # from a newer generation of the same document.
            lines.extend(("", getattr(citation, "excerpt", None) or "原文片段不可用，请按来源位置核对。"))
            details.append("\n".join(lines))
        self.details_requested.emit("\n\n".join(details))

    def delete(self) -> None:
        item = self.items.currentItem()
        if (
            item is None
            or QMessageBox.question(self, "确认删除", "确认删除该学习产物？")
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            self.runtime.artifacts.delete(item.data(Qt.ItemDataRole.UserRole).id)
        except Exception:
            self._set_feedback("删除失败，请检查数据库后重试", "failure")
            return
        self._set_feedback("产物已删除", "success")
        self.refresh()

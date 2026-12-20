"""Conversation page: immediate messages, real progress and streamed answers."""

from threading import Event
from html import escape
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, QThreadPool, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ragdb.desktop.components import PageShell
from ragdb.desktop.chat_widgets import ConversationView, QuestionEditor
from ragdb.desktop.conversation_manager import ConversationManagerDialog
from ragdb.desktop.workers import BackgroundTask
from ragdb.infrastructure.chat.streaming import StreamingUnsupported


class ChatPage(PageShell):
    stack_compact_actions = False
    details_requested = Signal(str)
    busy_changed = Signal(bool)
    collection_switch_requested = Signal()

    def __init__(self, runtime):
        super().__init__("问答", "基于当前知识集合，边生成边呈现答案与依据。")
        self.runtime = runtime
        self.collection_id = self.session_id = None
        self.generation = 0
        self._task = None
        self._token = None
        self._cancel = Event()
        self._pending_context = None
        self._stage = ""
        self._buffer = ""
        self._bubble = None
        self._started = 0
        self.new = QPushButton("新会话")
        self.new.clicked.connect(self.new_session)
        self.actions.addWidget(self.new)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("会话"))
        self.sessions = QComboBox()
        self.sessions.setMinimumWidth(180)
        self.sessions.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.sessions.setAccessibleName("选择历史会话")
        self.sessions.currentIndexChanged.connect(self.select_session)
        bar.addWidget(self.sessions, 1)
        self.manage_sessions = QPushButton("管理会话")
        self.manage_sessions.setEnabled(False)
        self.manage_sessions.clicked.connect(self.manage_conversations)
        bar.addWidget(self.manage_sessions)
        layout.addLayout(bar)
        self.transcript = ConversationView()
        layout.addWidget(self.transcript, 1)
        self.latest = QPushButton("回到最新回答 ↓")
        self.latest.hide()
        self.latest.clicked.connect(self.transcript.jump_to_latest)
        self.transcript.following_changed.connect(lambda following: self.latest.setVisible(not following))
        self.actions.insertWidget(0, self.latest)
        composer = QFrame()
        composer.setProperty("card", True)
        form = QGridLayout(composer)
        form.setColumnStretch(0, 1)
        form.setVerticalSpacing(4)
        self.collection_label = QLabel("当前提问集合：未选择")
        self.collection_label.setTextFormat(Qt.TextFormat.PlainText)
        self.collection_label.setWordWrap(False)
        self.collection_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.collection_label.setStyleSheet("font-size: 14px; font-weight: 600;")
        self.switch_collection = QPushButton("选择集合")
        self.switch_collection.setAccessibleName("选择或切换当前提问集合")
        self.switch_collection.clicked.connect(self.request_collection_switch)
        form.addWidget(self.collection_label, 0, 0)
        form.addWidget(self.switch_collection, 0, 1)
        self.question = QuestionEditor()
        self.question.setPlaceholderText("向当前知识集合提问…")
        self.question.returnPressed.connect(self.ask)
        form.addWidget(self.question, 1, 0)
        self.feedback = QLabel("Enter 发送 · Shift+Enter 换行")
        self.feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.feedback.setWordWrap(True)
        self.feedback.setProperty("muted", True)
        form.addWidget(self.feedback, 2, 0, 1, 2)
        self.ask_button = QPushButton("发送")
        self.ask_button.setProperty("primary", True)
        self.ask_button.clicked.connect(self.send_or_stop)
        form.addWidget(self.ask_button, 1, 1)
        layout.addWidget(composer)
        self.set_content(content)
        self._timer = QTimer(self)
        self._timer.setInterval(75)
        self._timer.timeout.connect(self._flush)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        short = self.height() < 535
        self.subtitle.setVisible(not short)
        # Keep two lines available while reserving room for the response and
        # navigation even on short landscape displays.
        self.question.setFixedHeight(max(58 if short else 80, self.question.fontMetrics().height() * 2 + 18))

    @property
    def busy(self):
        return self._task is not None

    @property
    def _task_in_flight(self):
        return self.busy

    def set_collection(self, collection_id, name, generation):
        if self.busy:
            self._pending_context = (collection_id, name, generation)
            self.cancel()
            return
        changed = collection_id != self.collection_id
        self.collection_id, self.generation = collection_id, generation
        label = f"当前提问集合：{name}" if collection_id is not None else "当前提问集合：未选择"
        self.collection_label.setText(label)
        self.collection_label.setToolTip(f"<qt>{escape(label)}</qt>")
        self.switch_collection.setText("切换集合" if collection_id is not None else "选择集合")
        self.manage_sessions.setEnabled(collection_id is not None)
        if changed:
            if collection_id is None:
                self.feedback.setText("请先选择知识集合")
            elif self.session_id is None:
                self.feedback.setText("Enter 发送 · Shift+Enter 换行")
            else:
                self.feedback.setText("后续问题仅检索当前所选集合")
        self.refresh_sessions()

    def request_collection_switch(self):
        if not self.busy:
            self.collection_switch_requested.emit()

    def refresh_sessions(self):
        # Include the active conversation even when it is archived in a different
        # collection or outside the recent list. An absent ID must not be reused.
        try:
            repository = self.runtime.conversations
            sessions = list(repository.list_for_collection(self.collection_id)) if self.collection_id else []
            if self.session_id and not any(item.id == self.session_id for item in sessions):
                current = repository.get(self.session_id)
                if current is not None:
                    sessions.append(current)
                else:
                    self.session_id = None
                    self._clear_conversation_display()
                    self.feedback.setText("原会话已删除，可开始新会话")
        except Exception:
            # Never leave another collection's choices in the selector. A failed
            # read alone does not prove that an ongoing conversation was deleted.
            self.feedback.setText("读取会话失败，请刷新集合后重试")
            with QSignalBlocker(self.sessions):
                self.sessions.clear()
                self.sessions.addItem("新会话", None)
                if self.session_id:
                    self.sessions.addItem("当前会话（列表暂不可用）", self.session_id)
                    self.sessions.setCurrentIndex(1)
            return
        with QSignalBlocker(self.sessions):
            self.sessions.clear()
            self.sessions.addItem("新会话", None)
            for session in sessions:
                title = session.title or str(session.id)
                if session.collection_id != self.collection_id:
                    title = f"跨集合继续 · {title}"
                self.sessions.addItem(title, session.id)
                if session.id == self.session_id:
                    self.sessions.setCurrentIndex(self.sessions.count() - 1)
                    if session.collection_id != self.collection_id:
                        self.sessions.setItemData(
                            self.sessions.currentIndex(), "仅检索当前集合，历史保存在创建会话时的集合中。",
                            Qt.ItemDataRole.ToolTipRole,
                        )

    def _add_bubble(self, role, text=""):
        bubble = self.transcript.add_message(role, text)
        bubble.citations_requested.connect(self.details_requested)
        return bubble

    def select_session(self, _index):
        if self.busy:
            return
        target = self.sessions.currentData()
        history = []
        if target:
            try:
                repository = self.runtime.conversations
                for message in repository.list_messages(target):
                    citations = repository.list_citations(message.id) if message.role.value == "assistant" else ()
                    history.append((message, citations))
                if not history and repository.get(target) is None:
                    self.refresh_sessions()
                    self.feedback.setText("所选会话已删除，请选择其他会话")
                    return
            except Exception:
                with QSignalBlocker(self.sessions):
                    previous = next((i for i in range(self.sessions.count())
                                     if self.sessions.itemData(i) == self.session_id), 0)
                    self.sessions.setCurrentIndex(previous)
                self.feedback.setText("读取会话失败，请重新选择或刷新集合")
                return
        self.session_id = target
        self._clear_conversation_display()
        for message, citations in history:
            bubble = self._add_bubble(message.role.value, message.content)
            if citations:
                bubble.set_citations(citations)
        self.feedback.setText("Enter 发送 · Shift+Enter 换行")

    def new_session(self):
        if self.busy:
            return
        self.session_id = None
        with QSignalBlocker(self.sessions):
            self.sessions.setCurrentIndex(0)
        self._clear_conversation_display()
        self.question.setFocus()

    def _clear_conversation_display(self):
        self.transcript.clear()
        self._bubble = None
        self._buffer = ""
        self.details_requested.emit("")

    def manage_conversations(self):
        if self.busy or self.collection_id is None:
            return
        dialog = ConversationManagerDialog(
            self.runtime.conversations, self.collection_id, self.session_id, self,
        )
        dialog.conversations_deleted.connect(self._conversations_deleted)
        dialog.exec()
        dialog.deleteLater()

    def _conversations_deleted(self, collection_id, session_ids):
        if collection_id != self.collection_id or self.busy:
            return
        if self.session_id in session_ids:
            self.generation += 1
            self.new_session()
            self.feedback.setText("当前会话已删除，可开始新会话")
        self.refresh_sessions()

    def send_or_stop(self):
        self.cancel() if self.busy else self.ask()

    def cancel(self):
        if self.busy:
            self._cancel.set()
            self._stage = "已请求停止，等待当前操作结束"
            self.ask_button.setEnabled(False)
            self._flush()

    def ask(self):
        if self.busy:
            return
        question = self.question.toPlainText().strip()
        if not self.collection_id:
            self.feedback.setText("请先选择知识集合")
            return
        if not question:
            self.feedback.setText("请输入问题后发送")
            self.question.setFocus()
            return
        self.question.clear()
        self._add_bubble("user", question)
        bubble = self._add_bubble("assistant")
        context = (self.collection_id, self.session_id, self.generation)
        bubble.retry.clicked.connect(lambda: self._retry(question, bubble, context, True))
        bubble.fallback.clicked.connect(lambda: self._retry(question, bubble, context, False))
        self._start(question, bubble, context, True)

    def _retry(self, question, bubble, context, stream):
        if (self.busy or self.collection_id is None or context[1] != self.session_id
                or bubble not in self.transcript.messages):
            return
        # A retry is a new attempt using the collection currently shown above
        # the composer. Switching collections must not leave a dead retry button.
        self._start(question, bubble, (self.collection_id, self.session_id, self.generation), stream)

    def _start(self, question, bubble, context, stream):
        self._cancel.clear()
        self._bubble = bubble
        self._buffer = ""
        self._stage = "正在准备检索"
        self._started = monotonic()
        self._token = uuid4()
        token = self._token
        collection_id, session_id, _ = context
        bubble.set_content("")
        bubble.retry.hide()
        bubble.fallback.hide()
        self.transcript.jump_to_latest()
        def run():
            service = self.runtime.answer_service()
            try:
                return service.ask(
                    collection_id, question, session_id, title=question[:60], stream=stream,
                    on_event=lambda kind, value: task.signals.progress.emit(token, kind, value),
                    should_cancel=self._cancel.is_set,
                )
            except StreamingUnsupported:
                task.signals.progress.emit(token, "unsupported", True)
                raise
            finally:
                if hasattr(service, "close"):
                    service.close()
        task = BackgroundTask(token, run)
        self._task = task
        task.signals.progress.connect(self._progress)
        task.signals.succeeded.connect(self._succeeded)
        task.signals.failed.connect(self._failed)
        task.signals.finished.connect(self._finished)
        self.sessions.setEnabled(False)
        self.manage_sessions.setEnabled(False)
        self.switch_collection.setEnabled(False)
        self.new.setEnabled(False)
        self.question.setEnabled(False)
        self.ask_button.setText("停止生成")
        self.ask_button.setEnabled(True)
        self.busy_changed.emit(True)
        self._timer.start()
        self._flush()
        QThreadPool.globalInstance().start(task)

    @Slot(object, str, object)
    def _progress(self, token, kind, value):
        if token != self._token:
            return
        if kind == "delta":
            self._buffer += value
        elif kind == "stage" and not self._cancel.is_set():
            self._stage = value
        elif kind == "unsupported":
            self._bubble.fallback.show()

    def _flush(self):
        if self._bubble is None:
            return
        if self._bubble.content != self._buffer:
            self._bubble.set_content(self._buffer)
        elapsed = int(monotonic() - self._started)
        self._bubble.state.setText(f"{self._stage} · {elapsed} 秒")

    @Slot(object, object)
    def _succeeded(self, token, answer):
        if token != self._token:
            return
        self._timer.stop()
        self.session_id = answer.conversation.id
        self._buffer = answer.content
        self._stage = "已完成"
        self._bubble.set_citations(answer.citations)
        self._flush()
        self.feedback.setText("回答已保存，可继续提问")
        for bubble in self.transcript.messages:
            bubble.retry.hide()
            bubble.fallback.hide()
        self.refresh_sessions()

    @Slot(object, str)
    def _failed(self, token, error):
        if token != self._token:
            return
        self._timer.stop()
        self._stage = "已停止 · 未保存" if self._cancel.is_set() else "生成失败 · 未保存"
        self._flush()
        self._bubble.state.setText(self._bubble.state.text() + "\n" + error)
        self._bubble.retry.show()
        self.feedback.setText("可在回答下重试，或输入新的问题")
        if self.session_id:
            self.refresh_sessions()

    @Slot(object)
    def _finished(self, token):
        if token != self._token:
            return
        self._timer.stop()
        self._task = None
        self._token = None
        self.sessions.setEnabled(True)
        self.manage_sessions.setEnabled(self.collection_id is not None)
        self.switch_collection.setEnabled(True)
        self.new.setEnabled(True)
        self.question.setEnabled(True)
        self.ask_button.setEnabled(True)
        self.ask_button.setText("发送")
        self.busy_changed.emit(False)
        if self._pending_context:
            context, self._pending_context = self._pending_context, None
            self.set_collection(*context)
        self.question.setFocus()

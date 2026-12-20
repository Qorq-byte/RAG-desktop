"""Reusable visual components for the desktop workbench."""

from html import escape
import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class StatCard(QFrame):
    def __init__(self, label: str, value: str = "—") -> None:
        super().__init__()
        self.setProperty("card", True)
        layout = QVBoxLayout(self)
        caption = QLabel(label)
        caption.setProperty("muted", True)
        self.value = QLabel(value)
        self.value.setStyleSheet("font-size: 26px; font-weight: 650;")
        layout.addWidget(caption)
        layout.addWidget(self.value)


class StatusBadge(QLabel):
    def __init__(self, text: str, status: str = "success") -> None:
        super().__init__(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty("status", status)


class _PreviewLine(QLabel):
    """Elide to the real viewport and emphasize a literal match, escaping all input."""

    def __init__(self, text: str, query: str = ""):
        super().__init__()
        self._text = " ".join(text.split())
        self._match = re.compile(re.escape(query), re.IGNORECASE) if query else None
        self.setTextFormat(Qt.TextFormat.RichText if query else Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._render()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._render()

    def _render(self):
        metrics = self.fontMetrics()
        text = self._text
        match = self._match.search(text) if self._match else None
        if match and metrics.horizontalAdvance(text[:match.start()]) > self.width() // 3:
            prefix = metrics.elidedText(text[:match.start()], Qt.TextElideMode.ElideLeft, self.width() // 3)
            text = prefix + text[match.start():]
        text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, self.width())
        if self._match:
            match = self._match.search(text)
            text = (escape(text[:match.start()]) + "<b>" + escape(match.group()) + "</b>"
                    + escape(text[match.end():])) if match else escape(text)
        self.setText(text)


class ResultCard(QFrame):
    """Compact evidence preview used by search results."""

    def __init__(self, title: str, snippet: str, metadata: str = "", *, query: str = "") -> None:
        super().__init__()
        self.setProperty("resultCard", True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(5)
        heading = _PreviewLine(title)
        heading.setProperty("resultTitle", True)
        body = _PreviewLine(snippet, query)
        layout.addWidget(heading)
        layout.addWidget(body)
        if metadata:
            meta = _PreviewLine(metadata)
            meta.setProperty("muted", True)
            layout.addWidget(meta)


class EmptyState(QWidget):
    action_requested = Signal()

    def __init__(self, title: str, description: str, action: str | None = None) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        heading = QLabel(title)
        heading.setStyleSheet("font-size: 17px; font-weight: 600;")
        detail = QLabel(description)
        detail.setProperty("muted", True)
        detail.setWordWrap(True)
        layout.addStretch()
        layout.addWidget(heading)
        layout.addWidget(detail)
        if action:
            button = QPushButton(action)
            button.setProperty("primary", True)
            button.clicked.connect(self.action_requested)
            layout.addWidget(button)
        layout.addStretch()


class PageShell(QWidget):
    stack_compact_actions = True

    def __init__(self, title: str, description: str = "") -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        self._root_layout = layout
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(14)
        header = QHBoxLayout()
        self._header_layout = header
        labels = QVBoxLayout()
        self._header_labels = labels
        heading = QLabel(title)
        heading.setProperty("pageTitle", True)
        labels.addWidget(heading)
        if description:
            subtitle = QLabel(description)
            subtitle.setProperty("muted", True)
            subtitle.setWordWrap(True)
            self.subtitle = subtitle
            labels.addWidget(subtitle)
        header.addLayout(labels, 1)
        self.action_bar = QWidget()
        self.action_bar.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.action_bar.setProperty("wetPaintEnabled", True)
        self.actions = QHBoxLayout(self.action_bar)
        self.actions.setContentsMargins(0, 0, 0, 0)
        header.addWidget(self.action_bar)
        self._compact_actions = False
        layout.addLayout(header)
        self.states = QStackedWidget()
        layout.addWidget(self.states, 1)

    def set_compact(self, compact: bool) -> None:
        margin = 12 if compact else 24
        self._root_layout.setContentsMargins(margin, 12 if compact else 20, margin, margin)
        self._root_layout.setSpacing(10 if compact else 14)
        self.setMinimumWidth(0)
        stack = compact and self.stack_compact_actions
        if stack != self._compact_actions:
            if stack:
                self._header_layout.removeWidget(self.action_bar)
                self._header_labels.addWidget(self.action_bar)
                self.actions.setSpacing(6)
            else:
                self._header_labels.removeWidget(self.action_bar)
                self._header_layout.addWidget(self.action_bar)
                self.actions.setSpacing(-1)
            self._compact_actions = stack

    def set_content(self, widget: QWidget) -> None:
        self.states.addWidget(widget)
        self.states.setCurrentWidget(widget)

    def show_message(self, title: str, description: str) -> None:
        state = EmptyState(title, description)
        self.states.addWidget(state)
        self.states.setCurrentWidget(state)


class DetailPanel(QWidget):
    closed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("detailPanel")
        self.setMinimumWidth(280)
        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        self.title = QLabel("详情")
        self.title.setStyleSheet("font-weight: 650;")
        self.close_button = QPushButton("×")
        self.close_button.setMinimumWidth(32)
        self.close_button.setStyleSheet("padding: 4px 8px;")
        self.close_button.setToolTip("关闭详情面板")
        self.close_button.setAccessibleName("关闭详情面板")
        self.close_button.clicked.connect(self.hide)
        self.close_button.clicked.connect(self.closed)
        header.addWidget(self.title)
        header.addStretch()
        header.addWidget(self.close_button)
        layout.addLayout(header)
        self.content = QTextBrowser()
        self.content.setFrameShape(QFrame.Shape.NoFrame)
        layout.addWidget(self.content)

    def show_text(self, text: str, title: str = "详情", query: str = "") -> None:
        self.title.setText(title)
        self.content.setPlainText(text)
        marks = []
        if query:
            cursor = self.content.document().find(query)
            # Limit markup on unusually long code snippets or one-character queries.
            while not cursor.isNull() and len(marks) < 100:
                mark = QTextEdit.ExtraSelection()
                mark.cursor = cursor
                mark.format.setBackground(self.palette().color(QPalette.ColorRole.Highlight))
                mark.format.setForeground(self.palette().color(QPalette.ColorRole.HighlightedText))
                marks.append(mark)
                cursor = self.content.document().find(query, cursor)
        self.content.setExtraSelections(marks)

"""Reusable visual components for the desktop workbench."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QTextBrowser,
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
        self.setProperty("status", status)


class ResultCard(QFrame):
    """Compact evidence preview used by search results."""

    def __init__(self, title: str, snippet: str, metadata: str = "") -> None:
        super().__init__()
        self.setProperty("resultCard", True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(5)
        heading = QLabel(title)
        heading.setProperty("resultTitle", True)
        body = QLabel(snippet)
        body.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(body)
        if metadata:
            meta = QLabel(metadata)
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
            labels.addWidget(subtitle)
        header.addLayout(labels)
        header.addStretch()
        self.action_bar = QWidget()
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
        if compact != self._compact_actions:
            if compact:
                self._header_layout.removeWidget(self.action_bar)
                self._header_labels.addWidget(self.action_bar)
                self.actions.setSpacing(6)
            else:
                self._header_labels.removeWidget(self.action_bar)
                self._header_layout.addWidget(self.action_bar)
            self._compact_actions = compact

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
        self.setMinimumWidth(300)
        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        self.title = QLabel("详情")
        self.title.setStyleSheet("font-weight: 650;")
        self.close_button = QPushButton("×")
        self.close_button.setFixedWidth(32)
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

    def show_text(self, text: str, title: str = "详情") -> None:
        self.title.setText(title)
        self.content.setPlainText(text)
        self.show()

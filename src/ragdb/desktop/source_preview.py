"""Read-only preview of the same generation and text that retrieval can use."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout

from ragdb.presentation import format_source_position


class SourcePreview(QDialog):
    PAGE_SIZE = 20

    def __init__(self, parent, runtime, source) -> None:
        super().__init__(parent)
        self.runtime = runtime
        self.source = source
        self.offset = 0
        self.setWindowTitle(f"索引原文 · {source.title}")
        self.resize(min(750, parent.window().width() - 56), min(650, parent.window().height() - 64))
        layout = QVBoxLayout(self)
        self.caption = QLabel()
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        self.caption.setWordWrap(True)
        layout.addWidget(self.caption)
        self.content = QPlainTextEdit()
        self.content.setReadOnly(True)
        self.content.setAccessibleName("当前索引的原文片段和位置")
        layout.addWidget(self.content, 1)
        bar = QHBoxLayout()
        self.previous = QPushButton("上一组")
        self.next = QPushButton("下一组")
        self.previous.clicked.connect(lambda: self._show(self.offset - self.PAGE_SIZE))
        self.next.clicked.connect(lambda: self._show(self.offset + self.PAGE_SIZE))
        bar.addWidget(self.previous)
        bar.addWidget(self.next)
        bar.addStretch()
        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.accept)
        bar.addWidget(close_button)
        layout.addLayout(bar)
        self._show(0)

    def _show(self, offset: int) -> None:
        source = self.source
        self.previous.setEnabled(False)
        self.next.setEnabled(False)
        try:
            chunks = self.runtime.source_preview(source, offset=offset, limit=self.PAGE_SIZE + 1)
        except Exception as error:
            self.caption.setText("原文暂时不可用")
            self.content.setPlainText(str(error))
            return
        self.offset = offset
        self.previous.setEnabled(offset > 0)
        self.next.setEnabled(len(chunks) > self.PAGE_SIZE)
        visible = chunks[:self.PAGE_SIZE]
        self.caption.setText(
            f"索引版本 {source.current_generation}   ·   片段 {offset + 1} – {offset + len(visible)}"
            if visible else "暂无可检索的原文片段"
        )
        lines = [source.uri]
        if source.error_message:
            lines.extend(("", f"最近一次导入提示：{source.error_message}"))
        if source.metadata.get("tags"):
            lines.append("标签：" + "、".join(map(str, source.metadata["tags"])))
        for number, chunk in enumerate(visible, offset + 1):
            location = format_source_position(chunk.position)
            lines.extend(("", f"〔片段 {number}〕 {location}".rstrip(), chunk.text))
        self.content.setPlainText("\n".join(lines))

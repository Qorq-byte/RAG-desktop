"""Optional import metadata and retrieval filters for the desktop workbench."""

import re

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QVBoxLayout

from ragdb.application.metadata import build_ingestion_metadata, build_search_filters


def edit_metadata(parent, current, *, for_search=False):
    dialog = QDialog(parent)
    dialog.setWindowTitle("检索筛选" if for_search else "本次导入元数据")
    layout = QVBoxLayout(dialog)
    form = QFormLayout()
    layout.addLayout(form)
    fields = {}
    labels = {"tags": "标签", "course": "课程", "author": "作者"}
    labels.update({"date_from": "起始日期", "date_to": "结束日期"} if for_search else {"date": "资料日期"})
    for key, label in labels.items():
        value = ", ".join(current.get(key, [])) if key == "tags" else current.get(key, "")
        field = QLineEdit(value)
        field.setObjectName(key)
        if key == "tags":
            field.setPlaceholderText("多个标签用逗号分隔")
        elif key.startswith("date"):
            field.setPlaceholderText("YYYY-MM-DD")
        fields[key] = field
        form.addRow(label, field)

    feedback = QLabel()
    feedback.setWordWrap(True)
    layout.addWidget(feedback)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
                               | QDialogButtonBox.StandardButton.Reset)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText("应用" if for_search else "保存")
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
    buttons.button(QDialogButtonBox.StandardButton.Reset).setText("清空")
    layout.addWidget(buttons)

    values = None

    def use_values():
        nonlocal values
        inputs = {key: field.text().strip() or None for key, field in fields.items()}
        tags = tuple(part.strip() for part in re.split(r"[,，、]", inputs.pop("tags") or "") if part.strip())
        try:
            if for_search:
                values = build_search_filters(tags=tags, **inputs)
            else:
                inputs["source_date"] = inputs.pop("date")
                values = build_ingestion_metadata(tags=tags, **inputs)
        except ValueError as error:
            feedback.setText(str(error))
        else:
            dialog.accept()

    def clear():
        for field in fields.values():
            field.clear()
        feedback.clear()

    buttons.accepted.connect(use_values)
    buttons.rejected.connect(dialog.reject)
    buttons.button(QDialogButtonBox.StandardButton.Reset).clicked.connect(clear)
    dialog.exec()
    return values

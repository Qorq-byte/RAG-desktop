"""Readable import status shared by collection feedback and task history."""

from ragdb.application.ingestion import DirectoryIngestionResult
from ragdb.domain.enums import SourceStatus, SourceType, TaskItemStatus


TASK_LABELS = {
    "pending": "等待处理", "running": "处理中", "completed": "已完成",
    "partial": "部分失败", "failed": "失败", "cancelled": "已取消",
}
IMPORT_LABELS = {
    "file": "文件导入", "files": "多文件导入", "directory": "目录导入", "text": "文本导入",
    "reindex": "重新索引",
    "web": "网页导入", "repository": "GitHub 仓库导入",
}


def source_type_label(source) -> str:
    if source.metadata.get("repository_url"):
        return "GitHub"
    return {
        SourceType.PDF: "PDF", SourceType.MARKDOWN: "Markdown", SourceType.TEXT: "文本",
        SourceType.WORD: "Word", SourceType.POWERPOINT: "幻灯片", SourceType.CODE: "代码",
        SourceType.WEB: "网页", SourceType.GITHUB_REPOSITORY: "GitHub", SourceType.MANUAL_TEXT: "手动文本",
    }[source.source_type]


def source_status_label(source) -> str:
    if source.status == SourceStatus.READY and source.error_message:
        return "沿用旧版"
    return {
        SourceStatus.PENDING: "等待中", SourceStatus.PROCESSING: "处理中", SourceStatus.READY: "已索引",
        SourceStatus.OCR_REQUIRED: "需要 OCR", SourceStatus.FAILED: "失败", SourceStatus.DELETED: "已删除",
    }[source.status]


def format_counts(counts) -> str:
    return " / ".join(f"{label} {counts.get(field, 0)}" for field, label in (
        ("succeeded", "新增"), ("updated", "更新"), ("skipped", "跳过"), ("failed", "失败"),
    ))


def import_feedback(result) -> tuple[str, str]:
    if isinstance(result, DirectoryIngestionResult):
        items = result.items
    elif isinstance(result, list):
        items = result
    else:
        items = (result,)
    counts = {
        field: sum(item.status == status for item in items)
        for field, status in (
            ("succeeded", TaskItemStatus.CREATED), ("updated", TaskItemStatus.UPDATED),
            ("skipped", TaskItemStatus.SKIPPED), ("failed", TaskItemStatus.FAILED),
        )
    }
    if not items:
        return "未发现可导入资料", "warning"
    if counts["failed"]:
        label, severity = ("导入失败", "failure") if counts["failed"] == len(items) else ("部分导入失败", "warning")
    elif counts["skipped"] == len(items):
        label, severity = "已跳过（内容未变化或超出限制）", "warning"
    else:
        label, severity = "导入完成", "success"
    summary = f"{label}：{format_counts(counts)}"
    pending = sum(item.cleanup_pending for item in items)
    if pending:
        summary += f" · {pending} 项旧向量待清理，重新导入可重试"
        if severity == "success":
            severity = "warning"
    return summary, severity

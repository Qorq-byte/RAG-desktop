"""Persist one task per import action, sharing progress with nested item imports."""

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
import logging
from typing import Generic, TypeVar

from ragdb.domain.enums import TaskItemStatus, TaskStatus
from ragdb.domain.errors import RagdbError, StorageError
from ragdb.domain.models import Collection, IngestionTask, OperationLog, utc_now
from ragdb.domain.ports import TaskRepository


T = TypeVar("T")
COUNTERS = {
    TaskItemStatus.CREATED: "succeeded",
    TaskItemStatus.UPDATED: "updated",
    TaskItemStatus.SKIPPED: "skipped",
    TaskItemStatus.FAILED: "failed",
}


class ImportCancelled(RagdbError):
    """A cooperative stop before publishing the current item."""


@dataclass(frozen=True, slots=True)
class ImportProgress:
    """Live UI snapshot. Filenames and errors never enter operation logs."""

    task: IngestionTask
    current: str
    total: int | None
    stage: str
    error: str | None = None


@dataclass
class _ImportState:
    task: IngestionTask
    kind: str
    on_progress: Callable[[ImportProgress], None] | None = None
    should_cancel: Callable[[], bool] | None = None
    current: str = ""
    total: int | None = None
    cancelled: bool = False
    last_error: Exception | None = None


@dataclass(frozen=True)
class RecordedImport(Generic[T]):
    result: T
    task: IngestionTask


class ImportRecorder:
    def __init__(self, tasks: TaskRepository, logs=None) -> None:
        self.tasks = tasks
        self.logs = logs
        # Runtime services share this recorder; concurrent workers do not share a task.
        self._active: ContextVar[_ImportState | None] = ContextVar("import_task", default=None)

    def run(
        self, collection: Collection, kind: str, operation: Callable[[], T], *, item: bool = False,
        on_progress: Callable[[ImportProgress], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> RecordedImport[T]:
        state = self._active.get()
        owner = state is None or state.task.collection_id != collection.id
        if owner:
            state = _ImportState(self.tasks.create(IngestionTask(
                collection_id=collection.id, status=TaskStatus.RUNNING,
            )), kind, on_progress, should_cancel)
        token = self._active.set(state)
        try:
            try:
                if owner:
                    self._log(state, "import_started")
                    self.progress("准备导入")
                self.check_cancel()
                result = operation()
                if item:
                    self._count(state, result.status)
                    self.progress("处理完成", error=result.message if result.status == TaskItemStatus.FAILED else None)
            except (ImportCancelled, KeyboardInterrupt):
                state.cancelled = True
                raise
            except Exception as error:
                # A nested item and its enclosing batch see the same exception.
                if item or state.last_error is not error:
                    self._count(state, TaskItemStatus.FAILED)
                    state.last_error = error
                    self.progress("处理失败", error=str(error))
                raise
            finally:
                if owner:
                    task = state.task
                    status = TaskStatus.COMPLETED
                    if state.cancelled:
                        status = TaskStatus.CANCELLED
                    elif task.failed:
                        status = TaskStatus.PARTIAL if task.succeeded + task.updated + task.skipped else TaskStatus.FAILED
                    state.task = self.tasks.update(task.model_copy(update={
                        "status": status, "finished_at": utc_now(),
                    }))
                    self.progress("已取消" if state.cancelled else "导入结束")
                    self._log(state, "import_finished")
            return RecordedImport(result, state.task)
        finally:
            self._active.reset(token)

    def check_cancel(self) -> None:
        state = self._active.get()
        if state and state.should_cancel and state.should_cancel():
            raise ImportCancelled("导入已取消，已完成的资料已保留。")

    def progress(
        self, stage: str, *, current: str | None = None, total: int | None = None,
        error: str | None = None,
    ) -> None:
        state = self._active.get()
        if state is None or state.on_progress is None:
            return
        if current is not None:
            state.current = current
        if total is not None:
            state.total = total
        try:
            state.on_progress(ImportProgress(state.task, state.current, state.total, stage, error))
        except Exception:
            # A detached view cannot turn a committed item into a failed task.
            logging.getLogger(__name__).warning("导入进度接收端不可用，任务 %s", state.task.id)
            state.on_progress = None

    def _count(self, state: _ImportState, status: TaskItemStatus) -> None:
        field = COUNTERS[status]
        state.task = self.tasks.update(state.task.model_copy(update={
            field: getattr(state.task, field) + 1,
        }))

    def _log(self, state: _ImportState, action: str) -> None:
        if self.logs is None:
            return
        task = state.task
        details = {
            "task_id": str(task.id), "kind": state.kind, "status": task.status.value,
            "succeeded": task.succeeded, "updated": task.updated,
            "skipped": task.skipped, "failed": task.failed,
        }
        # Exception messages can contain credentials, document text or signed URLs.
        if state.last_error is not None:
            details["error_type"] = type(state.last_error).__name__
        try:
            self.logs.record(OperationLog(collection_id=task.collection_id, action=action, details=details))
        except Exception as error:
            raise StorageError("任务状态已保存，但操作日志写入失败，请在“最近任务”查看处理结果。") from error


def recorded_item(kind: str):
    def decorate(method):
        @wraps(method)
        def wrapped(self, collection, *args, **kwargs):
            return self.import_recorder.run(
                collection, kind, lambda: method(self, collection, *args, **kwargs), item=True,
            ).result
        return wrapped
    return decorate

"""Import records must survive reopening the database, including failed attempts."""

from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from ragdb.config import AppSettings
from ragdb.domain.enums import TaskStatus
from ragdb.domain.errors import DocumentParseError
from ragdb.domain.models import Collection
from ragdb.infrastructure.database import SQLiteDatabase, SQLiteTaskRepository
from ragdb.runtime import ApplicationRuntime


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    database = SQLiteDatabase(tmp_path / "records.sqlite3")
    database.initialize()
    runtime = ApplicationRuntime(AppSettings(storage={"data_dir": tmp_path}), database)
    # Exercise real parsing, SQL and runtime wiring without downloading a model.
    monkeypatch.setattr(runtime, "_embedding_context", lambda: (runtime.settings.embedding, None, None))
    monkeypatch.setattr("ragdb.runtime.create_embedding_provider", lambda _: None)
    collection = runtime.collections.create(Collection(name="任务记录测试"))
    return runtime, collection


@pytest.mark.parametrize("kind", ["file", "text", "web"])
def test_single_import_persists_task_and_logs(runtime, tmp_path, kind):
    app, collection = runtime
    service = app.ingestion_service()
    path = tmp_path / "note.txt"
    path.write_text("这是一段用于检查导入记录的资料。", encoding="utf-8")
    calls = {
        "file": lambda: service.ingest_file(collection, path),
        "text": lambda: service.ingest_text(collection, "这是一段手动输入的资料。"),
        "web": lambda: service.ingest_web_page(collection, "https://example.test", "网页", "网页中的资料正文。"),
    }
    calls[kind]()
    tasks = SQLiteTaskRepository(SQLiteDatabase(app.database.path)).list_for_collection(collection.id)
    assert len(tasks) == 1
    assert tasks[0].status == TaskStatus.COMPLETED
    assert tasks[0].succeeded == 1
    assert tasks[0].finished_at is not None
    logs = app.operation_logs.list_recent(collection.id)
    assert {log.action for log in logs} == {"import_started", "import_finished"}
    assert all(log.details["task_id"] == str(tasks[0].id) for log in logs)


def test_failed_file_attempt_has_finished_record(runtime, tmp_path):
    app, collection = runtime
    with pytest.raises(DocumentParseError):
        app.ingestion_service().ingest_file(collection, tmp_path / "missing.txt")
    tasks = app.tasks.list_for_collection(collection.id)
    assert len(tasks) == 1
    assert tasks[0].status == TaskStatus.FAILED
    assert tasks[0].failed == 1
    assert tasks[0].finished_at is not None
    assert app.operation_logs.list_recent(collection.id)[0].details["status"] == "failed"


def test_directory_records_one_task_and_live_counts(runtime, tmp_path):
    app, collection = runtime
    folder = tmp_path / "资料"
    folder.mkdir()
    (folder / "a.txt").write_text("资料一", encoding="utf-8")
    (folder / "b.txt").write_text("资料二", encoding="utf-8")
    snapshots = []
    result = app.ingestion_service().ingest_directory(
        collection, folder, on_item=lambda _: snapshots.append(app.tasks.list_for_collection(collection.id))
    )
    assert [len(snapshot) for snapshot in snapshots] == [1, 1]
    assert [snapshot[0].succeeded for snapshot in snapshots] == [1, 2]
    assert all(snapshot[0].status == TaskStatus.RUNNING for snapshot in snapshots)
    assert app.tasks.list_for_collection(collection.id) == [result.task]
    assert result.task.status == TaskStatus.COMPLETED
    assert result.task.succeeded == 2
    assert len(app.operation_logs.list_recent(collection.id)) == 2


def test_directory_cancel_persists_exact_progress_then_resumes(runtime, tmp_path):
    from ragdb.application.import_tracking import ImportCancelled

    app, collection = runtime
    folder = tmp_path / "选择目录"
    folder.mkdir()
    for name in ("a.txt", "b.txt", "c.txt"):
        (folder / name).write_text(f"{name} 目录取消测试", encoding="utf-8")
    progress = []
    with pytest.raises(ImportCancelled, match="取消"):
        app.run_import(
            collection, "directory", lambda: app.ingestion_service().ingest_directory(collection, folder),
            on_progress=progress.append,
            should_cancel=lambda: any(event.task.succeeded == 1 for event in progress),
        )
    task, = app.tasks.list_for_collection(collection.id)
    assert task.status == TaskStatus.CANCELLED and task.finished_at
    assert task.succeeded == 1 and task.failed == 0
    assert any(event.current == "a.txt" and event.total == 3 for event in progress)
    assert progress[-1].task == task
    assert app.operation_logs.list_recent(collection.id)[0].details["status"] == "cancelled"
    result = app.ingestion_service().ingest_directory(collection, folder)
    assert result.task.status == TaskStatus.COMPLETED
    assert result.task.skipped == 1 and result.task.succeeded == 2


def test_reindex_cli_reports_failure_and_rebuilds_other_files(runtime, tmp_path, monkeypatch):
    from typer.testing import CliRunner
    from ragdb import cli

    app, collection = runtime
    service = app.ingestion_service()
    for name in ("ok%20file.txt", "missing.txt"):
        path = tmp_path / name
        path.write_text(name, encoding="utf-8")
        service.ingest_file(collection, path)
    (tmp_path / "missing.txt").unlink()
    monkeypatch.setattr(cli, "_application_runtime", lambda _: app)
    result = CliRunner().invoke(cli.app, ["reindex", "--collection", collection.name])
    assert result.exit_code != 0
    assert "重建失败" in result.output and "已更新" in result.output
    records = {s.metadata["filename"]: s for s in service.source_repository.list_for_collection(collection.id)}
    assert records["ok%20file.txt"].current_generation == 2
    assert records["missing.txt"].current_generation == 1
    record = app.operation_logs.list_recent(collection.id)[0]
    assert record.action == "collection_reindexed" and record.details["failed"] == 1


def test_repeat_import_records_updated_and_skipped(runtime, tmp_path):
    app, collection = runtime
    path = tmp_path / "repeat.txt"
    path.write_text("第一版内容", encoding="utf-8")
    service = app.ingestion_service()
    service.ingest_file(collection, path)
    service.ingest_file(collection, path)
    path.write_text("第二版内容", encoding="utf-8")
    service.ingest_file(collection, path)
    tasks = app.tasks.list_for_collection(collection.id)
    assert [(task.succeeded, task.updated, task.skipped) for task in tasks] == [(0, 1, 0), (0, 0, 1), (1, 0, 0)]


def test_directory_partial_failure_and_desktop_wrapper_share_one_task(runtime, tmp_path):
    app, collection = runtime
    folder = tmp_path / "partial"
    folder.mkdir()
    (folder / "good.txt").write_text("可导入的内容", encoding="utf-8")
    (folder / "broken.pdf").write_bytes(b"not a PDF")
    result = app.run_import(collection, "directory", lambda: app.ingestion_service().ingest_directory(collection, folder))
    assert app.tasks.list_for_collection(collection.id) == [result.task]
    assert result.task.status == TaskStatus.PARTIAL
    assert (result.task.succeeded, result.task.failed) == (1, 1)
    assert len(app.operation_logs.list_recent(collection.id)) == 2


@pytest.mark.parametrize("kind", ["web", "repository", "initialization"])
def test_failure_before_parsing_is_recorded_without_sensitive_error(runtime, monkeypatch, kind):
    app, collection = runtime
    secret = "sk-private-do-not-log"
    def fail(*args):
        raise RuntimeError(f"remote failed: {secret}")
    if kind == "web":
        monkeypatch.setattr("ragdb.runtime.WebCrawler", lambda _: SimpleNamespace(crawl=fail, close=lambda: None))
        def operation():
            return app.ingest_web(collection, "https://example.test")
    elif kind == "repository":
        monkeypatch.setattr("ragdb.runtime.PublicGitHubImporter", lambda *args: SimpleNamespace(clone_and_list=fail))
        def operation():
            return app.ingest_repository(collection, "https://github.com/example/repo")
    else:
        monkeypatch.setattr(app, "ingestion_service", fail)
        def operation():
            return app.run_import(collection, "text", lambda: app.ingestion_service())
    with pytest.raises(RuntimeError, match=secret):
        operation()
    tasks = app.tasks.list_for_collection(collection.id)
    assert len(tasks) == 1
    assert tasks[0].status == TaskStatus.FAILED
    assert tasks[0].failed == 1
    logs = app.operation_logs.list_recent(collection.id)
    assert len(logs) == 2
    assert secret not in repr(logs)
    assert logs[0].details["error_type"] == "RuntimeError"


@pytest.mark.parametrize("kind", ["web", "repository"])
def test_remote_batch_creates_one_task(runtime, tmp_path, monkeypatch, kind):
    app, collection = runtime
    metadata = {"tags": ["远程资料"], "date": "2026-01-01"}
    if kind == "web":
        pages = [SimpleNamespace(url=f"https://example.test/{i}", title=f"页面 {i}", text=f"网页正文 {i}") for i in range(2)]
        monkeypatch.setattr("ragdb.runtime.WebCrawler", lambda _: SimpleNamespace(crawl=lambda _: pages, close=lambda: None))
        results = app.ingest_web(collection, "https://example.test", metadata)
    else:
        files = []
        for i in range(2):
            path = tmp_path / f"file{i}.txt"
            path.write_text(f"文件正文 {i}", encoding="utf-8")
            files.append(SimpleNamespace(path=path, repository_url="https://github.com/example/repo", relative_path=path.name))
        monkeypatch.setattr("ragdb.runtime.PublicGitHubImporter", lambda *args: SimpleNamespace(clone_and_list=lambda _: (tmp_path, files)))
        results = app.ingest_repository(collection, "https://github.com/example/repo", metadata)
    assert len(results) == 2
    assert all(all(result.source.metadata[key] == value for key, value in metadata.items()) for result in results)
    tasks = app.tasks.list_for_collection(collection.id)
    assert len(tasks) == 1
    assert tasks[0].succeeded == 2
    assert tasks[0].status == TaskStatus.COMPLETED
    assert app.operation_logs.list_recent(collection.id)[0].details["kind"] == kind


def test_repository_files_keep_their_identity_across_fresh_clones(runtime, tmp_path, monkeypatch):
    from ragdb.domain.enums import TaskItemStatus
    from ragdb.infrastructure.github.importer import RepositoryFile

    app, collection = runtime
    url = "https://github.com/example/repo"
    clones = []

    def clone(repository):
        root = tmp_path / f"clone-{len(clones)}"
        clones.append(root)
        root.mkdir()
        path = root / "说明 100%.md"
        path.write_text("第一版" if len(clones) < 3 else "第二版", encoding="utf-8")
        return root, [RepositoryFile(path, path.name, repository)]

    monkeypatch.setattr("ragdb.runtime.PublicGitHubImporter",
                        lambda *args: SimpleNamespace(clone_and_list=clone))
    first, = app.ingest_repository(collection, url)
    second, = app.ingest_repository(collection, url)
    updated, = app.ingest_repository(collection, url)
    assert first.source.id == second.source.id == updated.source.id
    assert first.source.uri.startswith(url + "/blob/HEAD/") and "%20" in first.source.uri
    assert first.source.uri.endswith("%25.md")
    assert second.status == TaskItemStatus.SKIPPED
    assert updated.status == TaskItemStatus.UPDATED and updated.source.current_generation == 2
    assert len(app.source_service().list_for_collection(collection)) == 1
    assert all((root / "说明 100%.md").exists() for root in clones)


def test_watch_events_ignore_hidden_and_unrelated_files_and_recover(runtime, tmp_path, capsys):
    from ragdb.cli import _sync_watch_event

    app, collection = runtime
    service = app.ingestion_service()
    folder = tmp_path / "watch"
    folder.mkdir()
    for path in [folder / ".hidden.txt", folder / "temp.tmp", tmp_path / "outside.txt",
                 folder / "node_modules" / "a.js", folder / "broken.pdf"]:
        path.parent.mkdir(exist_ok=True)
        path.write_text("not a document", encoding="utf-8")
        _sync_watch_event(service, collection, folder, path, "upsert")
    assert "继续监听" in capsys.readouterr().err
    assert len(app.tasks.list_for_collection(collection.id)) == 1
    current = folder / "更新.txt"
    current.write_text("原文", encoding="utf-8")
    service.ingest_file(collection, current, {"course": "笔记"})
    current.write_text("更新正文", encoding="utf-8")
    _sync_watch_event(service, collection, folder, current, "upsert")
    source = service.source_repository.get_by_uri(collection.id, current.as_uri())
    assert source.current_generation == 2 and source.metadata["course"] == "笔记"
    current.unlink()
    _sync_watch_event(service, collection, folder, current, "delete")
    assert service.source_repository.get_by_uri(collection.id, current.as_uri()) is None


def test_unexpected_batch_failure_finishes_task_and_next_import_is_independent(runtime, tmp_path):
    app, collection = runtime
    folder = tmp_path / "unexpected"
    folder.mkdir()
    (folder / "good.txt").write_text("已入库资料", encoding="utf-8")
    def failed_callback(_):
        raise RuntimeError("callback failed")
    with pytest.raises(RuntimeError, match="callback failed"):
        app.ingestion_service().ingest_directory(collection, folder, on_item=failed_callback)
    first = app.tasks.list_for_collection(collection.id)[0]
    assert first.status == TaskStatus.PARTIAL
    assert first.finished_at is not None
    app.ingestion_service().ingest_text(collection, "另一次独立导入")
    tasks = app.tasks.list_for_collection(collection.id)
    assert len(tasks) == 2
    assert tasks[0].status == TaskStatus.COMPLETED
    assert tasks[0].succeeded == 1


def test_concurrent_imports_do_not_share_task(runtime):
    app, collection = runtime
    barrier = Barrier(2)
    def execute(index):
        def operation():
            barrier.wait(timeout=10)
            return app.ingestion_service().ingest_text(collection, f"并发资料 {index}")
        return app.run_import(collection, "text", operation)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(execute, range(2)))
    tasks = app.tasks.list_for_collection(collection.id)
    assert len(tasks) == 2
    assert all(task.status == TaskStatus.COMPLETED and task.succeeded == 1 for task in tasks)

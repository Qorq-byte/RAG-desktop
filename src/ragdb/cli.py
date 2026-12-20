"""Command-line entry point for ragdb."""

from enum import IntEnum
from pathlib import Path
import time
from typing import Annotated
from uuid import UUID

import typer

from ragdb import __version__
from ragdb.application.collections import CollectionService
from ragdb.application.ingestion import (
    IGNORED_DIRECTORIES, IngestionResult, LocalIngestionService, source_type_for_path,
)
from ragdb.application.metadata import build_ingestion_metadata, build_search_filters
from ragdb.application.sources import SourceService
from ragdb.application.search import SearchService
from ragdb.application.generation import GenerationService, NO_EVIDENCE_ARTIFACT
from ragdb.application.evidence import EvidencePolicy
from ragdb.application.resources import managed_adapter
from ragdb.backup_cli import app as backup_app
from ragdb.evaluation_cli import app as evaluation_app
from ragdb.config import AppSettings, load_settings
from ragdb.auth import AuthError, AuthService, account_settings
from ragdb.diagnostics import DiagnosticStatus, configuration_error, has_failures, run_diagnostics
from ragdb.domain.errors import ConflictError, NotFoundError, RagdbError, StorageError
from ragdb.infrastructure.database import (
    SQLiteCollectionRepository,
    SQLiteConversationRepository,
    SQLiteArtifactRepository,
    SQLiteDatabase,
    SQLiteOperationLogRepository,
    SQLiteTaskRepository,
)
from ragdb.domain.models import OperationLog
from ragdb.domain.enums import ArtifactType, MessageRole, TaskItemStatus
from ragdb.logging import close_file_handlers, configure_logging
from ragdb.infrastructure.parsers._common import source_path
from ragdb.infrastructure.watcher import DebouncedPathEvents, start_observer
from ragdb.infrastructure.chat import create_chat_model
from ragdb.runtime import ApplicationRuntime
from ragdb.presentation import format_citation, format_source_position


class ExitCode(IntEnum):
    SUCCESS = 0
    DOCTOR_FAILED = 1
    USAGE_ERROR = 2
    NOT_FOUND = 4
    CONFLICT = 5
    STORAGE_ERROR = 6


app = typer.Typer(
    name="ragdb",
    help="RAG 个人知识库命令行工具。",
    no_args_is_help=True,
)
collection_app = typer.Typer(help="创建和管理知识集合。", no_args_is_help=True)
ingest_app = typer.Typer(help="导入本地资料或文本。", no_args_is_help=True)
watch_app = typer.Typer(help="监听目录并同步索引。", no_args_is_help=True)
source_app = typer.Typer(help="查看和管理资料来源。", no_args_is_help=True)
task_app = typer.Typer(help="查看批量导入任务。", no_args_is_help=True)
log_app = typer.Typer(help="查看操作日志。", no_args_is_help=True)
chat_app = typer.Typer(help="基于集合资料进行多轮问答。", no_args_is_help=True)
chat_session_app = typer.Typer(help="管理持久化问答会话。", no_args_is_help=True)
generate_app = typer.Typer(help="生成有来源依据的学习内容。", no_args_is_help=True)
artifact_app = typer.Typer(help="管理已生成的学习产物。", no_args_is_help=True)
index_app = typer.Typer(help="盘点和维护旧向量索引。", no_args_is_help=True)
auth_app = typer.Typer(help="邮箱注册、登录和退出。", no_args_is_help=True)

app.add_typer(collection_app, name="collection")
app.add_typer(ingest_app, name="ingest")
app.add_typer(watch_app, name="watch")
app.add_typer(source_app, name="source")
app.add_typer(task_app, name="task")
app.add_typer(log_app, name="log")
app.add_typer(chat_app, name="chat")
chat_app.add_typer(chat_session_app, name="session")
app.add_typer(generate_app, name="generate")
app.add_typer(artifact_app, name="artifact")
app.add_typer(index_app, name="index")
app.add_typer(auth_app, name="auth")
app.add_typer(backup_app, name="backup")
app.add_typer(evaluation_app, name="evaluate")


def _index_maintenance_service(ctx: typer.Context):
    from ragdb.application.index_maintenance import IndexMaintenanceService

    # Maintenance preview must not initialize storage, credentials or model clients.
    settings = ctx.find_root().obj["settings"]
    database = SQLiteDatabase(settings.storage.data_dir / settings.storage.sqlite_filename)
    return IndexMaintenanceService(database, settings.storage.data_dir / settings.storage.chroma_directory)


@index_app.command("list-stale")
def index_list_stale(ctx: typer.Context) -> None:
    """只读预览旧索引及需人工核查的对象，不执行清理。"""
    try:
        inventory = _index_maintenance_service(ctx).preview()
    except RagdbError as error:
        _exit_for_error(error)
    except Exception:
        _exit_for_error(StorageError("读取索引清单失败，请检查配置和存储目录。"))
    typer.echo(f"活动命名空间：{inventory.active_namespace}")
    typer.echo(f"预览标识：{inventory.preview_id}")
    typer.echo("向量条数不是可释放的磁盘字节数。")
    states = {"active": "活动索引（保护）", "stale": "可清理旧索引", "unknown": "需人工核查（保护）"}
    for item in inventory.items:
        typer.echo(f"[{states[item.state]}] {item.name}")
        typer.echo(f"  集合：{item.collection_name or '-'}；命名空间：{item.namespace or '-'}；向量：{item.vector_count}")
        typer.echo(f"  {item.reason}")
    if not inventory.candidates:
        typer.echo("没有可清理的旧索引。")


@index_app.command("clean-stale")
def index_clean_stale(
    ctx: typer.Context,
    preview_id: Annotated[str, typer.Option("--preview-id", help="list-stale 输出的预览标识。")],
    confirm: Annotated[bool, typer.Option("--confirm", help="确认永久清理该预览中的旧索引，旧模型需重建才能再次使用。")] = False,
) -> None:
    """清理已确认的精确旧索引清单；当前活动索引始终保护。"""
    if not confirm:
        typer.echo("请先查看 index list-stale 的目标；清理后旧模型需重建。确认后提供 --confirm。", err=True)
        raise typer.Exit(ExitCode.USAGE_ERROR)
    try:
        result = _index_maintenance_service(ctx).clean(preview_id)
    except RagdbError as error:
        _exit_for_error(error)
    except Exception:
        _exit_for_error(StorageError("清理操作失败，请重新预览核对结果后重试。"))
    typer.echo(f"已清理 {len(result.deleted)} 项；未清理 {len(result.remaining)} 项。")
    for name in result.deleted:
        typer.echo(f"已清理：{name}")
    for name in result.remaining:
        typer.echo(f"未清理：{name}")
    if result.audit_warning:
        typer.echo(result.audit_warning, err=True)
    if result.error:
        typer.echo(result.error, err=True)
    if result.error or result.audit_warning:
        raise typer.Exit(ExitCode.STORAGE_ERROR)


def _collection_service(ctx: typer.Context) -> CollectionService:
    return _application_runtime(ctx).collection_service()


def _runtime(ctx: typer.Context):
    runtime = _application_runtime(ctx)
    return runtime.settings, runtime.database


def _application_runtime(ctx: typer.Context) -> ApplicationRuntime:
    root = ctx.find_root()
    existing = root.obj.get("application_runtime")
    if existing is not None:
        return existing
    settings = root.obj["settings"]
    sensitive_values = []
    if settings.embedding.cloud_api_key is not None:
        sensitive_values.append(settings.embedding.cloud_api_key.get_secret_value())
    if settings.chat.cloud_api_key is not None:
        sensitive_values.append(settings.chat.cloud_api_key.get_secret_value())
    try:
        configure_logging(settings.log_level, settings.storage.data_dir / "logs" / "ragdb.log", sensitive_values)
        root.call_on_close(close_file_handlers)
        database = SQLiteDatabase(settings.storage.data_dir / settings.storage.sqlite_filename)
        database.initialize()
        runtime = ApplicationRuntime(settings, database, root.obj["config_path"])
    except RagdbError as error:
        _exit_for_error(error)
    except Exception:
        _exit_for_error(StorageError("打开知识库失败，请检查数据目录权限、数据库版本和系统凭据库。"))
    root.obj["application_runtime"] = runtime
    root.call_on_close(runtime.close)
    return runtime


def _record_operation(
    ctx: typer.Context, action: str, *, collection_id: UUID | None = None,
    source_id: UUID | None = None, details: dict[str, object] | None = None,
) -> None:
    _, database = _runtime(ctx)
    SQLiteOperationLogRepository(database).record(
        OperationLog(collection_id=collection_id, source_id=source_id, action=action, details=details or {})
    )


def _local_ingestion_service(ctx: typer.Context) -> tuple[LocalIngestionService, SQLiteCollectionRepository]:
    runtime = _application_runtime(ctx)
    return runtime.ingestion_service(), runtime.collections


def _source_service(ctx: typer.Context) -> tuple[SourceService, SQLiteCollectionRepository]:
    runtime = _application_runtime(ctx)
    return runtime.source_service(), runtime.collections


def _search_service(ctx: typer.Context) -> tuple[SearchService, SQLiteCollectionRepository]:
    runtime = _application_runtime(ctx)
    return runtime.search_service(), runtime.collections


def _require_collection(repository: SQLiteCollectionRepository, name: str):
    from ragdb.domain.errors import CollectionNotFoundError

    collection = repository.get_by_name(name)
    if collection is None:
        raise CollectionNotFoundError(name)
    return collection


def _print_ingestion_result(result: IngestionResult) -> None:
    labels = {
        "created": "已导入",
        "updated": "已更新",
        "skipped": "已跳过",
        "failed": "导入失败",
    }
    typer.echo(f"{labels[result.status.value]}：{result.uri}")
    if result.source is not None:
        typer.echo(f"资料 ID：{result.source.id}")
    if result.chunk_count:
        typer.echo(f"文本切片：{result.chunk_count}")
    if result.message:
        typer.echo(f"说明：{result.message}")


def _exit_for_error(error: RagdbError) -> None:
    typer.echo(str(error), err=True)
    if isinstance(error, NotFoundError):
        code = ExitCode.NOT_FOUND
    elif isinstance(error, ConflictError):
        code = ExitCode.CONFLICT
    elif isinstance(error, StorageError):
        code = ExitCode.STORAGE_ERROR
    else:
        code = ExitCode.USAGE_ERROR
    raise typer.Exit(code=code)


@app.callback()
def main(
    ctx: typer.Context,
    config: Annotated[
        Path,
        typer.Option("--config", help="TOML 配置文件路径。"),
    ] = Path("config.toml"),
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="输出详细日志。"),
    ] = False,
) -> None:
    """管理个人知识库。"""

    ctx.ensure_object(dict)
    ctx.obj.update(config_path=config, verbose=verbose)
    if ctx.invoked_subcommand in ("auth", "version", "doctor", "evaluate"):
        return
    _require_verified_account(ctx, _cli_settings(config))


def _cli_settings(path: Path) -> AppSettings:
    try:
        return load_settings(config_path=path)
    except Exception as error:
        typer.echo(configuration_error(error), err=True)
        raise typer.Exit(ExitCode.USAGE_ERROR) from error


def _require_verified_account(ctx: typer.Context, settings):
    try:
        auth = AuthService(settings.auth)
        try:
            session = auth.restore()
        finally:
            auth.close()
        scoped = account_settings(settings, session.user_id)
        ctx.find_root().obj.update(session=session, settings=scoped)
        return scoped
    except AuthError as error:
        typer.echo(f"登录要求：{error}", err=True)
        raise typer.Exit(ExitCode.USAGE_ERROR) from error


def _auth_service(ctx: typer.Context) -> AuthService:
    settings = _cli_settings(ctx.find_root().obj["config_path"])
    return AuthService(settings.auth)


@auth_app.command("register")
def auth_register(ctx: typer.Context, email: str) -> None:
    """先发送邮箱验证码，验证后再设置密码。"""
    try:
        auth = _auth_service(ctx)
        try:
            auth.request_email_code(email)
        finally:
            auth.close()
    except AuthError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(ExitCode.USAGE_ERROR) from error
    typer.echo(f"如邮箱可注册，验证码邮件已发送。请执行 ragdb auth verify {email}。")


@auth_app.command("verify")
def auth_verify(ctx: typer.Context, email: str) -> None:
    """验证邮箱，然后设置密码完成注册。"""
    code = typer.prompt("邮箱验证码", hide_input=True)
    try:
        auth = _auth_service(ctx)
        try:
            pending = auth.verify_email_code(email, code)
            typer.echo("邮箱验证成功。现在设置密码。")
            password = typer.prompt("密码（至少 8 位）", hide_input=True, confirmation_prompt=True)
            auth.set_registration_password(pending, password)
        finally:
            auth.close()
    except AuthError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(ExitCode.USAGE_ERROR) from error
    typer.echo("密码设置成功。请使用 ragdb auth login 登录。")


@auth_app.command("resend")
def auth_resend(ctx: typer.Context, email: str) -> None:
    """重发注册邮箱验证码。"""
    try:
        auth = _auth_service(ctx)
        try:
            auth.request_email_code(email)
        finally:
            auth.close()
    except AuthError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(ExitCode.USAGE_ERROR) from error
    typer.echo("验证码邮件已发送。请使用最新邮件中的验证码。")


@auth_app.command("login")
def auth_login(ctx: typer.Context, email: str) -> None:
    """登录已完成邮箱确认的账号。"""
    password = typer.prompt("密码", hide_input=True)
    try:
        auth = _auth_service(ctx)
        try:
            session = auth.sign_in(email, password)
        finally:
            auth.close()
    except AuthError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(ExitCode.USAGE_ERROR) from error
    typer.echo(f"已登录：{session.email}")


@auth_app.command("logout")
def auth_logout(ctx: typer.Context) -> None:
    """清除本机登录凭据。"""
    try:
        auth = _auth_service(ctx)
        try:
            auth.sign_out()
        finally:
            auth.close()
    except AuthError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(ExitCode.USAGE_ERROR) from error
    typer.echo("已退出登录。")


@auth_app.command("status")
def auth_status(ctx: typer.Context) -> None:
    """在线验证当前本机登录状态。"""
    try:
        auth = _auth_service(ctx)
        try:
            session = auth.restore()
        finally:
            auth.close()
    except AuthError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(ExitCode.USAGE_ERROR) from error
    typer.echo(f"已登录：{session.email}")


@app.command()
def version() -> None:
    """显示当前版本。"""

    typer.echo(__version__)


@app.command("init")
def init_project(ctx: typer.Context) -> None:
    """初始化本地知识库数据目录。"""
    root = ctx.find_root()
    settings = root.obj["settings"]
    was_initialized = settings.storage.data_dir.exists()
    _, database = _runtime(ctx)
    (settings.storage.data_dir / settings.storage.chroma_directory).mkdir(parents=True, exist_ok=True)
    _record_operation(ctx, "initialize", details={"data_dir": str(settings.storage.data_dir)})
    state = "已存在" if was_initialized else "已创建"
    typer.echo(f"知识库已初始化：{settings.storage.data_dir}（{state}）")
    typer.echo(f"SQLite：{database.path}")


@collection_app.command("create")
def collection_create(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="集合名称。")],
    description: Annotated[
        str | None,
        typer.Option("--description", "-d", help="集合说明。"),
    ] = None,
) -> None:
    """创建知识集合。"""

    try:
        collection = _collection_service(ctx).create(name, description)
    except RagdbError as error:
        _exit_for_error(error)
    typer.echo(f"已创建知识集合：{collection.name}")
    typer.echo(f"ID：{collection.id}")
    _record_operation(ctx, "collection_created", collection_id=collection.id, details={"name": collection.name})


@collection_app.command("list")
def collection_list(ctx: typer.Context) -> None:
    """列出知识集合。"""

    try:
        collections = _collection_service(ctx).list_all()
    except RagdbError as error:
        _exit_for_error(error)
    if not collections:
        typer.echo("暂无知识集合。")
        return
    typer.echo("名称\tID\t说明")
    for collection in collections:
        typer.echo(
            f"{collection.name}\t{collection.id}\t{collection.description or '-'}"
        )


@collection_app.command("info")
def collection_info(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="集合名称。")],
) -> None:
    """查看集合详情。"""

    try:
        collection = _collection_service(ctx).get_by_name(name)
    except RagdbError as error:
        _exit_for_error(error)
    typer.echo(f"名称：{collection.name}")
    typer.echo(f"ID：{collection.id}")
    typer.echo(f"说明：{collection.description or '-'}")
    typer.echo(f"创建时间：{collection.created_at.isoformat()}")
    typer.echo(f"更新时间：{collection.updated_at.isoformat()}")


@collection_app.command("delete")
def collection_delete(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="集合名称。")],
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="跳过删除确认。"),
    ] = False,
) -> None:
    """删除知识集合。"""

    try:
        service = _collection_service(ctx)
        collection = service.get_by_name(name)
        if not yes and not typer.confirm(
            f"确认删除知识集合“{collection.name}”及其全部索引？"
        ):
            typer.echo("已取消。")
            return
        service.delete_by_name(name)
    except RagdbError as error:
        _exit_for_error(error)
    typer.echo(f"已删除知识集合：{collection.name}")
    _record_operation(ctx, "collection_deleted", details={"name": collection.name, "collection_id": str(collection.id)})


@ingest_app.command("file")
def ingest_file(
    ctx: typer.Context,
    path: Annotated[Path, typer.Argument(help="文件路径。")],
    collection: Annotated[str, typer.Option("--collection", "-c")],
    tag: Annotated[list[str], typer.Option("--tag", help="资料标签，可重复指定。")] = [],
    course: Annotated[str | None, typer.Option("--course", help="所属课程。")] = None,
    author: Annotated[str | None, typer.Option("--author", help="资料作者。")] = None,
    source_date: Annotated[str | None, typer.Option("--date", help="资料日期（YYYY-MM-DD）。")] = None,
) -> None:
    """导入单个文件。"""

    try:
        service, collections = _local_ingestion_service(ctx)
        result = service.ingest_file(_require_collection(collections, collection), path, build_ingestion_metadata(tags=tuple(tag), course=course, author=author, source_date=source_date))
    except RagdbError as error:
        _exit_for_error(error)
    _print_ingestion_result(result)
    if result.source is not None:
        _record_operation(ctx, "source_ingested", collection_id=result.source.collection_id, source_id=result.source.id, details={"status": result.status.value})


@ingest_app.command("directory")
def ingest_directory(
    ctx: typer.Context,
    path: Annotated[Path, typer.Argument(help="目录路径。")],
    collection: Annotated[str, typer.Option("--collection", "-c")],
    tag: Annotated[list[str], typer.Option("--tag", help="资料标签，可重复指定。")] = [],
    course: Annotated[str | None, typer.Option("--course", help="所属课程。")] = None,
    author: Annotated[str | None, typer.Option("--author", help="资料作者。")] = None,
    source_date: Annotated[str | None, typer.Option("--date", help="资料日期（YYYY-MM-DD）。")] = None,
) -> None:
    """导入目录。"""

    try:
        service, collections = _local_ingestion_service(ctx)
        completed = 0
        total = 0

        def track_total(event) -> None:
            nonlocal total
            total = event.total or 0

        def report_progress(item: IngestionResult) -> None:
            nonlocal completed
            completed += 1
            _print_ingestion_result(item)
            typer.echo(f"进度：{completed}/{total}")
        result = service.ingest_directory(
            _require_collection(collections, collection), path,
            build_ingestion_metadata(tags=tuple(tag), course=course, author=author, source_date=source_date),
            on_item=report_progress, on_progress=track_total,
        )
    except RagdbError as error:
        _exit_for_error(error)
    typer.echo(
        f"任务完成：新增 {result.task.succeeded}，更新 {result.task.updated}，"
        f"跳过 {result.task.skipped}，失败 {result.task.failed}"
    )
    _record_operation(ctx, "directory_ingested", collection_id=result.task.collection_id, details={"task_id": str(result.task.id)})


@ingest_app.command("text")
def ingest_text(
    ctx: typer.Context,
    text: Annotated[str, typer.Argument(help="要导入的文本。")],
    collection: Annotated[str, typer.Option("--collection", "-c")],
    title: Annotated[str, typer.Option("--title", "-t", help="资料标题。")] = "手动文本",
    tag: Annotated[list[str], typer.Option("--tag", help="资料标签，可重复指定。")] = [],
    course: Annotated[str | None, typer.Option("--course", help="所属课程。")] = None,
    author: Annotated[str | None, typer.Option("--author", help="资料作者。")] = None,
    source_date: Annotated[str | None, typer.Option("--date", help="资料日期（YYYY-MM-DD）。")] = None,
) -> None:
    """导入手动输入的文本。"""

    try:
        service, collections = _local_ingestion_service(ctx)
        result = service.ingest_text(
            _require_collection(collections, collection), text, title,
            build_ingestion_metadata(tags=tuple(tag), course=course, author=author, source_date=source_date),
        )
    except RagdbError as error:
        _exit_for_error(error)
    _print_ingestion_result(result)
    if result.source is not None:
        _record_operation(ctx, "source_ingested", collection_id=result.source.collection_id, source_id=result.source.id, details={"status": result.status.value})


@app.command()
def crawl(
    ctx: typer.Context,
    url: Annotated[str, typer.Argument(help="起始网页 URL。")],
    collection: Annotated[str, typer.Option("--collection", "-c")],
) -> None:
    """抓取网页并导入集合。"""

    try:
        runtime = _application_runtime(ctx)
        target = _require_collection(runtime.collections, collection)
        _print_remote_results(runtime.ingest_web(target, url), "抓取完成", "页面")
    except RagdbError as error:
        _exit_for_error(error)


@app.command("repo")
def import_repository(
    ctx: typer.Context,
    url: Annotated[str, typer.Argument(help="公开 GitHub 仓库 URL。")],
    collection: Annotated[str, typer.Option("--collection", "-c")],
) -> None:
    """导入公开 GitHub 仓库。"""

    try:
        runtime = _application_runtime(ctx)
        target = _require_collection(runtime.collections, collection)
        _print_remote_results(runtime.ingest_repository(target, url), "仓库导入完成", "文件")
    except RagdbError as error:
        _exit_for_error(error)


def _print_remote_results(results, label: str, unit: str) -> None:
    for item in results:
        _print_ingestion_result(item)
    failed = sum(item.status == TaskItemStatus.FAILED for item in results)
    typer.echo(f"{label}：已处理 {len(results)} 个{unit}，失败 {failed} 个。")
    if failed:
        raise typer.Exit(ExitCode.STORAGE_ERROR)


def _sync_watch_event(service, target, root: Path, path: Path, operation: str) -> None:
    if not path.is_relative_to(root) or source_type_for_path(path) is None:
        return
    if any(part.startswith(".") or part in IGNORED_DIRECTORIES for part in path.relative_to(root).parts):
        return
    try:
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            return
        if operation == "upsert" and path.is_file():
            existing = service.source_repository.get_by_uri(target.id, path.as_uri())
            _print_ingestion_result(service.ingest_file(target, path, existing.metadata if existing else None))
        elif operation == "delete" and not path.exists():
            source = service.source_repository.get_by_uri(target.id, path.as_uri())
            if source is not None:
                SourceService(service.source_repository, service.vector_store,
                              operation_gate=service.operation_gate).delete(source.id)
                typer.echo(f"已删除资料：{path}")
    except (OSError, RagdbError) as error:
        typer.echo(f"同步失败，继续监听：{path.name} · {error}", err=True)


@watch_app.command("start")
def watch_start(
    ctx: typer.Context,
    path: Annotated[Path, typer.Argument(help="监听目录。")],
    collection: Annotated[str, typer.Option("--collection", "-c")],
) -> None:
    """启动目录监听。"""

    try:
        service, collections = _local_ingestion_service(ctx)
        target = _require_collection(collections, collection)
        if not path.is_dir():
            raise typer.BadParameter("监听目录不存在")
        path = path.resolve()
        events = DebouncedPathEvents(0.5, time.monotonic)
        observer = start_observer(path, events)
        typer.echo(f"正在监听：{path.resolve()}（按 Ctrl+C 停止）")
        try:
            while True:
                for event_path, operation in events.ready():
                    _sync_watch_event(service, target, path, event_path, operation)
                time.sleep(0.2)
        except KeyboardInterrupt:
            typer.echo("已停止监听。")
        finally:
            observer.stop()
            observer.join()
    except RagdbError as error:
        _exit_for_error(error)


@watch_app.command("status")
def watch_status() -> None:
    """查看目录监听状态。"""

    typer.echo("前台监听仅在运行 `ragdb watch start` 的终端中生效。")


@watch_app.command("stop")
def watch_stop() -> None:
    """停止目录监听。"""

    typer.echo("请在运行 `ragdb watch start` 的终端按 Ctrl+C 停止监听。")


@app.command()
def search(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="检索内容。")],
    collection: Annotated[str, typer.Option("--collection", "-c")],
    source_type: Annotated[str | None, typer.Option("--source-type", help="按资料类型筛选。")] = None,
    source_id: Annotated[UUID | None, typer.Option("--source-id", help="按资料 ID 筛选。")] = None,
    tag: Annotated[list[str], typer.Option("--tag", help="按标签筛选，所有标签必须匹配。")] = [],
    course: Annotated[str | None, typer.Option("--course", help="按课程筛选。")] = None,
    author: Annotated[str | None, typer.Option("--author", help="按作者筛选。")] = None,
    date_from: Annotated[str | None, typer.Option("--date-from", help="起始日期（YYYY-MM-DD）。")] = None,
    date_to: Annotated[str | None, typer.Option("--date-to", help="结束日期（YYYY-MM-DD）。")] = None,
) -> None:
    """在指定集合中执行混合检索。"""
    try:
        service, collections = _search_service(ctx)
        filters = build_search_filters(tags=tuple(tag), course=course, author=author, date_from=date_from, date_to=date_to)
        if source_type:
            filters["source_type"] = source_type
        if source_id:
            filters["source_id"] = str(source_id)
        hits = service.search(_require_collection(collections, collection).id, query, filters)
    except (RagdbError, ValueError) as error:
        _exit_for_error(error)
    if not hits:
        typer.echo("未找到匹配资料。")
        return
    for hit in hits:
        typer.echo(f"[{hit.rank}] {hit.source_title} ({', '.join(hit.routes)})")
        typer.echo(hit.text)
        typer.echo(f"出处：{hit.source_uri}")
        location = format_source_position(hit.position)
        if location:
            typer.echo(f"位置：{location}")
        scores = hit.scores
        score_parts = [
            f"语义={scores.semantic:.4f}" if scores.semantic is not None else None,
            f"关键词={scores.keyword:.4f}" if scores.keyword is not None else None,
            f"融合={scores.fusion:.4f}" if scores.fusion is not None else None,
            f"重排序={scores.rerank:.4f}" if scores.rerank is not None else None,
        ]
        typer.echo(f"评分：{', '.join(part for part in score_parts if part)}")


@chat_app.command("ask")
def chat_ask(ctx: typer.Context, question: Annotated[str, typer.Argument()], collection: Annotated[str, typer.Option("--collection", "-c")], session: Annotated[UUID | None, typer.Option("--session")] = None) -> None:
    """依据检索到的资料回答问题。"""
    try:
        runtime = _application_runtime(ctx)
        target = _require_collection(runtime.collections, collection)
        service = runtime.answer_service()
        try:
            result = service.ask(target.id, question, session)
        finally:
            service.close()
    except (RagdbError, RuntimeError, ValueError) as error:
        _exit_for_error(error)
    typer.echo(f"会话 ID：{result.conversation.id}")
    typer.echo(result.content)
    for citation in result.citations:
        typer.echo(format_citation(citation))


@chat_session_app.command("list")
def chat_session_list(ctx: typer.Context, collection: Annotated[str, typer.Option("--collection", "-c")]) -> None:
    """列出集合内的问答会话。"""
    _, database = _runtime(ctx)
    target = _require_collection(SQLiteCollectionRepository(database), collection)
    sessions = SQLiteConversationRepository(database).list_for_collection(target.id)
    for item in sessions:
        typer.echo(f"{item.id}\t{item.title or '-'}\t{item.updated_at.isoformat()}")


@chat_session_app.command("show")
def chat_session_show(ctx: typer.Context, session_id: Annotated[UUID, typer.Argument()], collection: Annotated[str, typer.Option("--collection", "-c")]) -> None:
    """显示一个会话及其消息。"""
    _, database = _runtime(ctx)
    target = _require_collection(SQLiteCollectionRepository(database), collection)
    repository = SQLiteConversationRepository(database)
    session = repository.get(session_id)
    if session is None or session.collection_id != target.id:
        _exit_for_error(NotFoundError("指定会话不存在于该知识集合"))
    for message in repository.list_messages(session_id):
        typer.echo(f"{message.role.value}：{message.content}")
        if message.role is MessageRole.ASSISTANT:
            for citation in repository.list_citations(message.id):
                typer.echo(format_citation(citation))


@chat_session_app.command("delete")
def chat_session_delete(ctx: typer.Context, session_id: Annotated[UUID, typer.Argument()], collection: Annotated[str, typer.Option("--collection", "-c")], yes: Annotated[bool, typer.Option("--yes", "-y")] = False) -> None:
    """删除一个问答会话。"""
    _, database = _runtime(ctx)
    target = _require_collection(SQLiteCollectionRepository(database), collection)
    repository = SQLiteConversationRepository(database)
    session = repository.get(session_id)
    if session is None or session.collection_id != target.id:
        _exit_for_error(NotFoundError("指定会话不存在于该知识集合"))
    if not yes and not typer.confirm("确认删除该问答会话？"):
        typer.echo("已取消。")
        return
    repository.delete(session_id)
    typer.echo("已删除问答会话。")


def _generate_artifact(ctx: typer.Context, artifact_type: ArtifactType, topic: str, collection: str, source_id: UUID | None) -> None:
    try:
        settings, database = _runtime(ctx)
        search_service, collections = _search_service(ctx)
        target = _require_collection(collections, collection)
        chat = settings.chat
        with managed_adapter(create_chat_model(chat)) as model:
            service = GenerationService(
                search_service, model, SQLiteArtifactRepository(database),
                evidence_limit=chat.evidence_limit, evidence_character_budget=chat.evidence_character_budget,
                evidence_policy=EvidencePolicy.for_embedding(chat, search_service.embedding_provider),
            )
            result = service.generate(target.id, artifact_type, topic, {"source_id": str(source_id)} if source_id else None)
    except (RagdbError, RuntimeError, ValueError) as error:
        _exit_for_error(error)
    if result is None:
        typer.echo(NO_EVIDENCE_ARTIFACT)
        return
    typer.echo(f"产物 ID：{result.id}")
    typer.echo(result.content)
    for item in SQLiteArtifactRepository(database).list_citations(result.id):
        typer.echo(format_citation(item))


def _generation_command(kind: ArtifactType):
    def command(ctx: typer.Context, topic: Annotated[str, typer.Argument()], collection: Annotated[str, typer.Option("--collection", "-c")], source_id: Annotated[UUID | None, typer.Option("--source-id")] = None) -> None:
        _generate_artifact(ctx, kind, topic, collection, source_id)
    return command


for _kind in ArtifactType:
    generate_app.command(_kind.value)(_generation_command(_kind))


@artifact_app.command("list")
def artifact_list(ctx: typer.Context, collection: Annotated[str, typer.Option("--collection", "-c")]) -> None:
    _, database = _runtime(ctx)
    target = _require_collection(SQLiteCollectionRepository(database), collection)
    for item in SQLiteArtifactRepository(database).list_for_collection(target.id):
        typer.echo(f"{item.id}\t{item.artifact_type.value}\t{item.title}\t{item.created_at.isoformat()}")


@artifact_app.command("show")
def artifact_show(ctx: typer.Context, artifact_id: Annotated[UUID, typer.Argument()], collection: Annotated[str, typer.Option("--collection", "-c")]) -> None:
    _, database = _runtime(ctx)
    target = _require_collection(SQLiteCollectionRepository(database), collection)
    repository = SQLiteArtifactRepository(database)
    item = repository.get(artifact_id)
    if item is None or item.collection_id != target.id:
        _exit_for_error(NotFoundError("学习产物不存在于该知识集合"))
    typer.echo(item.content)
    for citation in repository.list_citations(item.id):
        typer.echo(format_citation(citation))


@artifact_app.command("delete")
def artifact_delete(ctx: typer.Context, artifact_id: Annotated[UUID, typer.Argument()], collection: Annotated[str, typer.Option("--collection", "-c")], yes: Annotated[bool, typer.Option("--yes", "-y")] = False) -> None:
    _, database = _runtime(ctx)
    target = _require_collection(SQLiteCollectionRepository(database), collection)
    repository = SQLiteArtifactRepository(database)
    item = repository.get(artifact_id)
    if item is None or item.collection_id != target.id:
        _exit_for_error(NotFoundError("学习产物不存在于该知识集合"))
    if not yes and not typer.confirm("确认删除该学习产物？"):
        typer.echo("已取消。")
        return
    repository.delete(artifact_id)
    typer.echo("已删除学习产物。")


@source_app.command("list")
def source_list(
    ctx: typer.Context,
    collection: Annotated[str, typer.Option("--collection", "-c")],
) -> None:
    """列出集合中的资料。"""

    try:
        service, collections = _source_service(ctx)
        sources = service.list_for_collection(_require_collection(collections, collection))
    except RagdbError as error:
        _exit_for_error(error)
    if not sources:
        typer.echo("暂无资料。")
        return
    typer.echo("标题\t类型\t状态\t代次\tID")
    for source in sources:
        typer.echo(
            f"{source.title}\t{source.source_type.value}\t{source.status.value}\t"
            f"{source.current_generation}\t{source.id}"
        )


@source_app.command("show")
def source_show(
    ctx: typer.Context,
    source_id: Annotated[UUID, typer.Argument(help="资料 ID。")],
) -> None:
    """查看资料详情。"""

    try:
        service, _ = _source_service(ctx)
        source = service.get(source_id)
    except RagdbError as error:
        _exit_for_error(error)
    typer.echo(f"标题：{source.title}")
    typer.echo(f"ID：{source.id}")
    typer.echo(f"类型：{source.source_type.value}")
    typer.echo(f"状态：{source.status.value}")
    typer.echo(f"代次：{source.current_generation}")
    typer.echo(f"位置：{source.uri}")
    if source.error_message:
        typer.echo(f"错误：{source.error_message}")


@source_app.command("delete")
def source_delete(
    ctx: typer.Context,
    source_id: Annotated[UUID, typer.Argument(help="资料 ID。")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="跳过删除确认。")] = False,
) -> None:
    """删除资料及其索引。"""

    try:
        service, _ = _source_service(ctx)
        source = service.get(source_id)
        if not yes and not typer.confirm(f"确认删除资料“{source.title}”及其文本索引？"):
            typer.echo("已取消。")
            return
        service.delete(source_id)
    except RagdbError as error:
        _exit_for_error(error)
    typer.echo(f"已删除资料：{source.title}")
    _record_operation(ctx, "source_deleted", collection_id=source.collection_id, details={"title": source.title, "source_id": str(source.id)})


@task_app.command("list")
def task_list(
    ctx: typer.Context,
    collection: Annotated[str, typer.Option("--collection", "-c")],
    limit: Annotated[int, typer.Option("--limit", min=1, max=100)] = 20,
) -> None:
    """列出集合最近的批量导入任务。"""

    try:
        _, database = _runtime(ctx)
        target = _require_collection(SQLiteCollectionRepository(database), collection)
        tasks = SQLiteTaskRepository(database).list_for_collection(target.id, limit)
    except RagdbError as error:
        _exit_for_error(error)
    if not tasks:
        typer.echo("暂无批量导入任务。")
        return
    typer.echo("ID\t状态\t开始时间\t新增\t更新\t跳过\t失败")
    for task in tasks:
        typer.echo(
            f"{task.id}\t{task.status.value}\t{task.started_at.isoformat()}\t{task.succeeded}\t"
            f"{task.updated}\t{task.skipped}\t{task.failed}"
        )


@task_app.command("show")
def task_show(ctx: typer.Context, task_id: Annotated[UUID, typer.Argument(help="任务 ID。")]) -> None:
    """查看一个批量导入任务的统计信息。"""

    try:
        _, database = _runtime(ctx)
        task = SQLiteTaskRepository(database).get(task_id)
        if task is None:
            from ragdb.domain.errors import TaskNotFoundError
            raise TaskNotFoundError(task_id)
    except RagdbError as error:
        _exit_for_error(error)
    typer.echo(f"ID：{task.id}")
    typer.echo(f"集合 ID：{task.collection_id}")
    typer.echo(f"状态：{task.status.value}")
    typer.echo(f"开始时间：{task.started_at.isoformat()}")
    typer.echo(f"结束时间：{task.finished_at.isoformat() if task.finished_at else '-'}")
    typer.echo(f"新增：{task.succeeded}，更新：{task.updated}，跳过：{task.skipped}，失败：{task.failed}")


@log_app.command("list")
def log_list(
    ctx: typer.Context,
    collection: Annotated[str | None, typer.Option("--collection", "-c")] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=100)] = 20,
) -> None:
    """查看最新操作日志。"""

    try:
        _, database = _runtime(ctx)
        collection_id = None
        if collection is not None:
            collection_id = _require_collection(SQLiteCollectionRepository(database), collection).id
        logs = SQLiteOperationLogRepository(database).list_recent(collection_id, limit)
    except RagdbError as error:
        _exit_for_error(error)
    if not logs:
        typer.echo("暂无操作日志。")
        return
    typer.echo("时间\t操作\t集合 ID\t资料 ID\t详情")
    for entry in logs:
        typer.echo(
            f"{entry.created_at.isoformat()}\t{entry.action}\t{entry.collection_id or '-'}\t"
            f"{entry.source_id or '-'}\t{entry.details}"
        )


@app.command()
def reindex(
    ctx: typer.Context,
    collection: Annotated[str, typer.Option("--collection", "-c")],
) -> None:
    """按当前切分配置重新解析集合中的本地文件，其他来源保持原样。"""
    try:
        service, collections = _local_ingestion_service(ctx)
        target = _require_collection(collections, collection)
        processed = failed = 0
        for source in service.source_repository.list_for_collection(target.id):
            if source.uri.startswith("file://"):
                try:
                    item = service.ingest_file(target, source_path(source), source.metadata, force_reindex=True)
                    _print_ingestion_result(item)
                    processed += 1
                except (OSError, RagdbError) as error:
                    failed += 1
                    typer.echo(f"重建失败：{source.uri}；{error}", err=True)
        typer.echo(f"重建完成：已处理 {processed} 个本地资料，失败 {failed} 个。")
        _record_operation(ctx, "collection_reindexed", collection_id=target.id,
                          details={"processed": processed, "failed": failed})
        if failed:
            raise typer.Exit(ExitCode.STORAGE_ERROR)
    except RagdbError as error:
        _exit_for_error(error)


@app.command()
def doctor(
    ctx: typer.Context,
    quick: Annotated[bool, typer.Option("--quick", help="仅定位 Python 依赖，跳过耗时的实际导入。")] = False,
) -> None:
    """检查配置与运行环境。"""

    root = ctx.find_root()
    config_path = root.obj.get("config_path", Path("config.toml"))
    results = run_diagnostics(config_path, quick=True) if quick else run_diagnostics(config_path)
    for result in results:
        typer.echo(f"[{result.status.value}] {result.name}：{result.detail}")
        if result.status is not DiagnosticStatus.PASS and result.remedy:
            typer.echo(f"  建议：{result.remedy}")
    if has_failures(results):
        raise typer.Exit(code=ExitCode.DOCTOR_FAILED)

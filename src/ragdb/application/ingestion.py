"""Local file, directory, and manual-text ingestion orchestration."""

import hashlib
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from ragdb.application.operation_guard import guarded_mutation
from ragdb.application.import_tracking import ImportCancelled, ImportProgress, ImportRecorder, recorded_item
from ragdb.application.vectors import validate_vectors

from ragdb.domain.enums import SourceStatus, SourceType, TaskItemStatus
from ragdb.domain.errors import (
    DocumentParseError, IndexConfigurationChangedError, OcrRequiredError,
    RagdbError, StorageError, UnsupportedSourceError,
)
from ragdb.domain.models import Collection, Document, DocumentUnit, IngestionTask, Source, utc_now
from ragdb.domain.models import Metadata
from ragdb.domain.ports import (
    ChunkRepository,
    Chunker,
    EmbeddingProvider,
    KeywordIndex,
    SourceRepository,
    TaskRepository,
    VectorStore,
)
from ragdb.infrastructure.parsers.registry import ParserRegistry


logger = logging.getLogger(__name__)


SOURCE_TYPES_BY_EXTENSION = {
    ".pdf": SourceType.PDF,
    ".md": SourceType.MARKDOWN,
    ".markdown": SourceType.MARKDOWN,
    ".txt": SourceType.TEXT,
    ".text": SourceType.TEXT,
    ".docx": SourceType.WORD,
    ".pptx": SourceType.POWERPOINT,
}


CODE_EXTENSIONS = {
    ".c", ".cc", ".cpp", ".cs", ".css", ".go", ".h", ".hpp", ".html",
    ".java", ".js", ".jsx", ".kt", ".php", ".py", ".rb", ".rs", ".sh",
    ".sql", ".swift", ".ts", ".tsx", ".vue", ".xml", ".yaml", ".yml",
}

IGNORED_DIRECTORIES = {
    ".git", ".hg", ".svn", ".venv", "venv", "__pycache__", "node_modules",
    "vendor", "dist", "build", "target",
}


@dataclass(frozen=True, slots=True)
class IngestionResult:
    uri: str
    status: TaskItemStatus
    source: Source | None = None
    message: str | None = None
    chunk_count: int = 0
    cleanup_pending: bool = False


@dataclass(frozen=True, slots=True)
class DirectoryIngestionResult:
    task: IngestionTask
    items: tuple[IngestionResult, ...]


class LocalIngestionService:
    def __init__(
        self,
        source_repository: SourceRepository,
        chunk_repository: ChunkRepository,
        task_repository: TaskRepository,
        parser_registry: ParserRegistry,
        chunker: Chunker,
        keyword_index: KeywordIndex,
        embedding_provider: EmbeddingProvider | None = None,
        vector_store: VectorStore | None = None,
        generation_repository: object | None = None,
        max_file_size_bytes: int = 10 * 1024 * 1024,
        allow_configuration_change: bool = False,
        operation_gate: object | None = None,
        import_recorder: ImportRecorder | None = None,
        batch_size: int = 16,
    ) -> None:
        if max_file_size_bytes < 1:
            raise ValueError("max_file_size_bytes must be positive")
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        self.batch_size = batch_size
        self.source_repository = source_repository
        self.chunk_repository = chunk_repository
        self.task_repository = task_repository
        self.parser_registry = parser_registry
        self.chunker = chunker
        self.keyword_index = keyword_index
        if (embedding_provider is None) != (vector_store is None):
            raise ValueError("嵌入模型与向量库必须同时配置")
        self.embedding_provider = embedding_provider
        self.vector_store = vector_store
        self.generation_repository = generation_repository
        self.max_file_size_bytes = max_file_size_bytes
        self.allow_configuration_change = allow_configuration_change
        self.operation_gate = operation_gate
        self.import_recorder = import_recorder or ImportRecorder(task_repository)

    def _ensure_configuration_matches(self, existing: Source | None) -> None:
        if existing is None or existing.current_generation == 0 or self.allow_configuration_change or self.embedding_provider is None:
            return
        if (existing.embedding_provider, existing.embedding_model) != (self.embedding_provider.provider_name, self.embedding_provider.model_name):
            raise IndexConfigurationChangedError(existing.collection_id)

    @recorded_item("file")
    @guarded_mutation
    def ingest_file(
        self, collection: Collection, path: Path, metadata: Mapping[str, object] | None = None,
        *, force_reindex: bool = False, origin_uri: str | None = None,
    ) -> IngestionResult:
        self.import_recorder.progress("读取文件", current=path.name)
        try:
            return self._read_file(collection, path, metadata, force_reindex, origin_uri)
        except OSError as error:
            raise DocumentParseError(str(path), "无法读取文件，请检查文件是否存在、被占用或缺少权限。") from error

    def _read_file(self, collection, path, metadata, force_reindex, origin_uri):
        resolved = path.expanduser().resolve()
        if not resolved.is_file():
            raise DocumentParseError(str(path), "文件不存在或不是普通文件")
        source_type = source_type_for_path(resolved)
        if source_type is None:
            raise UnsupportedSourceError(resolved.suffix.lower() or "unknown", str(resolved))
        uri = origin_uri or resolved.as_uri()
        size = resolved.stat().st_size
        if size > self.max_file_size_bytes:
            if force_reindex:
                raise DocumentParseError(uri, f"文件超过大小限制（{self.max_file_size_bytes} 字节），保留原索引。")
            return IngestionResult(
                uri=uri,
                status=TaskItemStatus.SKIPPED,
                message=f"文件超过大小限制（{self.max_file_size_bytes} 字节）",
            )

        content_hash = hash_file(resolved)
        source_metadata = {**(metadata or {}), "filename": resolved.name, "size_bytes": size}
        return self._ingest_source(
            collection, source_type, resolved.stem, uri, content_hash, source_metadata,
            file_path=resolved, force_reindex=force_reindex,
        )

    @recorded_item("text")
    @guarded_mutation
    def ingest_text(
        self,
        collection: Collection,
        text: str,
        title: str = "手动文本", metadata: Mapping[str, object] | None = None,
        *, source_key: str | None = None,
    ) -> IngestionResult:
        self.import_recorder.progress("读取文本", current=title)
        normalized = text.strip()
        if not normalized:
            raise DocumentParseError("manual://text", "文本不能为空")
        content_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        # Pasted notes deduplicate by content. A labelled corpus may contain
        # distinct, independently filterable documents with identical text.
        if source_key is None:
            uri = f"manual://{content_hash}"
        else:
            if not source_key.strip():
                raise ValueError("文本来源标识不能为空。")
            uri = "manual://source/" + hashlib.sha256(source_key.encode("utf-8")).hexdigest()
        source_metadata = {"character_count": len(normalized), **(metadata or {})}
        return self._ingest_source(
            collection, SourceType.MANUAL_TEXT, title, uri, content_hash, source_metadata,
            parser_name="manual_text",
            parse=lambda source: Document(
                source_id=source.id,
                title=source.title,
                units=(DocumentUnit(text=normalized),),
                metadata={"format": "manual_text"},
            ),
        )

    @recorded_item("web")
    @guarded_mutation
    def ingest_web_page(self, collection: Collection, url: str, title: str, text: str, metadata: Mapping[str, object] | None = None) -> IngestionResult:
        self.import_recorder.progress("读取网页", current=title)
        normalized = text.strip()
        if not normalized:
            raise DocumentParseError(url, "网页不包含可索引正文")
        content_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        source_metadata = {"url": url, **(metadata or {})}
        return self._ingest_source(
            collection, SourceType.WEB, title, url, content_hash, source_metadata,
            parser_name="web",
            parse=lambda source: Document(source_id=source.id, title=source.title, units=(DocumentUnit(text=normalized),), metadata={"format": "web", "url": url}),
        )

    def ingest_directory(
        self, collection: Collection, path: Path, metadata: Mapping[str, object] | None = None,
        on_item: Callable[[IngestionResult], None] | None = None,
        *, on_progress: Callable[[ImportProgress], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> DirectoryIngestionResult:
        recorded = self.import_recorder.run(
            collection, "directory", lambda: self._ingest_directory(collection, path, metadata, on_item),
            on_progress=on_progress, should_cancel=should_cancel,
        )
        return DirectoryIngestionResult(recorded.task, tuple(recorded.result))

    def _ingest_directory(self, collection, path, metadata, on_item):
        resolved = path.expanduser().resolve()
        if not resolved.is_dir():
            raise DocumentParseError(str(path), "目录不存在")
        self.import_recorder.progress("扫描目录", current=resolved.name)
        files = iter_supported_files(resolved, check_cancel=self.import_recorder.check_cancel)
        return self._ingest_files(collection, files, metadata, on_item)

    def ingest_files(
        self, collection: Collection, paths: Sequence[Path], metadata: Mapping[str, object] | None = None,
        on_item: Callable[[IngestionResult], None] | None = None,
    ) -> DirectoryIngestionResult:
        recorded = self.import_recorder.run(
            collection, "files", lambda: self._ingest_files(collection, paths, metadata, on_item),
        )
        return DirectoryIngestionResult(recorded.task, tuple(recorded.result))

    @guarded_mutation
    def _ingest_files(self, collection, paths, metadata, on_item):
        self.import_recorder.progress("准备处理文件", total=len(paths))
        items: list[IngestionResult] = []
        for file_path in paths:
            self.import_recorder.check_cancel()
            try:
                item = self.ingest_file(collection, file_path, metadata)
            except ImportCancelled:
                raise
            except RagdbError as exc:
                item = IngestionResult(
                    uri=file_path.absolute().as_uri(), status=TaskItemStatus.FAILED,
                    message=str(exc),
                )
            items.append(item)
            if on_item is not None:
                on_item(item)

        return items

    def _ingest_source(
        self, collection: Collection, source_type: SourceType, title: str, uri: str,
        content_hash: str, metadata: Metadata, *, parser_name: str | None = None,
        parse: Callable[[Source], Document] | None = None,
        file_path: Path | None = None, force_reindex: bool = False,
    ) -> IngestionResult:
        lease = self.operation_gate.source(collection.id, uri) if self.operation_gate is not None else nullcontext()
        with lease:
            self.import_recorder.check_cancel()
            existing = self.source_repository.get_by_uri(collection.id, uri)
            self._ensure_configuration_matches(existing)
            unchanged = (not force_reindex and existing is not None and existing.status == SourceStatus.READY
                    and existing.current_generation > 0 and existing.content_hash == content_hash
                    and existing.metadata == metadata)
            if unchanged:
                chunk_ids = self._indexed_ids(existing)
                if chunk_ids:
                    warning = self._cleanup_stale_vectors(existing, chunk_ids)
                    return IngestionResult(uri, TaskItemStatus.SKIPPED, existing, warning or "内容未变化",
                                           cleanup_pending=warning is not None)
                logger.warning("资料 ID %s 缺少活动切片、全文索引或向量，将重新导入", existing.id)

            source = self._prepare_source(
                collection=collection, existing=existing, source_type=source_type,
                title=title, uri=uri, content_hash=content_hash, metadata=metadata,
            )
            result = self._parse_and_store(source, existing, parse, parser_name, file_path)
            if unchanged:
                message = "已修复不完整的索引。"
                return replace(result, message=message + (result.message or ""))
            return result

    def _indexed_ids(self, source: Source) -> list[str]:
        if self.generation_repository is None:
            return [chunk.id for chunk in self.chunk_repository.list_for_source(source.id, source.current_generation)]
        ids = self.generation_repository.indexed_ids(source)
        has_chunks = getattr(self.vector_store, "has_chunks", None)
        return ids if has_chunks is None or has_chunks(source.collection_id, ids) else []

    def _cleanup_stale_vectors(self, source: Source, chunk_ids: Sequence[str]) -> str | None:
        cleanup = getattr(self.vector_store, "delete_stale_source_generations", None)
        if cleanup is None:
            return None
        try:
            cleanup(source.collection_id, source.id, source.current_generation, current_chunk_ids=chunk_ids)
        except Exception:
            logger.warning("旧向量清理失败，资料 ID %s，活动代次 %s", source.id, source.current_generation)
            return "当前索引可用，旧向量待清理；重新导入可重试清理。"
        return None

    def _prepare_source(
        self,
        *,
        collection: Collection,
        existing: Source | None,
        source_type: SourceType,
        title: str,
        uri: str,
        content_hash: str,
        metadata: Metadata,
    ) -> Source:
        if existing is None:
            source = Source(
                collection_id=collection.id,
                source_type=source_type,
                title=title,
                uri=uri,
                content_hash=content_hash,
                status=SourceStatus.PROCESSING,
                metadata=metadata,
            )
            return self.source_repository.create(source)
        return existing.model_copy(
            update={
                "source_type": source_type,
                "title": title,
                "content_hash": content_hash,
                "status": SourceStatus.PROCESSING,
                "metadata": metadata,
                "updated_at": utc_now(),
                "error_message": None,
            }
        )

    def _parse_and_store(
        self,
        source: Source,
        previous: Source | None,
        parse: Callable[[Source], Document] | None,
        parser_name: str | None,
        file_path: Path | None,
    ) -> IngestionResult:
        generation = source.current_generation + 1
        stored_chunks = False
        staging_vectors = False
        publishing = False
        try:
            self.import_recorder.progress("解析文档")
            self.import_recorder.check_cancel()
            # A repository file has a stable public URI and a temporary clone path.
            parse_source = source if file_path is None else source.model_copy(update={"uri": file_path.as_uri()})
            if parse is None:
                parser = self.parser_registry.get_parser(parse_source)
                parse, parser_name, parser_version = parser.parse, parser.name, parser.version
            else:
                parser_version = "1.0"
            source = source.model_copy(update={"parser_name": parser_name, "parser_version": parser_version})
            document = parse(parse_source.model_copy(update={"parser_name": parser_name, "parser_version": parser_version}))
            self.import_recorder.check_cancel()
            self.import_recorder.progress("切分文档")
            # Include the generation in storage IDs so metadata-only updates can stage
            # beside existing data without overwriting the active vectors.
            chunks = tuple(
                chunk.model_copy(update={
                    "id": hashlib.sha256(f"{chunk.id}:{generation}".encode("utf-8")).hexdigest(),
                    "metadata": {**source.metadata, **chunk.metadata, "source_type": source.source_type.value},
                })
                for chunk in self.chunker.chunk(
                    document,
                    source.collection_id,
                    source.content_hash,
                    generation,
                )
            )
            if not chunks:
                raise DocumentParseError(source.uri, "资料没有可索引的内容")
            if self.embedding_provider is not None and self.vector_store is not None:
                dimension = None
                for start in range(0, len(chunks), self.batch_size):
                    self.import_recorder.check_cancel()
                    batch = chunks[start:start + self.batch_size]
                    self.import_recorder.progress(f"生成向量 · 已完成 {start}/{len(chunks)} 个片段")
                    embeddings = self.embedding_provider.embed_texts([chunk.text for chunk in batch])
                    dimension = validate_vectors(embeddings, len(batch), dimension=dimension)
                    self.import_recorder.check_cancel()
                    staging_vectors = True
                    self.vector_store.upsert(batch, embeddings)
                self.import_recorder.check_cancel()
                self.import_recorder.progress("校验暂存向量")
                if not self.vector_store.has_chunks(source.collection_id, [chunk.id for chunk in chunks]):
                    raise StorageError("暂存向量不完整，未发布新索引，请重试导入。")
            if file_path is not None and (
                file_path.stat().st_size != source.metadata["size_bytes"] or hash_file(file_path) != source.content_hash
            ):
                raise DocumentParseError(source.uri, "导入期间文件发生变化，请保存文件后重试。")
            self.import_recorder.progress("发布索引")
            self.import_recorder.check_cancel()
            updates = {
                "status": SourceStatus.READY,
                "current_generation": generation,
                "updated_at": utc_now(),
                "error_message": None,
            }
            if self.embedding_provider is not None:
                updates["embedding_provider"] = self.embedding_provider.provider_name
                updates["embedding_model"] = self.embedding_provider.model_name
            ready = source.model_copy(
                update=updates
            )
            publishing = True
            if self.generation_repository is not None:
                self.generation_repository.activate(ready, chunks)
            else:
                self.chunk_repository.add_many(chunks)
                stored_chunks = True
                self.keyword_index.index(chunks)
                self.source_repository.update(ready)
        except (Exception, KeyboardInterrupt) as exc:
            if publishing:
                # Ctrl+C or an I/O error may arrive after SQLite committed but
                # before activate() returned. Never compensate an active generation.
                try:
                    current = self.source_repository.get(source.id)
                except Exception as check_error:
                    if isinstance(exc, KeyboardInterrupt):
                        raise exc from check_error
                    raise StorageError("无法确认索引发布状态，已保留向量，请检查索引后重试。") from check_error
                if current is not None and current.current_generation >= generation:
                    if isinstance(exc, KeyboardInterrupt):
                        raise
                    raise StorageError("索引已发布，返回状态时出错。重新导入可检查并清理旧向量。") from exc
            if stored_chunks:
                self.chunk_repository.delete_source_generation(source.id, generation)
            if staging_vectors:
                try:
                    self.vector_store.delete_source_generation(source.collection_id, source.id, generation)
                except Exception:
                    logger.warning("暂存向量清理失败，资料 ID %s，代次 %s", source.id, generation)
            if isinstance(exc, (ImportCancelled, KeyboardInterrupt)):
                # Only a new source was inserted before publication. An update
                # is staged in memory so its existing row is already intact.
                if previous is None:
                    self.source_repository.delete(source.id)
                raise
            failure_status = SourceStatus.OCR_REQUIRED if isinstance(exc, OcrRequiredError) else SourceStatus.FAILED
            # An update which fails to embed must leave its previously usable
            # generation discoverable; only a first import becomes failed.
            failed_base = previous if previous is not None and previous.current_generation else source
            failed = failed_base.model_copy(
                update={
                    "status": SourceStatus.READY if previous and previous.current_generation else failure_status,
                    "updated_at": utc_now(),
                    "error_message": str(exc),
                }
            )
            self.source_repository.update(failed)
            if isinstance(exc, RagdbError):
                raise
            raise DocumentParseError(source.uri, str(exc)) from exc

        if self.generation_repository is None and previous is not None and previous.current_generation:
            self.chunk_repository.delete_source_generation(source.id, previous.current_generation)
            if self.vector_store is not None and not hasattr(self.vector_store, "delete_stale_source_generations"):
                try:
                    self.vector_store.delete_source_generation(source.collection_id, source.id, previous.current_generation)
                except Exception:
                    logger.warning("旧向量清理失败，资料 ID %s，代次 %s", source.id, previous.current_generation)
        warning = self._cleanup_stale_vectors(ready, [chunk.id for chunk in chunks])
        status = TaskItemStatus.CREATED if previous is None or previous.current_generation == 0 else TaskItemStatus.UPDATED
        return IngestionResult(source.uri, status, ready, warning, chunk_count=len(chunks), cleanup_pending=warning is not None)


def source_type_for_path(path: Path) -> SourceType | None:
    extension = path.suffix.lower()
    if extension in CODE_EXTENSIONS:
        return SourceType.CODE
    return SOURCE_TYPES_BY_EXTENSION.get(extension)


def hash_file(path: Path, block_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(block_size):
            digest.update(block)
    return digest.hexdigest()


def iter_supported_files(root: Path, *, check_cancel: Callable[[], None] | None = None) -> Sequence[Path]:
    files: list[Path] = []
    for current, directories, filenames in os.walk(root, followlinks=False):
        if check_cancel:
            check_cancel()
        directories[:] = sorted(
            directory
            for directory in directories
            if directory not in IGNORED_DIRECTORIES and not directory.startswith(".")
        )
        current_path = Path(current)
        for filename in sorted(filenames):
            if filename.startswith("."):
                continue
            path = current_path / filename
            if not path.is_symlink() and source_type_for_path(path) is not None:
                files.append(path)
    return tuple(files)

"""Local file, directory, and manual-text ingestion orchestration."""

import hashlib
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from ragdb.application.operation_guard import guarded_mutation
from ragdb.application.import_tracking import ImportRecorder, recorded_item

from ragdb.domain.enums import SourceStatus, SourceType, TaskItemStatus
from ragdb.domain.errors import DocumentParseError, IndexConfigurationChangedError, OcrRequiredError, RagdbError, UnsupportedSourceError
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
    ) -> None:
        if max_file_size_bytes < 1:
            raise ValueError("max_file_size_bytes must be positive")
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
    def ingest_file(self, collection: Collection, path: Path, metadata: Mapping[str, object] | None = None) -> IngestionResult:
        resolved = path.expanduser().resolve()
        if not resolved.is_file():
            raise DocumentParseError(str(path), "文件不存在或不是普通文件")
        source_type = source_type_for_path(resolved)
        if source_type is None:
            raise UnsupportedSourceError(resolved.suffix.lower() or "unknown", str(resolved))
        if resolved.stat().st_size > self.max_file_size_bytes:
            return IngestionResult(
                uri=resolved.as_uri(),
                status=TaskItemStatus.SKIPPED,
                message=f"文件超过大小限制（{self.max_file_size_bytes} 字节）",
            )

        content_hash = hash_file(resolved)
        uri = resolved.as_uri()
        source_metadata = {"filename": resolved.name, "size_bytes": resolved.stat().st_size, **(metadata or {})}
        return self._ingest_source(collection, source_type, resolved.stem, uri, content_hash, source_metadata)

    @recorded_item("text")
    @guarded_mutation
    def ingest_text(
        self,
        collection: Collection,
        text: str,
        title: str = "手动文本", metadata: Mapping[str, object] | None = None,
    ) -> IngestionResult:
        normalized = text.strip()
        if not normalized:
            raise DocumentParseError("manual://text", "文本不能为空")
        content_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        uri = f"manual://{content_hash}"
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
    ) -> DirectoryIngestionResult:
        recorded = self.import_recorder.run(
            collection, "directory", lambda: self._ingest_directory(collection, path, metadata, on_item),
        )
        return DirectoryIngestionResult(recorded.task, tuple(recorded.result))

    @guarded_mutation
    def _ingest_directory(self, collection, path, metadata, on_item):
        resolved = path.expanduser().resolve()
        if not resolved.is_dir():
            raise DocumentParseError(str(path), "目录不存在")
        items: list[IngestionResult] = []
        for file_path in iter_supported_files(resolved):
            try:
                item = self.ingest_file(collection, file_path, metadata)
            except RagdbError as exc:
                item = IngestionResult(
                    uri=file_path.resolve().as_uri(), status=TaskItemStatus.FAILED,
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
    ) -> IngestionResult:
        lease = self.operation_gate.source(collection.id, uri) if self.operation_gate is not None else nullcontext()
        with lease:
            existing = self.source_repository.get_by_uri(collection.id, uri)
            self._ensure_configuration_matches(existing)
            unchanged = (existing is not None and existing.status == SourceStatus.READY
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
            result = self._parse_and_store(source, existing, parse, parser_name)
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
    ) -> IngestionResult:
        generation = source.current_generation + 1
        stored_chunks = False
        staging_vectors = False
        try:
            if parse is None:
                parser = self.parser_registry.get_parser(source)
                parse, parser_name, parser_version = parser.parse, parser.name, parser.version
            else:
                parser_version = "1.0"
            source = source.model_copy(update={"parser_name": parser_name, "parser_version": parser_version})
            document = parse(source)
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
                embeddings = self.embedding_provider.embed_texts([chunk.text for chunk in chunks])
                if len(embeddings) != len(chunks):
                    raise RuntimeError("嵌入模型返回的向量数量与切片数量不一致")
                # New vectors are written before SQLite points the source at them.
                staging_vectors = True
                self.vector_store.upsert(chunks, embeddings)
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
            if self.generation_repository is not None:
                self.generation_repository.activate(ready, chunks)
            else:
                self.chunk_repository.add_many(chunks)
                stored_chunks = True
                self.keyword_index.index(chunks)
                self.source_repository.update(ready)
        except Exception as exc:
            if stored_chunks:
                self.chunk_repository.delete_source_generation(source.id, generation)
            if staging_vectors:
                try:
                    self.vector_store.delete_source_generation(source.collection_id, source.id, generation)
                except Exception:
                    logger.warning("暂存向量清理失败，资料 ID %s，代次 %s", source.id, generation)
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


def iter_supported_files(root: Path) -> Sequence[Path]:
    files: list[Path] = []
    for current, directories, filenames in os.walk(root, followlinks=False):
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
            if source_type_for_path(path) is not None:
                files.append(path)
    return tuple(files)

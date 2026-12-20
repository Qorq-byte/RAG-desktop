"""Shared application runtime used by CLI and desktop front ends."""

from pathlib import Path
from dataclasses import replace
from tempfile import TemporaryDirectory
from threading import RLock
from urllib.parse import quote
from pydantic import SecretStr

from ragdb.application.chat import AnswerService
from ragdb.application.evidence import EvidencePolicy
from ragdb.application.collections import CollectionService
from ragdb.application.generation import GenerationService
from ragdb.application.embedding_rebuild import EmbeddingRebuildResult, EmbeddingRebuildService
from ragdb.application.model_settings import ModelSettingsService, chat_credential_name
from ragdb.application.ingestion import DirectoryIngestionResult, IngestionResult, LocalIngestionService
from ragdb.application.import_tracking import ImportCancelled, ImportRecorder
from ragdb.application.search import SearchService
from ragdb.application.sources import SourceService
from ragdb.config import AppSettings, EmbeddingSettings, load_settings
from ragdb.domain.enums import TaskItemStatus
from ragdb.domain.errors import RagdbError, StorageError
from ragdb.domain.models import Metadata
from ragdb.infrastructure.chat import create_chat_model
from ragdb.infrastructure.chunking import StructuredChunker
from ragdb.infrastructure.database import SQLiteArtifactRepository, SQLiteChunkRepository, SQLiteCollectionRepository, SQLiteConversationRepository, SQLiteDatabase, SQLiteEmbeddingOperationGate, SQLiteEmbeddingProfileRepository, SQLiteGenerationRepository, SQLiteKeywordIndex, SQLiteOperationLogRepository, SQLiteSourceRepository, SQLiteTaskRepository
from ragdb.infrastructure.embeddings import create_embedding_provider
from ragdb.infrastructure.credentials import SystemCredentialStore
from ragdb.infrastructure.database.repository import embedding_profile_fingerprint
from ragdb.infrastructure.retrieval import CrossEncoderReranker
from ragdb.infrastructure.parsers import ParserRegistry
from ragdb.infrastructure.parsers.ocr import TesseractOcr
from ragdb.infrastructure.vectorstore import ChromaVectorStore
from ragdb.infrastructure.web import WebCrawler
from ragdb.infrastructure.github import PublicGitHubImporter


def parser_registry_for(settings: AppSettings) -> ParserRegistry:
    ocr = None
    if settings.ocr.enabled and settings.ocr.executable_path is not None:
        ocr = TesseractOcr(settings.ocr.executable_path, settings.ocr.languages, settings.ocr.dpi)
    return ParserRegistry(ocr=ocr)


def build_search_service(settings: AppSettings, database: SQLiteDatabase, provider, store, *,
                         ensure_current=None, use_reranker: bool = True, reranker=None) -> SearchService:
    if use_reranker and settings.rerank.enabled:
        if reranker is None:
            if not settings.rerank.model:
                raise ValueError("启用重排序时必须配置 rerank.model")
            reranker = CrossEncoderReranker(settings.rerank.model, settings.rerank.batch_size)
    return SearchService(
        provider, store, SQLiteKeywordIndex(database, match_mode=settings.retrieval.keyword_match), SQLiteSourceRepository(database),
        vector_top_k=settings.retrieval.vector_top_k, keyword_top_k=settings.retrieval.keyword_top_k,
        result_top_k=settings.retrieval.result_top_k, rrf_k=settings.retrieval.rrf_k,
        reranker=reranker, rerank_candidate_count=settings.rerank.candidate_count,
        ensure_current=ensure_current, active_chunk_ids=SQLiteChunkRepository(database).active_ids,
    )


def active_embedding_context(settings: AppSettings, database: SQLiteDatabase):
    profile = SQLiteEmbeddingProfileRepository(database).get()
    if profile is None:
        raise StorageError("知识库尚未初始化活动嵌入配置。")
    active, fingerprint, namespace = profile
    configured = settings.embedding
    secret = configured.cloud_api_key if fingerprint == embedding_profile_fingerprint(configured) else None
    if active.provider == "cloud" and secret is None:
        value = SystemCredentialStore().get(f"embedding.{fingerprint}.cloud_api_key")
        secret = SecretStr(value) if value else None
    active = active.model_copy(update={"cloud_api_key": secret})
    store = ChromaVectorStore(settings.storage.data_dir / settings.storage.chroma_directory,
                              namespace_id=namespace, operation_scoped=True)
    return active, store, SQLiteEmbeddingOperationGate(database, (fingerprint, namespace))


class ApplicationRuntime:
    def __init__(self, settings: AppSettings, database: SQLiteDatabase, config_path: Path = Path("config.toml")) -> None:
        self.settings = settings
        self.database = database
        self.import_recorder = ImportRecorder(self.tasks, self.operation_logs)
        self.config_path = config_path
        self.configuration_warning = None
        self._adapter_lock = RLock()
        self._embedding_providers = {}
        self._rerankers = {}
        if settings.chat.provider == "cloud" and settings.chat.cloud_api_key is None:
            store = SystemCredentialStore()
            secret = store.get(chat_credential_name(settings.chat)) or store.get("chat.cloud_api_key")
            settings.chat = settings.chat.model_copy(update={"cloud_api_key": SecretStr(secret) if secret else None})
        self.embedding_gate = SQLiteEmbeddingOperationGate(database)
        profile = SQLiteEmbeddingProfileRepository(database).initialize(settings.embedding)
        active_settings, self.embedding_fingerprint, self.embedding_namespace = profile
        if embedding_profile_fingerprint(settings.embedding) == self.embedding_fingerprint and settings.embedding.cloud_api_key is not None:
            active_settings = active_settings.model_copy(
                update={"cloud_api_key": settings.embedding.cloud_api_key}
            )
        elif active_settings.provider == "cloud":
            secret = SystemCredentialStore().get(
                f"embedding.{self.embedding_fingerprint}.cloud_api_key"
            )
            active_settings = active_settings.model_copy(
                update={"cloud_api_key": SecretStr(secret) if secret else None}
            )
        self.settings.embedding = active_settings

    def _embedding_context(self):
        return active_embedding_context(self.settings, self.database)

    def _embedding_provider(self, settings: EmbeddingSettings):
        key = embedding_profile_fingerprint(settings)
        # Index fingerprints intentionally exclude credentials. Reusing the index
        # after rotation must never reuse the corresponding authenticated client.
        with self._adapter_lock:
            cached = self._embedding_providers.get(key)
            if cached is None or cached[0] != settings.cloud_api_key:
                self._retire_embedding(key)
                cached = (settings.cloud_api_key, create_embedding_provider(settings))
                self._embedding_providers[key] = cached
            return cached[1]

    def _retire_embedding(self, fingerprint: str) -> None:
        cached = self._embedding_providers.pop(fingerprint, None)
        if cached is not None and hasattr(cached[1], "close"):
            cached[1].close()

    def refresh_embedding_credential(self, settings: EmbeddingSettings) -> None:
        """Apply only the credential for the already active index, never a draft model."""
        with self._adapter_lock:
            if embedding_profile_fingerprint(settings) != self.embedding_fingerprint:
                return
            if self.settings.embedding.cloud_api_key != settings.cloud_api_key:
                self._retire_embedding(self.embedding_fingerprint)
                self.settings.embedding = self.settings.embedding.model_copy(
                    update={"cloud_api_key": settings.cloud_api_key}
                )

    def _embedding_resources(self):
        with self._adapter_lock:
            embedding, store, gate = self._embedding_context()
            return self._embedding_provider(embedding), store, gate

    def _reranker(self):
        settings = self.settings.rerank
        if not settings.enabled:
            return None
        if not settings.model:
            raise ValueError("启用重排序时必须配置 rerank.model")
        key = (settings.model, settings.batch_size)
        with self._adapter_lock:
            reranker = self._rerankers.get(key)
            if reranker is None:
                reranker = CrossEncoderReranker(settings.model, settings.batch_size)
                self._rerankers[key] = reranker
            return reranker

    def active_embedding_settings(self):
        return SQLiteEmbeddingProfileRepository(self.database).get()[0]

    @classmethod
    def from_config(cls, config_path: Path = Path("config.toml"), *, settings: AppSettings | None = None) -> "ApplicationRuntime":
        settings = settings or load_settings(config_path=config_path)
        configured_fingerprint = embedding_profile_fingerprint(settings.embedding)
        database = SQLiteDatabase(settings.storage.data_dir / settings.storage.sqlite_filename)
        database.initialize()
        runtime = cls(settings, database, config_path)
        if configured_fingerprint != runtime.embedding_fingerprint:
            runtime.configuration_warning = ModelSettingsService(config_path).sync_after_rebuild(
                runtime.settings.embedding, runtime.settings.storage.data_dir,
            )
        return runtime

    @property
    def collections(self) -> SQLiteCollectionRepository:
        return SQLiteCollectionRepository(self.database)

    @property
    def sources(self) -> SQLiteSourceRepository:
        return SQLiteSourceRepository(self.database)

    def source_preview(self, source, *, offset: int, limit: int):
        current = self.sources.get(source.id)
        if (current is None or current.collection_id != source.collection_id
                or current.current_generation != source.current_generation):
            raise StorageError("这份资料已更新或删除，请刷新资料清单后重试。")
        return SQLiteChunkRepository(self.database).list_for_source(
            source.id, current.current_generation, limit=limit, offset=offset,
        )

    def collection_service(self) -> CollectionService:
        _, store, gate = self._embedding_context()
        return CollectionService(self.collections, store, operation_gate=gate)

    def source_service(self) -> SourceService:
        _, store, gate = self._embedding_context()
        return SourceService(self.sources, store, operation_gate=gate)

    def ingestion_service(self) -> LocalIngestionService:
        settings = self.settings
        provider, store, gate = self._embedding_resources()
        keyword = SQLiteKeywordIndex(self.database)
        return LocalIngestionService(
            SQLiteSourceRepository(self.database), SQLiteChunkRepository(self.database), SQLiteTaskRepository(self.database),
            parser_registry_for(settings), StructuredChunker(settings.chunking), keyword, provider, store,
            SQLiteGenerationRepository(self.database, keyword.index_with_connection),
            operation_gate=gate, import_recorder=self.import_recorder, batch_size=settings.embedding.batch_size,
        )

    def update_embedding_credential(self, settings: EmbeddingSettings) -> None:
        """Validate a replacement key without rebuilding or changing the profile."""
        service = ModelSettingsService(self.config_path)
        service.validate_candidate(settings)
        if settings.provider != "cloud":
            raise ValueError("只有云端嵌入模型需要保存 API Key。")
        fingerprint = embedding_profile_fingerprint(settings)
        # Prevent another process switching the active profile during validation.
        with self.embedding_gate.ingestion():
            _, current, _ = SQLiteEmbeddingProfileRepository(self.database).get()
            if fingerprint != current:
                raise ValueError("嵌入模型已变化，请重新加载后重试。")
            service.test_embedding(settings)
            service.store_embedding_credential(settings)
            self.refresh_embedding_credential(settings)

    def rebuild_embeddings(self, settings: EmbeddingSettings, *, on_progress=None, should_cancel=None) -> EmbeddingRebuildResult:
        model_settings = ModelSettingsService(self.config_path)
        requested = model_settings.sync_token(embedding_profile_fingerprint(settings))
        service = EmbeddingRebuildService(
            self.database,
            self.settings.storage.data_dir / self.settings.storage.chroma_directory,
            batch_size=settings.batch_size,
            gate=self.embedding_gate,
            publication_guard=lambda: model_settings.embedding_credential_change(settings),
        )
        result = service.rebuild(settings, on_progress=on_progress, should_cancel=should_cancel)
        profile = SQLiteEmbeddingProfileRepository(self.database).get()
        if profile is not None:
            with self._adapter_lock:
                self._retire_embedding(self.embedding_fingerprint)
                self._retire_embedding(profile[1])
                self.settings.embedding, self.embedding_fingerprint, self.embedding_namespace = profile
                self.refresh_embedding_credential(settings)
        self.configuration_warning = model_settings.sync_after_rebuild(
            self.settings.embedding, self.settings.storage.data_dir, requested=requested,
        )
        return replace(result, configuration_warning=self.configuration_warning)

    def index_maintenance_service(self):
        from ragdb.application.index_maintenance import IndexMaintenanceService

        return IndexMaintenanceService(
            self.database, self.settings.storage.data_dir / self.settings.storage.chroma_directory
        )

    def search_service(self) -> SearchService:
        provider, store, gate = self._embedding_resources()
        return build_search_service(self.settings, self.database, provider, store,
                                    ensure_current=gate.ensure_current, reranker=self._reranker())

    def answer_service(self) -> AnswerService:
        chat = self.settings.chat
        search = self.search_service()
        return AnswerService(
            search, create_chat_model(chat), self.conversations,
            evidence_limit=chat.evidence_limit, evidence_character_budget=chat.evidence_character_budget,
            history_character_budget=chat.history_character_budget,
            evidence_policy=EvidencePolicy.for_embedding(chat, search.embedding_provider),
        )

    def generation_service(self) -> GenerationService:
        chat = self.settings.chat
        search = self.search_service()
        policy = EvidencePolicy.for_embedding(chat, search.embedding_provider)
        return GenerationService(
            search, create_chat_model(chat), self.artifacts,
            evidence_limit=chat.evidence_limit, evidence_character_budget=chat.evidence_character_budget,
            evidence_policy=policy,
        )

    def close(self) -> None:
        with self._adapter_lock:
            for fingerprint in tuple(self._embedding_providers):
                self._retire_embedding(fingerprint)
            for reranker in self._rerankers.values():
                if hasattr(reranker, "close"):
                    reranker.close()
            self._rerankers.clear()

    @property
    def conversations(self) -> SQLiteConversationRepository:
        return SQLiteConversationRepository(self.database)

    @property
    def artifacts(self) -> SQLiteArtifactRepository:
        return SQLiteArtifactRepository(self.database)

    @property
    def tasks(self) -> SQLiteTaskRepository:
        return SQLiteTaskRepository(self.database)

    @property
    def operation_logs(self) -> SQLiteOperationLogRepository:
        return SQLiteOperationLogRepository(self.database)

    def run_import(self, collection, kind: str, operation, *, on_progress=None, should_cancel=None):
        """Include model setup and remote fetching in the recorded import attempt."""
        recorded = self.import_recorder.run(
            collection, kind, operation, on_progress=on_progress, should_cancel=should_cancel,
        )
        if isinstance(recorded.result, DirectoryIngestionResult):
            return replace(recorded.result, task=recorded.task)
        return recorded.result

    def ingest_web(self, collection, url: str, metadata: Metadata | None = None):
        return self.run_import(collection, "web", lambda: self._ingest_web(collection, url, metadata))

    def _ingest_web(self, collection, url: str, metadata: Metadata | None):
        service = self.ingestion_service()
        self.import_recorder.progress("抓取网页")
        crawler = WebCrawler(self.settings.crawl)
        crawler.check_cancel = self.import_recorder.check_cancel
        try:
            pages = crawler.crawl(url)
        finally:
            crawler.close()
        return self._import_remote_items(
            pages, lambda page: service.ingest_web_page(collection, page.url, page.title, page.text, metadata)
        )

    def ingest_repository(self, collection, url: str, metadata: Metadata | None = None):
        return self.run_import(collection, "repository", lambda: self._ingest_repository(collection, url, metadata))

    def _ingest_repository(self, collection, url: str, metadata: Metadata | None):
        service = self.ingestion_service()
        self.import_recorder.progress("下载公开仓库")
        cache = self.settings.storage.data_dir / "cache" / "repos"
        cache.mkdir(parents=True, exist_ok=True)

        def ingest(item):
            origin = f"{item.repository_url}/blob/HEAD/{quote(item.relative_path)}"
            return service.ingest_file(collection, item.path, {
                **(metadata or {}), "repository_url": item.repository_url, "repository_path": item.relative_path,
            }, origin_uri=origin)

        # Own the temporary checkout. Never delete a path returned by an importer.
        with TemporaryDirectory(dir=cache, prefix="import-") as checkout:
            importer = PublicGitHubImporter(Path(checkout), service.max_file_size_bytes)
            _, files = importer.clone_and_list(url)
            return self._import_remote_items(files, ingest)

    def _import_remote_items(self, items, ingest):
        results = []
        self.import_recorder.check_cancel()
        self.import_recorder.progress("准备处理资料", total=len(items))
        for item in items:
            self.import_recorder.check_cancel()
            try:
                results.append(ingest(item))
            except ImportCancelled:
                raise
            except RagdbError as error:
                name = getattr(item, "relative_path", None) or item.title
                results.append(IngestionResult(name, TaskItemStatus.FAILED, message=str(error)))
        return results

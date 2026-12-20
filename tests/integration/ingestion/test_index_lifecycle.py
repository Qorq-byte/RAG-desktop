from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import UUID

import pytest

from ragdb.application.ingestion import LocalIngestionService
from ragdb.application.search import SearchService
from ragdb.config import ChunkingSettings
from ragdb.domain.enums import RetrievalRoute, TaskItemStatus, TaskStatus
from ragdb.domain.errors import ConflictError, DocumentParseError, StorageError
from ragdb.domain.models import Chunk, Collection, RetrievedChunk
from ragdb.infrastructure.chunking import StructuredChunker
from ragdb.infrastructure.database import (
    SQLiteChunkRepository,
    SQLiteCollectionRepository,
    SQLiteDatabase,
    SQLiteEmbeddingOperationGate,
    SQLiteGenerationRepository,
    SQLiteKeywordIndex,
    SQLiteSourceRepository,
    SQLiteTaskRepository,
)
from ragdb.infrastructure.parsers import ParserRegistry


class FakeEmbeddingProvider:
    provider_name = "fake"
    model_name = "fake-v1"
    dimension = 2

    def __init__(self) -> None:
        self.fail = False

    def embed_texts(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        if self.fail:
            raise RuntimeError("embedding service unavailable")
        return [[float(len(text)), 1.0] for text in texts]


class FakeVectorStore:
    def __init__(self) -> None:
        self.records: dict[str, Chunk] = {}

    def upsert(self, chunks, embeddings) -> None:
        self.records.update({chunk.id: chunk for chunk in chunks})

    def search(self, collection_id, query_embedding, limit, filters=None) -> Sequence[RetrievedChunk]:
        return [RetrievedChunk(chunk=chunk, score=1, route=RetrievalRoute.VECTOR)
                for chunk in reversed(tuple(self.records.values())) if chunk.collection_id == collection_id][:limit]

    def has_chunks(self, collection_id, chunk_ids):
        return all(chunk_id in self.records for chunk_id in chunk_ids)

    def delete_stale_source_generations(self, collection_id, source_id, current_generation, *, current_chunk_ids):
        stale = [chunk.id for chunk in self.records.values()
                 if chunk.source_id == source_id and chunk.id not in current_chunk_ids]
        for chunk_id in stale:
            del self.records[chunk_id]
        return len(stale)

    def delete_source_generation(self, collection_id: UUID, source_id: UUID, generation: int) -> int:
        ids = [key for key, chunk in self.records.items() if chunk.source_id == source_id and chunk.generation == generation]
        for key in ids:
            del self.records[key]
        return len(ids)

    def delete_collection(self, collection_id: UUID) -> None:
        self.records = {key: chunk for key, chunk in self.records.items() if chunk.collection_id != collection_id}


def test_failed_reindex_keeps_previous_sqlite_and_vector_generation(tmp_path: Path) -> None:
    database = SQLiteDatabase(tmp_path / "ragdb.sqlite3")
    database.initialize()
    collection = SQLiteCollectionRepository(database).create(Collection(name="资料"))
    sources = SQLiteSourceRepository(database)
    chunks = SQLiteChunkRepository(database)
    provider = FakeEmbeddingProvider()
    vectors = FakeVectorStore()
    service = LocalIngestionService(
        sources, chunks, SQLiteTaskRepository(database), ParserRegistry(),
        StructuredChunker(ChunkingSettings(max_characters=200, overlap_characters=20)),
        SQLiteKeywordIndex(database), provider, vectors,
    )
    path = tmp_path / "notes.txt"
    path.write_text("stable indexed knowledge", encoding="utf-8")
    first = service.ingest_file(collection, path)
    assert first.source is not None

    path.write_text("replacement knowledge", encoding="utf-8")
    provider.fail = True
    with pytest.raises(DocumentParseError, match="embedding service"):
        service.ingest_file(collection, path)

    stored = sources.get(first.source.id)
    assert stored is not None
    assert stored.current_generation == 1
    assert stored.status.value == "ready"
    assert {chunk.generation for chunk in chunks.list_for_source(first.source.id)} == {1}
    assert {chunk.generation for chunk in vectors.records.values()} == {1}

    provider.fail = False
    updated = service.ingest_file(collection, path)
    assert updated.source is not None
    assert updated.source.current_generation == 2
    assert {chunk.generation for chunk in chunks.list_for_source(first.source.id)} == {2}
    assert {chunk.generation for chunk in vectors.records.values()} == {2}


@pytest.fixture
def indexed_service(tmp_path):
    database = SQLiteDatabase(tmp_path / "index.sqlite3")
    database.initialize()
    collection = SQLiteCollectionRepository(database).create(Collection(name="资料"))
    sources = SQLiteSourceRepository(database)
    chunks = SQLiteChunkRepository(database)
    keywords = SQLiteKeywordIndex(database)
    provider, vectors = FakeEmbeddingProvider(), FakeVectorStore()
    service = LocalIngestionService(
        sources, chunks, SQLiteTaskRepository(database), ParserRegistry(), StructuredChunker(), keywords,
        provider, vectors, SQLiteGenerationRepository(database, keywords.index_with_connection),
        operation_gate=SQLiteEmbeddingOperationGate(database),
    )
    search = SearchService(provider, vectors, keywords, sources, vector_top_k=1, active_chunk_ids=chunks.active_ids)
    return service, collection, search


@pytest.mark.parametrize("kind", ["file", "text", "web"])
def test_unchanged_first_import_can_retry_after_failure(indexed_service, tmp_path, kind):
    service, collection, search = indexed_service
    path = tmp_path / "note.txt"
    path.write_text("Recovered searchable note", encoding="utf-8")
    imports = {
        "file": lambda: service.ingest_file(collection, path),
        "text": lambda: service.ingest_text(collection, "Recovered searchable note"),
        "web": lambda: service.ingest_web_page(collection, "https://example.test/note", "Note", "Recovered searchable note"),
    }
    ingest = imports[kind]
    service.embedding_provider.fail = True
    with pytest.raises(DocumentParseError, match="embedding service unavailable"):
        ingest()
    failed, = service.source_repository.list_for_collection(collection.id)
    assert failed.current_generation == 0

    service.embedding_provider.fail = False
    result = ingest()
    assert result.status == TaskItemStatus.CREATED
    assert result.source.id == failed.id
    assert result.source.current_generation == 1
    hit, = search.search(collection.id, "searchable")
    assert set(hit.routes) == {RetrievalRoute.KEYWORD, RetrievalRoute.VECTOR}
    assert ingest().status == TaskItemStatus.SKIPPED


@pytest.mark.parametrize("fault", ["vector", "keyword"])
def test_publication_rolls_back_partial_writes(indexed_service, monkeypatch, fault):
    service, collection, search = indexed_service
    url = "https://example.test/note"
    old = service.ingest_web_page(collection, url, "Original", "Original searchable text")
    owner, method = ((service.vector_store, "upsert") if fault == "vector"
                     else (service.generation_repository, "index_keywords"))
    write = getattr(owner, method)

    def fail_after_write(*args):
        write(*args)
        hit, = search.search(collection.id, "searchable")
        assert hit.source_title == "Original"
        assert hit.source_generation == 1
        raise RuntimeError("injected write failure")

    with monkeypatch.context() as patch:
        patch.setattr(owner, method, fail_after_write)
        with pytest.raises(DocumentParseError, match="injected write failure"):
            service.ingest_web_page(collection, url, "Replacement", "Replacement searchable text")

    hit, = search.search(collection.id, "searchable")
    assert hit.source_title == "Original"
    assert set(hit.routes) == {RetrievalRoute.KEYWORD, RetrievalRoute.VECTOR}
    assert set(service.vector_store.records) == {hit.chunk_id}
    assert service.source_repository.get(old.source.id).current_generation == 1
    assert service.ingest_web_page(collection, url, "Replacement", "Replacement searchable text").source.current_generation == 2


def test_cleanup_failure_keeps_new_generation_and_reimport_retries_cleanup(indexed_service, monkeypatch):
    service, collection, search = indexed_service
    old = service.ingest_text(collection, "Searchable original", metadata={"tags": ["before"]})

    def fail_cleanup(*args, **kwargs):
        raise RuntimeError("injected cleanup failure")

    with monkeypatch.context() as patch:
        patch.setattr(service.vector_store, "delete_stale_source_generations", fail_cleanup)
        result = service.ingest_text(collection, "Searchable original", metadata={"tags": ["after"]})

    assert result.status == TaskItemStatus.UPDATED
    assert result.source.id == old.source.id
    assert result.source.current_generation == 2
    assert result.message and "待清理" in result.message
    assert {chunk.generation for chunk in service.chunk_repository.list_for_source(old.source.id)} == {2}
    assert {chunk.generation for chunk in service.vector_store.records.values()} == {1, 2}

    # Put a stale vector first to exercise refilling the top-K candidate list.
    stale_id = next(key for key, chunk in service.vector_store.records.items() if chunk.generation == 1)
    service.vector_store.records[stale_id] = service.vector_store.records.pop(stale_id)
    hit, = search.search(collection.id, "searchable")
    assert hit.source_generation == 2
    assert hit.metadata["tags"] == ["after"]
    assert set(hit.routes) == {RetrievalRoute.VECTOR, RetrievalRoute.KEYWORD}
    retry = service.ingest_text(collection, "Searchable original", metadata={"tags": ["after"]})
    assert retry.status == TaskItemStatus.SKIPPED
    assert set(service.vector_store.records) == {hit.chunk_id}


def test_reimport_repairs_a_legacy_source_with_missing_sqlite_chunks(indexed_service):
    service, collection, search = indexed_service
    result = service.ingest_text(collection, "Repairable searchable note")
    service.chunk_repository.delete_source_generation(result.source.id, 1)

    assert search.search(collection.id, "searchable") == []
    repaired = service.ingest_text(collection, "Repairable searchable note")
    assert repaired.source.id == result.source.id
    assert repaired.source.current_generation == 2
    assert repaired.message == "已修复不完整的索引。"
    hit, = search.search(collection.id, "searchable")
    assert set(hit.routes) == {RetrievalRoute.VECTOR, RetrievalRoute.KEYWORD}


def test_concurrent_imports_of_same_source_do_not_stage_the_same_generation(indexed_service, monkeypatch):
    service, collection, _ = indexed_service
    started, release = Event(), Event()
    embed = service.embedding_provider.embed_texts

    def blocked(texts):
        started.set()
        assert release.wait(5)
        return embed(texts)

    monkeypatch.setattr(service.embedding_provider, "embed_texts", blocked)
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(service.ingest_text, collection, "Concurrent searchable note")
        try:
            assert started.wait(5)
            with pytest.raises(ConflictError, match="该资料正在导入或删除"):
                service.ingest_text(collection, "Concurrent searchable note")
        finally:
            release.set()
        assert first.result(timeout=5).source.current_generation == 1
    assert service.ingest_text(collection, "Concurrent searchable note").status == TaskItemStatus.SKIPPED


def test_missing_staged_vector_keeps_previous_generation_and_fts(indexed_service, monkeypatch):
    service, collection, search = indexed_service
    url = "https://example.test/source"
    original = service.ingest_web_page(collection, url, "原版本", "original searchable")
    old_ids = set(service.vector_store.records)
    store = service.vector_store
    persist = store.upsert
    monkeypatch.setattr(store, "upsert", lambda chunks, vectors: persist(chunks[:-1], vectors[:-1]))
    with pytest.raises(StorageError, match="向量"):
        service.ingest_web_page(collection, url, "新版本", "replacement " * 220)
    assert set(store.records) == old_ids
    assert service.source_repository.get(original.source.id).current_generation == 1
    hit, = search.search(collection.id, "original")
    assert hit.source_title == "原版本"
    assert set(hit.routes) == {RetrievalRoute.KEYWORD, RetrievalRoute.VECTOR}


@pytest.mark.parametrize("vector", [[float("nan")], [float("inf")], [], [True]])
def test_invalid_vector_is_never_published(indexed_service, monkeypatch, vector):
    service, collection, search = indexed_service
    monkeypatch.setattr(service.embedding_provider, "embed_texts", lambda _: [vector])
    with pytest.raises(StorageError, match="向量"):
        service.ingest_text(collection, "invalid")
    assert not service.vector_store.records
    assert not search.search(collection.id, "invalid")


def test_batching_rejects_dimension_change_across_requests(indexed_service, monkeypatch):
    service, collection, _ = indexed_service
    service.batch_size = 2
    calls = []

    def embed(texts):
        calls.append(len(texts))
        return [[1.0] * len(calls) for _ in texts]

    monkeypatch.setattr(service.embedding_provider, "embed_texts", embed)
    with pytest.raises(StorageError, match="维度"):
        service.ingest_text(collection, "x" * 5200)
    assert calls == [2, 2]
    assert not service.vector_store.records


def test_file_changed_while_parsing_is_retryable(indexed_service, tmp_path, monkeypatch):
    service, collection, _ = indexed_service
    path = tmp_path / "changing.txt"
    path.write_text("original", encoding="utf-8")
    parse = service.parser_registry.get_parser

    def replace_on_parse(source):
        path.write_text("updated!", encoding="utf-8")
        return parse(source)

    with monkeypatch.context() as patch:
        patch.setattr(service.parser_registry, "get_parser", replace_on_parse)
        with pytest.raises(DocumentParseError, match="变化"):
            service.ingest_file(collection, path)
    assert not service.vector_store.records
    retried = service.ingest_file(collection, path)
    assert retried.status == TaskItemStatus.CREATED
    assert retried.source.current_generation == 1


def test_force_reindex_uses_current_chunking_and_real_attributes(indexed_service, tmp_path):
    service, collection, _ = indexed_service
    path = tmp_path / "note%20A.txt"
    path.write_text("资料" * 400, encoding="utf-8")
    old = service.ingest_file(collection, path, {"course": "检索"})
    service.chunker = StructuredChunker(ChunkingSettings(max_characters=200, overlap_characters=15))
    assert service.ingest_file(collection, path, old.source.metadata).status == TaskItemStatus.SKIPPED
    updated = service.ingest_file(collection, path, old.source.metadata, force_reindex=True)
    assert updated.chunk_count > old.chunk_count
    assert updated.source.id == old.source.id and updated.source.current_generation == 2
    path.write_text("新版", encoding="utf-8")
    rebuilt = service.ingest_file(collection, path, old.source.metadata, force_reindex=True)
    assert rebuilt.source.metadata == {"filename": path.name, "size_bytes": 6, "course": "检索"}


@pytest.mark.parametrize("previous", [False, True])
def test_cancellation_after_staging_preserves_only_completed_data(
    indexed_service, tmp_path, monkeypatch, previous,
):
    from ragdb.application.import_tracking import ImportCancelled

    service, collection, _ = indexed_service
    path = tmp_path / "cancel.txt"
    if previous:
        path.write_text("original note", encoding="utf-8")
        service.ingest_file(collection, path)
    originals = service.source_repository.list_for_collection(collection.id)
    old_chunks = dict(service.vector_store.records)
    path.write_text("new text for cancellation", encoding="utf-8")
    stop = Event()
    persist = service.vector_store.upsert

    def cancel_after_upsert(chunks, vectors):
        persist(chunks, vectors)
        stop.set()

    with monkeypatch.context() as patch:
        patch.setattr(service.vector_store, "upsert", cancel_after_upsert)
        with pytest.raises(ImportCancelled):
            service.import_recorder.run(
                collection, "file", lambda: service.ingest_file(collection, path),
                should_cancel=stop.is_set,
            )
    assert service.source_repository.list_for_collection(collection.id) == originals
    assert service.vector_store.records == old_chunks
    task = service.task_repository.list_for_collection(collection.id)[0]
    assert task.status == TaskStatus.CANCELLED
    assert task.finished_at and task.failed == 0 and task.succeeded == 0 and task.updated == 0
    retry = service.ingest_file(collection, path)
    assert retry.source.current_generation == 1 + int(previous)


@pytest.mark.parametrize("during", ["staging", "committed", "reply_lost"])
def test_interrupted_import_respects_sqlite_commit(indexed_service, tmp_path, monkeypatch, during):
    service, collection, search = indexed_service
    path = tmp_path / "interrupted.txt"
    path.write_text("original version", encoding="utf-8")
    first = service.ingest_file(collection, path)
    path.write_text("replacement content", encoding="utf-8")
    if during == "staging":
        target, method = service.vector_store, "upsert"
    else:
        target, method = service.generation_repository, "activate"
    persist = getattr(target, method)

    def interrupt(*args):
        persist(*args)
        if during == "reply_lost":
            raise OSError("storage acknowledgement failed")
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(target, method, interrupt)
        if during == "reply_lost":
            with pytest.raises(StorageError):
                service.ingest_file(collection, path)
        else:
            with pytest.raises(KeyboardInterrupt):
                service.ingest_files(collection, [path])
    current = service.source_repository.get(first.source.id)
    assert current.current_generation == (1 if during == "staging" else 2)
    active_ids = service.generation_repository.indexed_ids(current)
    assert active_ids and service.vector_store.has_chunks(collection.id, active_ids)
    if during == "staging":
        assert set(service.vector_store.records) == set(active_ids)
    assert search.search(collection.id, "original" if during == "staging" else "replacement")
    task = service.task_repository.list_for_collection(collection.id)[0]
    assert task.finished_at
    assert task.status == (TaskStatus.FAILED if during == "reply_lost" else TaskStatus.CANCELLED)
    retry = service.ingest_file(collection, path)
    assert retry.source.current_generation == 2
    assert set(service.vector_store.records) == set(service.generation_repository.indexed_ids(retry.source))

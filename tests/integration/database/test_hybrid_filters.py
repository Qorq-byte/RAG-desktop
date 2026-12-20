"""Exercise the same scope on SQLite FTS, Chroma and the fused results."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from ragdb.application.search import SearchService
from ragdb.domain.enums import RetrievalRoute, SourceStatus, SourceType
from ragdb.domain.models import Chunk, Collection, Source
from ragdb.infrastructure.database import (
    SQLiteChunkRepository,
    SQLiteCollectionRepository,
    SQLiteDatabase,
    SQLiteKeywordIndex,
    SQLiteSourceRepository,
)
from ragdb.infrastructure.vectorstore import ChromaVectorStore


def test_exact_scalar_filters_limit_both_hybrid_routes_before_top_k(tmp_path):
    database = SQLiteDatabase(tmp_path / "scope.sqlite3")
    database.initialize()
    sources = SQLiteSourceRepository(database)
    collection = SQLiteCollectionRepository(database).create(Collection(name="scope"))
    keyword = SQLiteKeywordIndex(database)
    provider = SimpleNamespace(
        provider_name="test", model_name="v1", embed_texts=lambda _: [[1.0, 0.0]]
    )
    chunks = []
    for ordinal, (title, label) in enumerate([("甲", "one"), ("乙", "two")]):
        source = sources.create(Source(
            collection_id=collection.id, source_type=SourceType.TEXT, title=title,
            uri=f"file:///{title}.txt", content_hash=str(ordinal) * 64,
            status=SourceStatus.READY, current_generation=1, embedding_provider="test",
            embedding_model="v1",
        ))
        text = "软件费用和续订" if ordinal == 0 else "软件费用"
        chunks.append(Chunk(
            id=label, source_id=source.id, collection_id=collection.id, source_content_hash=source.content_hash,
            generation=1, ordinal=ordinal, text=text, normalized_text=text, metadata={
                "source_type": "text", "evaluation_id": label, "tags": ["资料", label],
                "verified": not ordinal, "year": 2026 - ordinal, "score": 0.25 + ordinal,
                "date": f"202{6-ordinal}-05-01", "author": title, "source_id": f"ref.{label}",
                "version.string": label,
            },
        ))
    SQLiteChunkRepository(database).add_many(chunks)
    keyword.index(chunks)
    with ChromaVectorStore(tmp_path / "vectors") as vectors:
        vectors.upsert(chunks, [[0.0, 1.0], [1.0, 0.0]])
        service = SearchService(provider, vectors, keyword, sources, keyword_top_k=1, vector_top_k=1)
        for filters in (
            {"evaluation_id": "one"}, {"metadata.evaluation_id": "one"},
            {"source_id": str(chunks[0].source_id)}, {"metadata.source_id": "ref.one"},
            {"source_content_hash": chunks[0].source_content_hash}, {"ordinal": 0},
            {"verified": True}, {"year": 2026}, {"score": .25},
            {"metadata.version.string": "one"}, {"tags": {"$contains": "one"}},
            {"source_type": "text", "date_from": "2026-05-01", "tags": ["资料", "one"]},
        ):
            hits = service.search(collection.id, "软件费用", filters)
            assert [hit.chunk_id for hit in hits] == ["one"], filters
            assert hits[0].routes == (RetrievalRoute.VECTOR, RetrievalRoute.KEYWORD), filters
        for filters in (
            {"collection_id": str(uuid4())}, {"unknown": "not-found"},
            {"author": "丙"}, {"metadata.source_id": "ref.missing"}, {"tags": ["缺少"]},
            {"evaluation_id": "one", "year": 2025}, {"generation": 2},
        ):
            assert service.search(collection.id, "软件费用", filters) == [], filters


def test_keyword_filters_reject_unsupported_operators_and_malformed_values(tmp_path):
    database = SQLiteDatabase(tmp_path / "invalid.sqlite3")
    database.initialize()
    index = SQLiteKeywordIndex(database)
    for filters in ({"evaluation_id": {"$in": ["one"]}}, {"tags": "one"}, {"$or": []}):
        with pytest.raises(ValueError):
            index.search(uuid4(), "软件费用", 2, filters)

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from ragdb.application.search import SearchService
from ragdb.domain.enums import RetrievalRoute, SourceType
from ragdb.domain.errors import StorageError
from ragdb.domain.models import Chunk, RetrievedChunk, Source
from ragdb.infrastructure.retrieval.reranker import CrossEncoderReranker


@pytest.fixture
def search_fixture():
    source = Source(
        collection_id=uuid4(), source_type=SourceType.TEXT, title="资料", uri="file:///notes.txt",
        content_hash="a" * 64, current_generation=1, embedding_provider="test", embedding_model="test",
    )
    first = Chunk(
        id="first", source_id=source.id, collection_id=source.collection_id,
        generation=1, source_content_hash=source.content_hash, ordinal=0,
        text="alpha", normalized_text="alpha",
    )
    second = first.model_copy(update={"id": "second", "ordinal": 1, "text": "beta", "normalized_text": "beta"})
    provider = SimpleNamespace(provider_name="test", model_name="test", embed_texts=Mock(return_value=[[1.0]]))
    vectors = SimpleNamespace(search=Mock(return_value=[
        RetrievedChunk(chunk=first, score=.8, route=RetrievalRoute.VECTOR),
        RetrievedChunk(chunk=second, score=.7, route=RetrievalRoute.VECTOR),
    ]))
    keywords = SimpleNamespace(search=Mock(return_value=[
        RetrievedChunk(chunk=first, score=-3.0, route=RetrievalRoute.KEYWORD),
    ]))
    repository = SimpleNamespace(list_for_collection=Mock(return_value=[source]))
    return source, SearchService(provider, vectors, keywords, repository)


@pytest.mark.parametrize("rerank", [True, False])
def test_empty_collection_skips_models_and_still_produces_a_trace(search_fixture, rerank):
    source, service = search_fixture
    service.source_repository.list_for_collection.return_value = []
    if rerank:
        service.reranker = Mock()
    traces = []
    assert service.search(source.collection_id, "query", on_trace=traces.append) == []
    trace, = traces
    assert not trace.sources
    stages = {"vector", "keyword", "fusion"}
    if rerank:
        stages.update({"rerank_input", "rerank"})
        service.reranker.rerank.assert_not_called()
    assert set(trace.stages) == stages and all(not items for items in trace.stages.values())
    assert trace.elapsed_ms["embedding"] == 0
    service.embedding_provider.embed_texts.assert_not_called()
    service.vector_store.search.assert_not_called()
    service.keyword_index.search.assert_not_called()


def test_reordered_hits_keep_both_rrf_and_model_scores(search_fixture):
    source, service = search_fixture
    initial = service.search(source.collection_id, "query")
    assert initial[0].scores.rerank is None
    model = SimpleNamespace(predict=lambda *args, **kwargs: [-4.2, 100.0])
    service.reranker = CrossEncoderReranker("test", loader=lambda _: model)
    traces = []
    hits = service.search(source.collection_id, "query", on_trace=traces.append)

    assert [item.chunk_id for item in hits] == ["second", "first"]
    assert [item.scores.rerank for item in hits] == [100.0, -4.2]
    assert [item.scores.fusion for item in hits] == pytest.approx([1 / 62, 2 / 61])
    assert hits[1].scores.semantic == .8 and hits[1].scores.keyword == -3
    assert hits[1].routes == (RetrievalRoute.VECTOR, RetrievalRoute.KEYWORD)
    assert traces[0].stages["fusion"][0].chunk.id == "first"
    assert traces[0].stages["rerank"][0].chunk.id == "second"


def test_equal_rerank_scores_preserve_input_order(search_fixture):
    _, service = search_fixture
    candidates = list(reversed(service.vector_store.search.return_value))
    model = SimpleNamespace(predict=lambda *args, **kwargs: [0.5, 0.5])
    ranked = CrossEncoderReranker("test", loader=lambda _: model).rerank("query", candidates, 2)
    assert [c.chunk.id for c in ranked] == [c.chunk.id for c in candidates]


@pytest.mark.parametrize("removed", [True, False])
def test_updated_or_deleted_source_during_rerank_cannot_escape_as_evidence(search_fixture, removed):
    source, service = search_fixture
    updated = source.model_copy(update={"current_generation": 2, "content_hash": "b" * 64})

    def reorder(_query, candidates, _limit):
        service.source_repository.list_for_collection.return_value = [] if removed else [updated]
        return candidates

    service.reranker = SimpleNamespace(rerank=reorder)
    trace = Mock()
    with pytest.raises(StorageError, match="重新检索"):
        service.search(source.collection_id, "query", on_trace=trace)
    trace.assert_not_called()


@pytest.mark.parametrize("filters", [
    {"date_from": "2026-02-01", "date_to": "2026-01-31"},
    {"date_to": "2026-02-30"},
    {"$or": [{"author": "someone"}]},
    {"tags": ["ok", 42]},
    {"author": None},
    {"generation": "1"},
    {"evaluation_id": {"$ne": "one"}},
    {"metadata.": "invalid"},
    {"custom": float("nan")},
    ["not", "a", "mapping"],
])
def test_invalid_hybrid_filters_are_rejected_before_embedding(search_fixture, filters):
    source, service = search_fixture
    with pytest.raises(ValueError):
        service.search(source.collection_id, "query", filters)
    service.embedding_provider.embed_texts.assert_not_called()
    service.vector_store.search.assert_not_called()
    service.keyword_index.search.assert_not_called()


@pytest.mark.parametrize("vector", [[], [True], [float("nan")], [float("inf")]])
def test_invalid_query_vector_never_reaches_an_index(search_fixture, vector):
    source, service = search_fixture
    service.embedding_provider.embed_texts.return_value = [vector]
    with pytest.raises(StorageError, match="向量"):
        service.search(source.collection_id, "query")
    service.vector_store.search.assert_not_called()
    service.keyword_index.search.assert_not_called()


@pytest.mark.parametrize("filters", [
    {"source_id": str(uuid4())},
    {"collection_id": str(uuid4())},
    {"source_type": "pdf"},
    {"generation": 2},
    {"source_content_hash": "0" * 64},
])
def test_empty_exact_source_scope_short_circuits_external_embedding(search_fixture, filters):
    source, service = search_fixture
    traces = []
    assert service.search(source.collection_id, "query", filters, on_trace=traces.append) == []
    assert not traces[0].sources
    service.embedding_provider.embed_texts.assert_not_called()
    service.vector_store.search.assert_not_called()
    service.keyword_index.search.assert_not_called()


def test_source_scope_rechecks_candidates_if_an_adapter_ignores_it(search_fixture):
    source, service = search_fixture
    other = source.model_copy(update={"id": uuid4(), "title": "另一份资料"})
    service.source_repository.list_for_collection.return_value.append(other)
    old = service.vector_store.search.return_value[0]
    wrong = old.model_copy(update={"chunk": old.chunk.model_copy(update={"source_id": other.id, "id": "other"})})
    service.vector_store.search.return_value.insert(0, wrong)
    service.keyword_index.search.return_value.insert(0, wrong)
    hits = service.search(source.collection_id, "query", {"source_id": str(source.id)})
    assert [hit.chunk_id for hit in hits] == ["first", "second"]

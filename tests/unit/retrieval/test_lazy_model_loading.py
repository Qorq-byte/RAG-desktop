from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from ragdb.domain.models import Chunk
from ragdb.infrastructure.embeddings.local import LocalEmbeddingProvider
from ragdb.infrastructure.retrieval.reranker import CrossEncoderReranker


@pytest.mark.parametrize("adapter", [LocalEmbeddingProvider, CrossEncoderReranker])
def test_simultaneous_first_use_shares_one_model_and_close_is_idempotent(adapter):
    loading = Event()
    second_started = Event()
    release = Event()
    models = []

    def loader(name):
        model = SimpleNamespace(name=name, close=Mock())
        models.append(model)
        loading.set()
        assert release.wait(5)
        return model

    owner = adapter("test-model", 2, loader)

    def second_call():
        second_started.set()
        return owner._get_model()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(owner._get_model)
        try:
            assert loading.wait(5)
            second = pool.submit(second_call)
            assert second_started.wait(5)
        finally:
            release.set()
        assert first.result(timeout=5) is second.result(timeout=5)

    assert len(models) == 1
    owner.close()
    owner.close()
    models[0].close.assert_called_once_with()


@pytest.mark.parametrize("adapter", [LocalEmbeddingProvider, CrossEncoderReranker])
def test_model_load_failure_allows_retry(adapter):
    model = object()
    loader = Mock(side_effect=[RuntimeError("offline"), model])
    owner = adapter("test", 4, loader)
    with pytest.raises(RuntimeError, match="offline"):
        owner._get_model()
    assert owner._get_model() is model
    assert loader.call_count == 2


def test_reranking_no_candidates_never_loads_model():
    loader = Mock(side_effect=AssertionError("unexpected model load"))
    reranker = CrossEncoderReranker("test", loader=loader)
    assert reranker.rerank("query", [], 2) == []
    loader.assert_not_called()


@pytest.mark.parametrize("scores", [[float("nan")], [float("inf")], []])
def test_reranker_reports_invalid_scores(scores):
    model = SimpleNamespace(predict=lambda *args, **kwargs: scores)
    reranker = CrossEncoderReranker("test", loader=lambda _: model)
    candidate = SimpleNamespace(chunk=Chunk(
        id="article", collection_id=uuid4(), source_id=uuid4(), source_content_hash="b" * 64,
        generation=1, ordinal=0, text="article", normalized_text="article",
    ))
    with pytest.raises(ValueError, match="重排序"):
        reranker.rerank("query", [candidate], 1)

"""Retrieval reporting uses labelled sources, never the number of returned chunks."""

from types import SimpleNamespace

import pytest

from ragdb.application import evaluation
from ragdb.config import AppSettings, RerankSettings


def test_source_precision_hit_and_latency_with_duplicates_misses_and_negative(monkeypatch):
    rows = {
        "one": ["a", "a", "b", "x"],
        "two": ["b"],
        "unknown": ["x", "x"],
    }
    dataset = {"queries": [
        {"id": "1", "query": "one", "relevant": {"a": 1, "b": 1, "c": 1}},
        {"id": "2", "query": "two", "relevant": {"d": 1}},
        {"id": "3", "query": "unknown", "expect_no_answer": True},
    ]}
    ticks = iter((0., .002, 2., 2.011, 3., 3.004))
    monkeypatch.setattr(evaluation, "time", SimpleNamespace(perf_counter=lambda: next(ticks)))

    def search(query, _filters):
        return [SimpleNamespace(metadata={}, source_uri=source) for source in rows[query]]

    report = evaluation.evaluate(dataset, search, k=4)
    assert report["queries"][0]["precision"] == 2 / 4
    assert report["metrics"]["precision"] == .25
    assert report["metrics"]["hit_rate"] == .5
    assert report["metrics"]["recall"] == 1 / 3
    assert report["metrics_at_k"]["1"]["precision"] == .5
    assert report["metrics_at_k"]["3"]["precision"] == 1 / 3
    assert "precision" not in report["queries"][2]
    assert report["no_answer_queries"] == {"count": 1, "with_retrieved_results": 1}
    assert report["latency_ms"] == {"mean": 17 / 3, "p50": 4, "p95": 11}


def test_benchmark_accepts_pages_or_paragraphs_and_distinguishes_equal_manual_sources(tmp_path):
    dataset = {
        "documents": [
            {"id": "a", "text": "Alpha passage."},
            {"id": "b", "text": "Alpha passage."},
            {"id": "p", "format": "pdf", "pages": ["Alpha power source.", "Beta page."]},
            {"id": "w", "format": "docx", "paragraphs": ["Alpha documentation."]},
        ],
        "queries": [{"id": "q", "query": "Alpha", "relevant": {"a": 1, "b": 1}}],
    }
    report = evaluation.benchmark(dataset, AppSettings(_env_file=None), tmp_path, offline=True, k=5)
    assert set(report["index"]) == {"a", "b", "p", "w"}
    assert all(info["status"] == "created" for info in report["imports"].values())
    assert report["metrics"]["recall"] == 1


@pytest.mark.parametrize("invalid", ["", "   ", None, 4])
def test_invalid_document_ids_do_not_touch_output(tmp_path, invalid):
    dataset = {
        "documents": [{"id": invalid, "text": "empty"}, {"id": "a", "text": "valid"}],
        "queries": [{"id": "q", "query": "test", "relevant": {"a": 1}}],
    }
    with pytest.raises(ValueError, match="资料"):
        evaluation.benchmark(dataset, AppSettings(_env_file=None), tmp_path, offline=True)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("fail", [False, True])
def test_evaluation_closes_owned_adapters_on_success_and_failure(tmp_path, monkeypatch, fail):
    released = []

    class Provider(evaluation.OfflineEmbedding):
        def close(self):
            released.append("embedding")

    class Reranker:
        def __init__(self, *_):
            pass

        def close(self):
            released.append("rerank")

    def staged(*_args, **_kwargs):
        if fail:
            raise RuntimeError("query failed")
        return {}

    monkeypatch.setattr("ragdb.infrastructure.embeddings.create_embedding_provider", lambda _: Provider())
    monkeypatch.setattr("ragdb.runtime.CrossEncoderReranker", Reranker)
    monkeypatch.setattr(evaluation, "_staged_report", staged)
    settings = AppSettings(_env_file=None, rerank=RerankSettings(enabled=True, model="synthetic-rerank"))
    data = {"documents": [{"id": "d", "text": "new content"}],
            "queries": [{"id": "q", "query": "content", "relevant": {"d": 1}}]}
    if fail:
        with pytest.raises(RuntimeError, match="query failed"):
            evaluation.benchmark(data, settings, tmp_path)
    else:
        assert evaluation.benchmark(data, settings, tmp_path)["imports"]["d"]["status"] == "created"
    assert released == ["rerank", "embedding"]

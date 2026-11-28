import math
from types import SimpleNamespace

import pytest

from ragdb.application.evaluation import DiagnosticQuery, OfflineEmbedding, ranking_metrics, evaluate, benchmark
from ragdb.config import AppSettings, RerankSettings


def test_metrics_match_hand_calculated_ranking():
    metrics = ranking_metrics(["wrong", "b", "a"], {"a": 2, "b": 1}, 3)
    assert metrics["recall"] == 1
    assert metrics["mrr"] == .5
    assert metrics["ndcg"] == pytest.approx((1 / math.log2(3) + 3 / 2) / (3 + 1 / math.log2(3)))


def test_duplicate_chunks_do_not_inflate_source_metrics():
    assert ranking_metrics(["a", "a", "a"], {"a": 1, "b": 1}, 3)["recall"] == .5
    assert ranking_metrics([], {"a": 1}, 3) == {"recall": 0, "mrr": 0, "ndcg": 0}


@pytest.mark.parametrize("relevant", [{}, {"a": 0}, {"a": -1}, {"a": float("nan")}])
def test_invalid_labels_rejected(relevant):
    with pytest.raises(ValueError):
        ranking_metrics([], relevant, 3)


def test_threshold_failure_and_per_query_evidence():
    dataset = {"queries": [{"id": "q", "query": "test", "relevant": {"expected": 1}}]}
    result = evaluate(dataset, lambda *_: [SimpleNamespace(metadata={}, source_uri="wrong")])
    assert not result["passed"]
    assert result["queries"][0]["ranked_sources"] == ["wrong"]


def test_staged_diagnosis_and_no_answer_metrics_do_not_share_denominator():
    labels = ["absent", "missed", "cut_before_rerank", "reordered", "over_budget", "used"]
    index = {label: {"sqlite_chunks": 1, "keyword_chunks": 0, "vector_chunks": 1} for label in labels[1:]}
    dataset = {"queries": [
        {"id": "q1", "query": "evidence", "relevant": dict.fromkeys(labels, 1)},
        {"id": "q2", "query": "unanswerable", "expect_no_answer": True, "relevant": {}},
    ]}

    def chunks(ids):
        return [{"source": key, "chunk_id": key} for key in ids]

    def search(query, _filters):
        if query == "unanswerable":
            return DiagnosticQuery([], {name: [] for name in ("vector", "keyword", "fusion", "results", "evidence")}, {"vector": 1.0})
        hits = [SimpleNamespace(metadata={}, source_uri=key) for key in labels[-2:]]
        return DiagnosticQuery(hits, {
            "vector": chunks(labels[2:]), "keyword": [], "fusion": chunks(labels[2:]),
            "rerank_input": chunks(labels[3:]), "rerank": chunks(labels[4:]),
            "results": chunks(labels[4:]), "evidence": chunks(labels[5:]),
        }, {"vector": 3.0})

    report = evaluate(dataset, search, k=3, index=index)

    assert report["queries"][0]["diagnosis"] == dict(zip(labels, (
        "not_indexed", "not_recalled", "rerank_candidate_cutoff", "result_cutoff", "not_in_prompt", "in_prompt",
    ), strict=True))
    assert report["metrics"]["recall"] == 2 / 6
    assert report["metrics_at_k"]["1"]["recall"] == 1 / 6
    assert report["stage_recall"]["vector"] == 4 / 6
    assert report["stage_latency_ms"]["vector"] == {"mean": 2.0, "p95": 3.0}
    assert report["no_answer_queries"] == {"count": 1, "with_retrieved_results": 0, "with_prompt_evidence": 0,
                                          "with_keyword_candidates": 0}


@pytest.mark.parametrize("format_name", ["unknown", "../../private"])
def test_benchmark_rejects_unsupported_format_before_creating_library(tmp_path, format_name):
    dataset = {"documents": [{"id": "one", "format": format_name, "text": "test"}],
               "queries": [{"id": "q", "query": "test", "relevant": {"one": 1}}]}
    with pytest.raises(ValueError, match="格式"):
        benchmark(dataset, AppSettings(_env_file=None), tmp_path, offline=True)
    assert list(tmp_path.iterdir()) == []


def test_real_mode_shares_reranker_configuration_but_offline_does_not_load_models(tmp_path, monkeypatch):
    configured = []

    class Reranker:
        def __init__(self, model, batch_size):
            configured.append((model, batch_size))

        def rerank(self, _query, candidates, limit):
            return list(reversed(candidates))[:limit]

    monkeypatch.setattr("ragdb.runtime.CrossEncoderReranker", Reranker)
    monkeypatch.setattr("ragdb.infrastructure.embeddings.create_embedding_provider", lambda _: OfflineEmbedding())
    dataset = {"documents": [{"id": "a", "text": "SQLite query"}, {"id": "b", "text": "SQLite backup"}],
               "queries": [{"id": "q", "query": "SQLite", "relevant": {"b": 1}}]}
    settings = AppSettings(rerank=RerankSettings(enabled=True, model="test-reranker", candidate_count=2, batch_size=5))

    real = benchmark(dataset, settings, tmp_path / "real")
    offline = benchmark(dataset, settings, tmp_path / "offline", offline=True)

    assert configured == [("test-reranker", 5)]
    assert real["retrieval"]["reranker"] == "test-reranker"
    ranked = real["queries"][0]["ranked_chunks"]
    assert ranked["rerank"] == list(reversed(ranked["rerank_input"]))
    assert "rerank" not in offline["queries"][0]["ranked_chunks"]
    assert offline["retrieval"]["reranker"] is None

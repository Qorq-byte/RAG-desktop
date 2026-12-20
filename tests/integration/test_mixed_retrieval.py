"""Fixed synthetic pipeline regression. No chat model or external embedding service."""

from importlib.resources import files
import json
import os

from ragdb.application.evaluation import benchmark
from ragdb.config import AppSettings


def test_layered_mixed_retrieval_preserves_scope_and_negative_controls(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key in tuple(os.environ):
        if key.startswith("RAGDB_"):
            monkeypatch.delenv(key)
    dataset = files("ragdb").joinpath("evaluation_data/mixed_retrieval.json")
    data = json.loads(dataset.read_text(encoding="utf-8"))
    report = benchmark(data, AppSettings(_env_file=None), tmp_path, offline=True, k=3)

    assert report["dataset"] == "ragdb-mixed-retrieval-audit-v1"
    assert report["query_count"] == 22
    assert len(report["imports"]) == 15
    assert all(item["status"] == "created" for item in report["imports"].values())
    assert report["stage_recall"]["keyword"] >= .875
    assert report["metrics_at_k"]["3"]["recall"] >= .9375
    assert report["metrics_at_k"]["3"]["mrr"] >= .9375
    negatives = report["no_answer_queries"]
    assert negatives["count"] == 6
    assert negatives["with_keyword_candidates"] <= 1
    assert negatives["with_prompt_evidence"] <= 2

    rows = {row["id"]: row for row in report["queries"]}
    # Identical text in two independent files must survive de-duplication.
    # Their scores can tie, so compare source identities, not tie order.
    for name in ("duplicate", "duplicate_filtered", "course_scope"):
        row = rows[name]
        keyword_sources = {hit["source"] for hit in row["ranked_chunks"]["keyword"]}
        assert keyword_sources == set(row["relevant"])
        assert set(row["ranked_sources"]) >= keyword_sources
        if row.get("filters"):
            assert set(row["ranked_sources"]) == keyword_sources
    for name in ("unknown_flag", "unknown_code", "status_absent", "out_of_scope"):
        assert not rows[name]["ranked_chunks"]["keyword"]
        assert not rows[name]["ranked_chunks"]["evidence"]
    assert not rows["out_of_scope"]["ranked_sources"]

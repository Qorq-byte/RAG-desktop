"""Literal spans make wrong-section hits and invisible evidence measurable."""

from importlib.resources import files
import json

import pytest

from ragdb.application.evaluation import benchmark
from ragdb.config import AppSettings, ChatSettings


def test_location_labels_resolve_distinct_chunks_and_never_count_misses_as_hits(tmp_path):
    corpus = json.loads(files("ragdb").joinpath("evaluation_data/evidence_locations.json").read_text("utf8"))
    report = benchmark(corpus, AppSettings(_env_file=None), tmp_path, offline=True)
    assert report["query_count"] == 19
    assert report["no_answer_queries"]["count"] == 5
    metrics = report["chunk_metrics"]
    assert metrics["query_count"] == 14
    assert metrics["label_count"] == 16
    assert metrics["unresolved"] == 0
    assert metrics["recall_at_k"]["1"] < metrics["recall_at_k"]["10"]
    assert metrics["recall_at_k"]["3"] >= .70
    rows = {row["id"]: row for row in report["queries"]}
    assert len({item["ordinal"] for item in rows["steps"]["chunk_labels"]}) == 2
    assert "chunk_labels" not in rows["missing-code"]
    assert rows["incident"]["chunk_labels"][0]["ordinal"] == 2


def test_quote_must_reach_the_prompt_and_underlying_text_must_be_indexed(tmp_path):
    data = {
        "documents": [{"id": "one", "text": "Alpha guidance. " * 45 + "Final detail."}],
        "queries": [
            {"id": f"q{number}", "query": "Alpha guidance", "relevant": {"one": 1},
             "relevant_chunks": [{"source": "one", "quote": quote}]}
            for number, quote in enumerate(("Alpha guidance", "Final detail", "Missing section"))
        ],
    }
    settings = AppSettings(_env_file=None, chat=ChatSettings(evidence_character_budget=500))
    result = benchmark(data, settings, tmp_path, offline=True)
    assert result["metrics"]["recall"] == 1
    assert result["chunk_metrics"]["recall_at_k"]["3"] == 2 / 3
    assert result["chunk_metrics"]["prompt_quote_recall"] == 1 / 3
    assert result["chunk_metrics"]["complete_prompt_rate"] == 1 / 3
    assert result["chunk_metrics"]["unresolved"] == 1
    early, late, missing = (q["chunk_labels"][0] for q in result["queries"])
    assert early["in_prompt"] and not late["in_prompt"]
    assert early["rank"] == late["rank"] == 1
    assert missing["rank"] is None and missing["ordinal"] is None


@pytest.mark.parametrize("labels", [
    [{"source": "one", "quote": " "}],
    [{"source": "other", "quote": "common"}],
    [{"source": "one", "quote": "common"}],
    [{"source": "one", "quote": "First"}, {"source": "one", "quote": "start"}],
])
def test_ambiguous_or_invalid_labels_rejected(tmp_path, labels):
    data = {
        "documents": [{"id": "one", "format": "markdown",
                       "text": "# First\n\ncommon start\n\n# Second\n\ncommon end"}],
        "queries": [{"id": "q", "query": "start", "relevant": {"one": 1}, "relevant_chunks": labels}],
    }
    with pytest.raises(ValueError, match="片段"):
        benchmark(data, AppSettings(_env_file=None), tmp_path, offline=True)

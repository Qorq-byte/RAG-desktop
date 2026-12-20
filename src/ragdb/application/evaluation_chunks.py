"""Optional, exact chunk labels for the fixed-corpus and existing-library evaluators."""

from collections import defaultdict
import json
from statistics import mean


def validate_chunk_labels(query: dict, relevant: dict) -> None:
    if "relevant_chunks" not in query:
        return
    labels = query["relevant_chunks"]
    if not isinstance(labels, list) or not labels:
        raise ValueError("片段标注必须是非空列表。")
    keys = set()
    for label in labels:
        if not isinstance(label, dict):
            raise ValueError("每个片段需要 source 和 quote。")
        source, quote = label.get("source"), label.get("quote")
        if (not isinstance(source, str) or source not in relevant or
                not isinstance(quote, str) or not quote.strip() or (source, quote) in keys):
            raise ValueError("片段标注需指定相关来源，原文不能为空或重复。")
        keys.add((source, quote))


def _locate(connection, collection_id, by_source):
    """Keep only label matches. Do not copy library text into the report."""
    matches = {}
    records = connection.execute(
        """SELECT c.id, c.ordinal, c.text, s.metadata_json, s.uri
           FROM chunks c JOIN sources s ON c.source_id = s.id AND s.collection_id = c.collection_id
           WHERE c.collection_id = ? AND c.generation = s.current_generation
             AND c.source_content_hash = s.content_hash""", (str(collection_id),)
    )
    for chunk_id, ordinal, text, metadata, uri in records:
        source = str(json.loads(metadata).get("evaluation_id", uri))
        for quote in by_source.get(source, ()):
            start = text.find(quote)
            if start < 0:
                continue
            key = source, quote
            if key in matches:
                raise ValueError("同一来源的原文命中多个片段，请补充能唯一定位的上下文。")
            matches[key] = (chunk_id, ordinal, start + len(quote))
    return matches


def score_chunk_labels(dataset: dict, report: dict, connection, collection_id) -> None:
    """Match annotation spans to actual active IDs, then score raw chunk ranks.

    Multiple occurrences inside one chunk are fine. Ambiguity across chunks
    is rejected. Missing spans count as misses, including parse failures.
    """
    by_source = defaultdict(set)
    labels = {}
    for query in dataset["queries"]:
        if "relevant_chunks" in query:
            labels[query["id"]] = query["relevant_chunks"]
            for label in query["relevant_chunks"]:
                by_source[label["source"]].add(label["quote"])
    if not by_source:
        return

    matches = _locate(connection, collection_id, by_source)
    cutoffs = tuple(report["metrics_at_k"])
    rows = []
    unresolved = 0
    for row in report["queries"]:
        expected = labels.get(row["id"])
        if not expected:
            continue
        stages = row["ranked_chunks"]
        candidates = row.get("evaluated_chunk_ids")
        if candidates is None:
            candidates = [item["chunk_id"] for item in stages["results"]]
        ranks = {key: n for n, key in enumerate(dict.fromkeys(candidates), 1)}
        visible = {item["chunk_id"]: item["characters"] for item in stages["evidence"]}
        seen = set()
        locations = []
        for label in expected:
            source = label["source"]
            key, ordinal, end = matches.get((source, label["quote"]), (None, None, None))
            if key is None:
                unresolved += 1
            elif key in seen:
                raise ValueError("同一道题对同一片段重复计分，请只保留一处原文标注。")
            else:
                seen.add(key)
            locations.append({"source": source, "ordinal": ordinal, "chunk_id": key,
                              "rank": ranks.get(key),
                              "in_prompt": key in visible and visible[key] >= end})
        row["chunk_labels"] = locations
        row["chunk_recall_at_k"] = {
            k: sum(item["rank"] is not None and item["rank"] <= int(k) for item in locations) / len(locations)
            for k in cutoffs
        }
        row["prompt_quote_recall"] = sum(item["in_prompt"] for item in locations) / len(locations)
        rows.append(row)

    report["chunk_metrics"] = {
        "query_count": len(rows), "label_count": sum(len(row["chunk_labels"]) for row in rows),
        "unresolved": unresolved,
        "recall_at_k": {k: mean(row["chunk_recall_at_k"][k] for row in rows) for k in cutoffs},
        "prompt_quote_recall": mean(row["prompt_quote_recall"] for row in rows),
        "complete_prompt_rate": mean(row["prompt_quote_recall"] == 1 for row in rows),
    }

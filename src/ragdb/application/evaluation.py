"""Source-level ranked retrieval metrics and reproducible query reports."""

from collections import Counter
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import time

from ragdb.application.evaluation_chunks import score_chunk_labels, validate_chunk_labels
from ragdb.application.evidence import EvidencePolicy, select_evidence
from ragdb.application.resources import managed_adapter
from ragdb.domain.errors import RagdbError, StorageError
from ragdb.domain.models import SearchHit


@dataclass(frozen=True)
class DiagnosticQuery:
    hits: Sequence[SearchHit]
    ranked_chunks: dict[str, list[dict]]
    stage_latency_ms: dict[str, float]
    evidence_decision: dict | None = None


def ranking_metrics(ranked: list[str], relevant: dict[str, float], k: int) -> dict:
    if k < 1 or not relevant or any(not math.isfinite(v) or v <= 0 for v in relevant.values()):
        raise ValueError("K必须为正，且每条查询必须有正数相关性标注。")
    # Multiple chunks from one source must not inflate source-level relevance.
    unique = list(dict.fromkeys(ranked))[:k]
    gains = [relevant.get(key, 0.0) for key in unique]
    ideal = sorted(relevant.values(), reverse=True)[:k]
    dcg = sum((2 ** gain - 1) / math.log2(rank + 2) for rank, gain in enumerate(gains))
    idcg = sum((2 ** gain - 1) / math.log2(rank + 2) for rank, gain in enumerate(ideal))
    return {"recall": sum(key in relevant for key in unique) / len(relevant),
            "mrr": next((1 / (i + 1) for i, gain in enumerate(gains) if gain > 0), 0.0),
            "ndcg": dcg / idcg}


def _report_metrics(ranked: list[str], relevant: dict[str, float], k: int) -> dict:
    # Ranked has already been deduplicated. A short result list gets no
    # credit for unfilled slots. Negatives have a separate denominator.
    matched = sum(key in relevant for key in ranked[:k])
    return {**ranking_metrics(ranked, relevant, k),
            "precision": matched / k, "hit_rate": int(matched > 0)}


def _valid_ids(items: list[dict]) -> bool:
    if not isinstance(items, list) or not items:
        return False
    if not all(isinstance(item, dict) and isinstance(item.get("id"), str)
               and item["id"].strip() for item in items):
        return False
    return len({item["id"] for item in items}) == len(items)


def _labelled_queries(dataset: dict) -> list[tuple[dict, dict[str, float]]]:
    queries = dataset.get("queries", [])
    if not _valid_ids(queries):
        raise ValueError("评估集需要非空查询和唯一查询ID。")
    labelled = []
    for query in queries:
        if not isinstance(query.get("query"), str) or not query["query"].strip():
            raise ValueError("查询不能为空。")
        if not isinstance(query.get("relevant", {}), dict):
            raise ValueError("查询的 relevant 必须是资料标识到相关性的映射。")
        relevant = {key: float(value) for key, value in query.get("relevant", {}).items()}
        if query.get("expect_no_answer") is True:
            if relevant:
                raise ValueError("无答案题的 relevant 必须为空。")
        else:
            ranking_metrics([], relevant, 1)
        validate_chunk_labels(query, relevant)
        labelled.append((query, relevant))
    if not any(relevant for _, relevant in labelled):
        raise ValueError("检索评估至少需要一条有相关资料标注的题目。")
    return labelled


def _source_key(metadata, uri: str) -> str:
    return str(metadata.get("evaluation_id", uri))


def _latency_summary(values: Sequence[float]) -> dict[str, float]:
    ordered = sorted(values)
    return {"mean": statistics.mean(ordered), "p95": ordered[math.ceil(.95 * len(ordered)) - 1]}


def evaluate(dataset: dict, search, *, k=3, min_recall=.8, min_mrr=.75, index: dict | None = None) -> dict:
    if k < 1:
        raise ValueError("K必须为正。")
    cutoffs = sorted({1, 3, 5, 10, k})
    results, positives, negatives = [], [], []
    stage_recall, stage_times = {}, {}
    diagnoses = Counter()
    for query, relevant in _labelled_queries(dataset):
        started = time.perf_counter()
        result = search(query["query"], query.get("filters"))
        elapsed = (time.perf_counter() - started) * 1000
        traced = isinstance(result, DiagnosticQuery)
        hits = result.hits if traced else result
        ranked = list(dict.fromkeys(_source_key(hit.metadata, hit.source_uri) for hit in hits))
        row = {"id": query["id"], "query": query["query"],
            "ranked_sources": ranked[:k], "relevant": relevant,
            "latency_ms": round(elapsed, 3)}
        if query.get("filters"):
            row["filters"] = query["filters"]
        if relevant:
            row["metrics_at_k"] = {str(n): _report_metrics(ranked, relevant, n) for n in cutoffs}
            row.update(row["metrics_at_k"][str(k)])
            positives.append(row)
        else:
            row["expect_no_answer"] = True
            negatives.append(row)
        if traced:
            if "relevant_chunks" in query:
                row["evaluated_chunk_ids"] = [hit.chunk_id for hit in hits]
            row["ranked_chunks"] = result.ranked_chunks
            row["stage_latency_ms"] = result.stage_latency_ms
            if result.evidence_decision is not None:
                row["evidence_decision"] = result.evidence_decision
            for stage, duration in result.stage_latency_ms.items():
                stage_times.setdefault(stage, []).append(duration)
            if relevant:
                stage_sources = {name: {item["source"] for item in items}
                                 for name, items in result.ranked_chunks.items()}
                for name, labels in stage_sources.items():
                    stage_recall.setdefault(name, []).append(len(labels & relevant.keys()) / len(relevant))
                if index is not None:
                    row["diagnosis"] = {label: _diagnose(label, index, stage_sources) for label in relevant}
                    diagnoses.update(row["diagnosis"].values())
        results.append(row)
    metrics_at_k = {str(n): {metric: statistics.mean(row["metrics_at_k"][str(n)][metric] for row in positives)
                            for metric in ("recall", "mrr", "ndcg", "precision", "hit_rate")} for n in cutoffs}
    means = metrics_at_k[str(k)]
    digest = hashlib.sha256(json.dumps(dataset, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    latencies = [row["latency_ms"] for row in results]
    report = {"dataset": dataset.get("name", "custom"), "dataset_sha256": digest,
        "unit": "source (deduplicated in returned candidate order)", "k": k,
        "query_count": len(results), "metrics": means, "metrics_at_k": metrics_at_k,
        "latency_ms": {**_latency_summary(latencies), "p50": statistics.median(latencies)},
        "thresholds": {"recall": min_recall, "mrr": min_mrr},
        "passed": means["recall"] >= min_recall and means["mrr"] >= min_mrr,
        "queries": results}
    if stage_recall:
        report["stage_recall"] = {name: statistics.mean(values) for name, values in stage_recall.items()}
        report["stage_latency_ms"] = {name: _latency_summary(values) for name, values in stage_times.items()}
    if index is not None:
        report["index"] = index
        report["diagnosis_counts"] = dict(diagnoses)
    decisions = Counter(row["evidence_decision"]["reason"] for row in results if "evidence_decision" in row)
    if decisions:
        report["evidence_decision_counts"] = dict(decisions)
    if negatives:
        report["no_answer_queries"] = {"count": len(negatives),
            "with_retrieved_results": sum(bool(row["ranked_sources"]) for row in negatives)}
        if all("ranked_chunks" in row for row in negatives):
            report["no_answer_queries"]["with_prompt_evidence"] = sum(bool(row["ranked_chunks"]["evidence"]) for row in negatives)
            if all("keyword" in row["ranked_chunks"] for row in negatives):
                report["no_answer_queries"]["with_keyword_candidates"] = sum(
                    bool(row["ranked_chunks"]["keyword"]) for row in negatives
                )
    return report


def _diagnose(label: str, index: dict, stages: dict[str, set[str]]) -> str:
    coverage = index.get(label, {})
    if not (coverage.get("keyword_chunks") or coverage.get("vector_chunks")):
        return "not_indexed"
    if label not in stages["fusion"]:
        return "not_recalled"
    if "rerank_input" in stages and label not in stages["rerank_input"]:
        return "rerank_candidate_cutoff"
    if label not in stages["results"]:
        return "result_cutoff"
    if label not in stages["evidence"]:
        return "not_in_prompt"
    return "in_prompt"


def _index_coverage(database, collection_id, vectors) -> tuple[dict, str]:
    key = (str(collection_id),)
    with database.connect() as connection:
        connection.execute("BEGIN")
        chunks = connection.execute(
            """SELECT c.id, s.uri, s.metadata_json FROM chunks c JOIN sources s ON c.source_id = s.id
               WHERE c.collection_id = ? AND c.generation = s.current_generation
               AND c.source_content_hash = s.content_hash ORDER BY c.id""", key,
        ).fetchall()
        keywords = {row[0] for row in connection.execute(
            "SELECT chunk_id FROM chunks_fts WHERE collection_id = ?", key
        )}
    ids = [row["id"] for row in chunks]
    if ids and not (vectors.directory / "chroma.sqlite3").is_file():
        raise StorageError("活动向量数据库不存在，请先检查索引目录。")
    embedded = vectors.present_chunk_ids(collection_id, ids) if ids else set()
    coverage, snapshot = {}, []
    for row in chunks:
        chunk_id = row["id"]
        label = _source_key(json.loads(row["metadata_json"]), row["uri"])
        counts = coverage.setdefault(label, {"sqlite_chunks": 0, "keyword_chunks": 0, "vector_chunks": 0})
        counts["sqlite_chunks"] += 1
        has_keywords, has_vector = chunk_id in keywords, chunk_id in embedded
        counts["keyword_chunks"] += has_keywords
        counts["vector_chunks"] += has_vector
        snapshot.append((chunk_id, label, has_keywords, has_vector))
    digest = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False).encode()).hexdigest()
    return coverage, digest


def _staged_report(dataset, settings, database, collection, service, *, k, min_recall, min_mrr) -> dict:
    _labelled_queries(dataset)
    index, snapshot = _index_coverage(database, collection.id, service.vector_store)
    runtime_limit = service.result_top_k
    service.result_top_k = max(10, k, runtime_limit)
    provider = service.embedding_provider
    policy = EvidencePolicy.for_embedding(settings.chat, provider)

    def search(query, filters):
        traces = []
        hits = service.search(collection.id, query, filters, on_trace=traces.append)
        trace, = traces
        ranked_chunks = {stage: [{"source": _source_key(item.chunk.metadata, trace.sources[item.chunk.source_id].uri),
                                  "chunk_id": item.chunk.id} for item in candidates]
                         for stage, candidates in trace.stages.items()}
        visible = hits[:runtime_limit]
        ranked_chunks["results"] = [{"source": _source_key(hit.metadata, hit.source_uri), "chunk_id": hit.chunk_id,
                                     "semantic_score": hit.scores.semantic, "keyword_match": hit.scores.keyword is not None}
                                    for hit in visible]
        started = time.perf_counter()
        selection = select_evidence(visible, limit=settings.chat.evidence_limit,
                                    character_budget=settings.chat.evidence_character_budget,
                                    question=query, policy=policy)
        elapsed = {**trace.elapsed_ms, "evidence": (time.perf_counter() - started) * 1000}
        ranked_chunks["evidence"] = [{"source": _source_key(hit.metadata, hit.source_uri), "chunk_id": hit.chunk_id,
                                      "characters": len(text)} for hit, text in selection.excerpts]
        return DiagnosticQuery(hits, ranked_chunks, elapsed, {"reason": selection.reason,
                               "similarity_rejected": selection.similarity_rejected})

    report = evaluate(dataset, search, k=k, min_recall=min_recall, min_mrr=min_mrr, index=index)
    if any("relevant_chunks" in query for query in dataset["queries"]):
        with database.connect() as connection:
            score_chunk_labels(dataset, report, connection, collection.id)
    if _index_coverage(database, collection.id, service.vector_store)[1] != snapshot:
        raise StorageError("评估期间活动索引发生变化，请使用稳定的资料快照重试。")
    report["embedding"] = {"provider": provider.provider_name, "model": provider.model_name}
    report["index_snapshot_sha256"] = snapshot
    report["retrieval"] = {
        "vector_top_k": service.vector_top_k, "keyword_top_k": service.keyword_top_k,
        "keyword_match": settings.retrieval.keyword_match,
        "rrf_k": service.rrf_k, "result_top_k": runtime_limit, "evaluation_top_k": service.result_top_k,
        "reranker": settings.rerank.model if service.reranker is not None else None,
        "rerank_candidate_count": service.rerank_candidate_count if service.reranker is not None else None,
        "evidence_limit": settings.chat.evidence_limit, "evidence_character_budget": settings.chat.evidence_character_budget,
        "evidence_policy": settings.chat.evidence_policy, "evidence_min_semantic_score": policy.min_semantic_score,
    }
    return report


class OfflineEmbedding:
    """Character bigram hashing for repeatable pipeline smoke tests, not model quality."""
    provider_name = "local"
    model_name = "offline-bigram-256"

    def embed_texts(self, texts):
        result = []
        for text in texts:
            normalized = "".join(text.lower().split())
            vector = [0.] * 256
            for index in range(max(0, len(normalized) - 1)):
                digest = hashlib.sha256(normalized[index:index + 2].encode()).digest()
                vector[int.from_bytes(digest[:2], "little") % 256] += 1
            norm = math.sqrt(sum(value * value for value in vector)) or 1
            result.append([value / norm for value in vector])
        return result


def _ingest_benchmark_document(ingestion, collection, directory: Path, document: dict):
    """Materialize only synthetic benchmark content inside its isolated library."""
    kind = document.get("format", "text")
    metadata = {**document.get("metadata", {}), "evaluation_id": document["id"]}
    if kind == "text":
        return ingestion.ingest_text(collection, document["text"], title=document["id"],
                                     metadata=metadata, source_key=document["id"])
    if not re.fullmatch(r"[A-Za-z0-9_-]+", document["id"]):
        raise ValueError("文件评估资料 ID 只能包含字母、数字、下划线和连字符。")
    extension = {"markdown": ".md", "docx": ".docx", "pdf": ".pdf"}[kind]
    path = directory / f"{document['id']}{extension}"
    if kind == "markdown":
        path.write_text(document["text"], encoding="utf-8")
    elif kind == "docx":
        from docx import Document
        word = Document()
        word.add_heading(document["id"], level=1)
        for paragraph in document.get("paragraphs") or [document["text"]]:
            word.add_paragraph(paragraph)
        if rows := document.get("table"):
            table = word.add_table(rows=0, cols=len(rows[0]))
            for values in rows:
                cells = table.add_row().cells
                for cell, value in zip(cells, values):
                    cell.text = value
        word.save(path)
    else:
        import pymupdf
        with pymupdf.open() as pdf:
            for text in document.get("pages") or [document["text"]]:
                page = pdf.new_page()
                page.insert_text((72, 72), text)
            pdf.save(path)
    return ingestion.ingest_file(collection, path, metadata=metadata)


def benchmark(dataset, settings, directory: Path, *, offline=False, k=3, min_recall=.8, min_mrr=.75):
    from ragdb.application.ingestion import LocalIngestionService
    from ragdb.domain.enums import TaskItemStatus
    from ragdb.domain.models import Collection
    from ragdb.infrastructure.chunking import StructuredChunker
    from ragdb.infrastructure.database import (SQLiteDatabase, SQLiteCollectionRepository,
        SQLiteSourceRepository, SQLiteChunkRepository, SQLiteTaskRepository, SQLiteKeywordIndex, SQLiteGenerationRepository)
    from ragdb.infrastructure.embeddings import create_embedding_provider
    from ragdb.infrastructure.vectorstore import ChromaVectorStore
    from ragdb.runtime import build_search_service, parser_registry_for

    documents = dataset.get("documents", [])
    if not _valid_ids(documents):
        raise ValueError("基准评估需要唯一的非空资料集。")
    identifiers = {item["id"] for item in documents}
    if any(item.get("format", "text") not in {"text", "markdown", "docx", "pdf"} for item in documents):
        raise ValueError("评估资料格式只支持 text、markdown、docx 或 pdf。")
    if any(not relevant.keys() <= identifiers for _, relevant in _labelled_queries(dataset)):
        raise ValueError("查询标注引用了不存在的资料。")
    database = SQLiteDatabase(directory / "ragdb.sqlite3")
    database.initialize()
    collection = SQLiteCollectionRepository(database).create(Collection(name="isolated evaluation"))
    sources = SQLiteSourceRepository(database)
    keyword = SQLiteKeywordIndex(database)
    chunks = SQLiteChunkRepository(database)
    imports = {}
    with ExitStack() as stack:
        vectors = stack.enter_context(ChromaVectorStore(directory / "chroma", operation_scoped=True))
        provider = stack.enter_context(managed_adapter(
            OfflineEmbedding() if offline else create_embedding_provider(settings.embedding)
        ))
        ingestion = LocalIngestionService(sources, chunks, SQLiteTaskRepository(database),
            parser_registry_for(settings), StructuredChunker(settings.chunking), keyword, provider, vectors,
            SQLiteGenerationRepository(database, keyword.index_with_connection),
            batch_size=settings.embedding.batch_size)
        for document in documents:
            try:
                result = _ingest_benchmark_document(ingestion, collection, directory, document)
            except RagdbError as error:
                imports[document["id"]] = {"status": "failed", "error_type": type(error).__name__}
            else:
                imports[document["id"]] = {"status": result.status.value, "chunks": result.chunk_count}
                if result.status == TaskItemStatus.SKIPPED and result.message:
                    imports[document["id"]]["reason"] = result.message
        search = build_search_service(settings, database, provider, vectors, use_reranker=not offline)
        stack.enter_context(managed_adapter(search.reranker))
        report = _staged_report(dataset, settings, database, collection, search,
                                k=k, min_recall=min_recall, min_mrr=min_mrr)
    report["imports"] = imports
    failures = Counter(row["error_type"] for row in imports.values() if "error_type" in row)
    if failures:
        report["import_failures"] = dict(failures)
    if not report.get("index") and failures:
        report["passed"] = False
    report["scope"] = "offline pipeline smoke test" if offline else "fixed corpus model retrieval benchmark"
    return report


def evaluate_existing(dataset, settings, collection_name: str, *, k=3, min_recall=.8, min_mrr=.75):
    from ragdb.infrastructure.database import SQLiteCollectionRepository, SQLiteDatabase
    from ragdb.infrastructure.embeddings import create_embedding_provider
    from ragdb.runtime import active_embedding_context, build_search_service

    _labelled_queries(dataset)
    path = settings.storage.data_dir / settings.storage.sqlite_filename
    if not path.is_file():
        raise StorageError("当前账号的知识库数据库不存在。")
    database = SQLiteDatabase(path, read_only=True)
    collection = SQLiteCollectionRepository(database).get_by_name(collection_name)
    if collection is None:
        raise ValueError("集合不存在。")
    embedding, vectors, gate = active_embedding_context(settings, database)
    with vectors, managed_adapter(create_embedding_provider(embedding)) as provider:
        search = build_search_service(settings, database, provider, vectors, ensure_current=gate.ensure_current)
        with managed_adapter(search.reranker):
            report = _staged_report(dataset, settings, database, collection, search,
                                    k=k, min_recall=min_recall, min_mrr=min_mrr)
    report["scope"] = "existing library labelled queries"
    return report

"""Hybrid search orchestration."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import logging
from time import perf_counter
from uuid import UUID

from pydantic import JsonValue

from ragdb.domain.enums import RetrievalRoute
from ragdb.domain.errors import IndexConfigurationChangedError, StorageError
from ragdb.domain.models import RetrievedChunk, SearchHit, SearchScores, Source
from ragdb.domain.ports import EmbeddingProvider, KeywordIndex, Reranker, SourceRepository, VectorStore
from ragdb.infrastructure.retrieval.fusion import reciprocal_rank_fusion


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RetrievalTrace:
    sources: Mapping[UUID, Source]
    stages: Mapping[str, Sequence[RetrievedChunk]]
    elapsed_ms: Mapping[str, float]


class SearchService:
    def __init__(
        self,
        embedding_provider: EmbeddingProvider,
        vector_store: VectorStore,
        keyword_index: KeywordIndex,
        source_repository: SourceRepository,
        *,
        vector_top_k: int = 20,
        keyword_top_k: int = 20,
        result_top_k: int = 10,
        rrf_k: int = 60,
        reranker: Reranker | None = None,
        rerank_candidate_count: int = 20,
        ensure_current: Callable[[], None] | None = None,
        active_chunk_ids: Callable[[UUID, Sequence[str]], set[str]] | None = None,
    ) -> None:
        self.embedding_provider = embedding_provider
        self.vector_store = vector_store
        self.keyword_index = keyword_index
        self.source_repository = source_repository
        self.vector_top_k = vector_top_k
        self.keyword_top_k = keyword_top_k
        self.result_top_k = result_top_k
        self.rrf_k = rrf_k
        self.reranker = reranker
        self.rerank_candidate_count = rerank_candidate_count
        self.ensure_current = ensure_current
        self.active_chunk_ids = active_chunk_ids

    def search(
        self, collection_id: UUID, query: str, filters: Mapping[str, JsonValue] | None = None,
        *, on_trace: Callable[[RetrievalTrace], None] | None = None,
    ) -> Sequence[SearchHit]:
        query = query.strip()
        if not query:
            return []
        if self.ensure_current:
            self.ensure_current()
        sources = self._active_sources(collection_id)
        started = perf_counter()
        embeddings = self.embedding_provider.embed_texts([query])
        elapsed = {"embedding": (perf_counter() - started) * 1000, "vector": 0.0, "keyword": 0.0}
        if len(embeddings) != 1:
            raise RuntimeError("嵌入模型必须为单条查询返回一个向量")
        for _ in range(3):
            started = perf_counter()
            vectors = self._current_candidates(collection_id, sources, self.vector_top_k,
                lambda limit: self.vector_store.search(collection_id, embeddings[0], limit, filters))
            elapsed["vector"] += (perf_counter() - started) * 1000
            started = perf_counter()
            keywords = self._current_candidates(collection_id, sources, self.keyword_top_k,
                lambda limit: self.keyword_index.search(collection_id, query, limit, filters))
            elapsed["keyword"] += (perf_counter() - started) * 1000
            current = self._active_sources(collection_id)
            if sources == current:
                break
            sources = current
        else:
            raise StorageError("资料索引正在更新，请重新检索。")
        started = perf_counter()
        fused = reciprocal_rank_fusion([vectors, keywords], self.rrf_k)
        elapsed["fusion"] = (perf_counter() - started) * 1000
        stages = {"vector": vectors, "keyword": keywords, "fusion": fused}
        if self.reranker is not None and fused:
            candidates = fused[: self.rerank_candidate_count]
            started = perf_counter()
            ranked = self.reranker.rerank(query, candidates, self.result_top_k)
            elapsed["rerank"] = (perf_counter() - started) * 1000
            stages.update(rerank_input=candidates, rerank=ranked)
        else:
            ranked = fused[: self.result_top_k]
            if self.reranker is not None:
                stages.update(rerank_input=(), rerank=())
        vector_scores = {item.chunk.id: item.score for item in vectors}
        keyword_scores = {item.chunk.id: item.score for item in keywords}
        hits: list[SearchHit] = []
        for rank, item in enumerate(ranked, start=1):
            source = sources[item.chunk.source_id]
            routes = tuple(
                route for route, score in ((RetrievalRoute.VECTOR, vector_scores.get(item.chunk.id)), (RetrievalRoute.KEYWORD, keyword_scores.get(item.chunk.id))) if score is not None
            )
            hits.append(SearchHit(
                rank=rank, chunk_id=item.chunk.id, source_id=source.id,
                source_title=source.title, source_uri=source.uri, text=item.chunk.text,
                source_generation=item.chunk.generation,
                position=item.chunk.position, routes=routes,
                scores=SearchScores(semantic=vector_scores.get(item.chunk.id), keyword=keyword_scores.get(item.chunk.id), fusion=item.score),
                metadata=item.chunk.metadata,
            ))
        if self.ensure_current:
            self.ensure_current()
        if on_trace is not None:
            on_trace(RetrievalTrace(sources, stages, elapsed))
        logger.debug(
            "retrieval trace collection=%s candidates=%s elapsed_ms=%s",
            collection_id,
            {name: len(items) for name, items in stages.items()},
            {name: round(value, 3) for name, value in elapsed.items()},
        )
        return hits

    def _active_sources(self, collection_id: UUID) -> dict[UUID, Source]:
        sources = {source.id: source for source in self.source_repository.list_for_collection(collection_id)
                   if source.current_generation > 0}
        if not sources:
            return sources
        profile = (self.embedding_provider.provider_name, self.embedding_provider.model_name)
        if any((source.embedding_provider, source.embedding_model) != profile for source in sources.values()):
            raise IndexConfigurationChangedError(collection_id)
        return sources

    def _current_candidates(
        self, collection_id: UUID, sources: Mapping[UUID, Source], limit: int,
        retrieve: Callable[[int], Sequence[RetrievedChunk]],
    ) -> Sequence[RetrievedChunk]:
        if not sources or limit < 1:
            return []
        requested = limit
        while True:
            ranked = retrieve(requested)
            candidates = []
            for item in ranked:
                chunk = item.chunk
                source = sources.get(chunk.source_id)
                if (source is not None and chunk.collection_id == collection_id
                        and chunk.generation == source.current_generation
                        and chunk.source_content_hash == source.content_hash):
                    candidates.append(item)
            if self.active_chunk_ids and candidates:
                active = self.active_chunk_ids(collection_id, [item.chunk.id for item in candidates])
                candidates = [item for item in candidates if item.chunk.id in active]
            if len(candidates) >= limit or len(ranked) < requested:
                return candidates[:limit]
            # Staged or retired results must not consume the live route's top K.
            requested *= 2

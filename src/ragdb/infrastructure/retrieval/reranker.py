"""Optional, lazy cross-encoder reranker."""

from collections.abc import Callable, Sequence
from math import isfinite
from threading import Lock
from typing import Any

from ragdb.domain.enums import RetrievalRoute
from ragdb.domain.models import RetrievedChunk


class CrossEncoderReranker:
    def __init__(self, model_name: str, batch_size: int = 4, loader: Callable[[str], Any] | None = None) -> None:
        self.model_name, self.batch_size, self._loader, self._model = model_name, batch_size, loader, None
        self._model_lock = Lock()

    def close(self) -> None:
        with self._model_lock:
            model, self._model = self._model, None
        close = getattr(model, "close", None)
        if close is not None:
            close()

    def _get_model(self) -> Any:
        with self._model_lock:
            if self._model is None:
                if self._loader is None:
                    from sentence_transformers import CrossEncoder
                    self._loader = CrossEncoder
                self._model = self._loader(self.model_name)
            return self._model

    def rerank(self, query: str, candidates: Sequence[RetrievedChunk], limit: int) -> Sequence[RetrievedChunk]:
        if not candidates or limit < 1:
            return []
        raw = self._get_model().predict([(query, item.chunk.text) for item in candidates], batch_size=self.batch_size)
        try:
            scores = [float(value) for value in raw]
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError("重排序模型应为每条候选返回一个数值。") from exc
        if len(scores) != len(candidates) or not all(map(isfinite, scores)):
            raise ValueError("重排序模型返回的分数数量或数值无效。")
        # Stable sort preserves the fusion ranking for tied predictions.
        ordered = sorted(zip(candidates, scores, strict=True), key=lambda pair: -pair[1])[:limit]
        return [RetrievedChunk(chunk=item.chunk, score=score, route=RetrievalRoute.RERANKED) for item, score in ordered]

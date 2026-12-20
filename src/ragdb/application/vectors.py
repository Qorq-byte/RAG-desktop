"""Validation shared by incremental imports and full model rebuilds."""

from collections.abc import Sequence
import math

from ragdb.domain.errors import StorageError


def validate_vectors(
    vectors: Sequence[Sequence[float]], expected_count: int, *, dimension: int | None = None,
) -> int:
    """Check each batch before it enters the vector store, including across batches."""
    if not vectors or len(vectors) != expected_count or any(not vector for vector in vectors):
        raise StorageError("嵌入模型返回的向量数量或内容无效。")
    dimension = dimension or len(vectors[0])
    for vector in vectors:
        if len(vector) != dimension or any(
            isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            for value in vector
        ):
            raise StorageError("嵌入模型返回了维度不一致或非有限数值向量。")
    return dimension

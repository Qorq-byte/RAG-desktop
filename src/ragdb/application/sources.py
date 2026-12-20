"""Application service for inspecting and deleting imported sources."""

from collections.abc import Sequence
from contextlib import nullcontext
import sqlite3
from uuid import UUID

from ragdb.application.operation_guard import guarded_mutation
from ragdb.domain.errors import SourceNotFoundError, StorageError
from ragdb.domain.models import Collection, Source
from ragdb.domain.ports import SourceRepository
from ragdb.domain.ports import VectorStore


class SourceService:
    def __init__(self, repository: SourceRepository, vector_store: VectorStore | None = None, *, operation_gate=None) -> None:
        self.repository = repository
        self.vector_store = vector_store
        self.operation_gate = operation_gate

    def list_for_collection(self, collection: Collection) -> Sequence[Source]:
        return self.repository.list_for_collection(collection.id)

    def get(self, source_id: UUID) -> Source:
        source = self.repository.get(source_id)
        if source is None:
            raise SourceNotFoundError(source_id)
        return source

    @guarded_mutation
    def delete(self, source_id: UUID) -> Source:
        source = self.get(source_id)
        lease = self.operation_gate.source(source.collection_id, source.uri) if self.operation_gate is not None else nullcontext()
        with lease:
            source = self.get(source_id)
            try:
                if not self.repository.delete(source_id):
                    raise SourceNotFoundError(source_id)
            except sqlite3.Error as error:
                raise StorageError("资料删除失败，未清理向量。请检查数据库后重试。") from error
            # A committed delete makes every generation invisible to retrieval.
            # Remove abandoned staging records too when the adapter supports it.
            if self.vector_store is not None:
                cleanup = getattr(self.vector_store, "delete_stale_source_generations", None)
                try:
                    if cleanup is not None:
                        cleanup(source.collection_id, source.id, source.current_generation, current_chunk_ids=())
                    elif source.current_generation:
                        self.vector_store.delete_source_generation(source.collection_id, source.id, source.current_generation)
                except Exception:
                    raise StorageError("资料已删除，但部分向量可能残留。请重建索引并核查旧索引。") from None
            return source

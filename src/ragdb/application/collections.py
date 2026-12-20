"""Application service for knowledge collection management."""

from collections.abc import Sequence
import sqlite3

from ragdb.application.operation_guard import exclusive_mutation, guarded_mutation
from ragdb.domain.errors import CollectionNotFoundError, StorageError
from ragdb.domain.models import Collection
from ragdb.domain.ports import CollectionRepository, VectorStore


class CollectionService:
    def __init__(
        self,
        repository: CollectionRepository,
        vector_store: VectorStore,
        *, operation_gate=None,
    ) -> None:
        self.repository = repository
        self.vector_store = vector_store
        self.operation_gate = operation_gate

    @guarded_mutation
    def create(self, name: str, description: str | None = None) -> Collection:
        return self.repository.create(Collection(name=name, description=description))

    def list_all(self) -> Sequence[Collection]:
        return self.repository.list_all()

    def get_by_name(self, name: str) -> Collection:
        collection = self.repository.get_by_name(name)
        if collection is None:
            raise CollectionNotFoundError(name)
        return collection

    def delete_by_name(self, name: str) -> Collection:
        with exclusive_mutation(self.operation_gate):
            collection = self.get_by_name(name)
            try:
                if not self.repository.delete(collection.id):
                    raise CollectionNotFoundError(name)
            except sqlite3.Error as error:
                raise StorageError("集合删除失败，未清理向量。请检查数据库后重试。") from error

            # SQLite is the catalog of record. Only clean vectors after commit.
            try:
                self.vector_store.delete_collection(collection.id)
            except Exception:
                raise StorageError("集合已删除，但向量清理未完成。请在索引维护中核查残留数据。") from None
            return collection

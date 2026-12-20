"""Account paths, transactional migrations, and deletion ordering."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
from threading import Barrier
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ragdb.application.collections import CollectionService
from ragdb.application.sources import SourceService
from ragdb.auth import AuthError, AuthService, account_settings
from ragdb.config import AppSettings, AuthSettings, EmbeddingSettings, StorageSettings
from ragdb.domain.enums import SourceStatus, SourceType
from ragdb.domain.errors import StorageError
from ragdb.domain.models import Chunk, Collection, Source
from ragdb.infrastructure.database import (
    SQLiteChunkRepository,
    SQLiteCollectionRepository,
    SQLiteDatabase,
    SQLiteEmbeddingOperationGate,
    SQLiteEmbeddingProfileRepository,
    SQLiteKeywordIndex,
    SQLiteSourceRepository,
)
from ragdb.infrastructure.database.repository import embedding_profile_fingerprint
from ragdb.infrastructure.database.schema import SCHEMA_SQL, SCHEMA_VERSION, initialize_schema
from ragdb.infrastructure.vectorstore import ChromaVectorStore


@pytest.mark.parametrize("field", ["sqlite_filename", "chroma_directory"])
@pytest.mark.parametrize("path", [
    "", ".", "..", "../shared", r"sub\..\..\shared", "/shared", r"\shared",
    r"C:\shared", r"C:shared", r"\\host\share", "dir/.. /shared", "name:stream",
    "bad|name", "bad\nname", "con.txt",
])
def test_storage_names_cannot_escape_the_account_directory(field, path):
    with pytest.raises(ValidationError):
        StorageSettings(**{field: path})


def test_nested_storage_names_remain_scoped_and_keep_their_original_spelling(tmp_path):
    storage = StorageSettings(data_dir=tmp_path / "本机 资料", sqlite_filename="目录/索引.db",
                              chroma_directory="向量/数据")
    settings = AppSettings(storage=storage)
    first_id = uuid4()
    first = account_settings(settings, first_id).storage
    second = account_settings(settings, uuid4()).storage
    assert first.data_dir == storage.data_dir / "accounts" / str(first_id)
    assert first.sqlite_filename == second.sqlite_filename == storage.sqlite_filename
    assert first.chroma_directory == second.chroma_directory == storage.chroma_directory
    assert first.data_dir != second.data_dir
    assert not storage.data_dir.exists()


@pytest.mark.parametrize("redirect", [
    "account", "sqlite_filename", "chroma_directory", "logs", "profile.json", "profile-avatar.png", "cache",
])
def test_account_settings_refuses_existing_directory_alias_outside_account(tmp_path, monkeypatch, redirect):
    # Simulate a resolved junction without requiring Windows link privileges.
    user_id = uuid4()
    storage = StorageSettings(data_dir=tmp_path)
    account = tmp_path / "accounts" / str(user_id)
    alias = account if redirect == "account" else account / getattr(storage, redirect, redirect)
    resolve = Path.resolve

    def resolve_alias(path, *args, **kwargs):
        if path.is_relative_to(alias):
            return tmp_path / "accounts" / "other" / path.relative_to(alias)
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_alias)
    with pytest.raises(AuthError):
        account_settings(AppSettings(storage=storage), user_id)


@pytest.mark.parametrize(("file", "directory"), [
    ("db", "db"), ("db", "DB/vectors"), ("Chroma/CHROMA.sqlite3", "chroma"),
    ("logs/ragdb.log", "vectors"), ("profile.json", "vectors"),
])
def test_sqlite_catalog_never_collides_with_another_application_file(file, directory):
    with pytest.raises(ValidationError):
        StorageSettings(sqlite_filename=file, chroma_directory=directory)


@pytest.mark.parametrize("url", [
    "https://project.invalid:bad", "https://project.invalid:0", "https://[bad.host",
    "https://project.invalid?token=synthetic-private", "https://project.invalid#fragment",
    "https://bad host.invalid",
])
def test_auth_configuration_errors_never_echo_invalid_endpoints(url):
    with pytest.raises(AuthError) as error:
        auth = AuthService(AuthSettings(url=url, publishable_key="test"))
        auth.close()
    assert url not in str(error.value)
    assert "synthetic-private" not in str(error.value)


def test_concurrent_database_initialization_creates_schema_once(tmp_path):
    database = SQLiteDatabase(tmp_path / "new.sqlite3")
    start = Barrier(6)

    def initialize(_):
        start.wait(timeout=10)
        database.initialize()

    with ThreadPoolExecutor(max_workers=6) as executor:
        list(executor.map(initialize, range(6)))
    with database.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert connection.execute("SELECT COUNT(*) FROM embedding_operation_gate").fetchone()[0] == 1
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_interrupted_migration_rolls_back_all_steps_and_can_retry(tmp_path):
    database = SQLiteDatabase(tmp_path / "legacy.sqlite3")
    with database.connect() as connection:
        connection.executescript(SCHEMA_SQL)
        connection.execute("PRAGMA user_version = 1")
    collection = SQLiteCollectionRepository(database).create(Collection(name="旧库"))

    def deny_one_step(action, name, *_):
        if action == sqlite3.SQLITE_CREATE_TABLE and name == "active_embedding_profile":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    with database.connect() as connection:
        connection.set_authorizer(deny_one_step)
        with pytest.raises(StorageError):
            initialize_schema(connection)
    with database.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        assert not connection.execute("SELECT name FROM sqlite_master WHERE name = 'conversations'").fetchone()
    database.initialize()
    assert SQLiteCollectionRepository(database).get(collection.id) == collection


def test_v7_artifact_citations_migrate_atomically_without_inventing_excerpts(tmp_path):
    from ragdb.infrastructure.database.schema import _MIGRATIONS

    database = SQLiteDatabase(tmp_path / "legacy-v7.sqlite3")
    with database.connect() as connection:
        for script in _MIGRATIONS[:7]:
            connection.executescript(script)
        connection.execute("PRAGMA user_version = 7")
        connection.execute("INSERT INTO collections VALUES ('collection', '旧集合', NULL, 'now', 'now')")
        connection.execute("INSERT INTO learning_artifacts VALUES "
                           "('note', 'collection', 'summary', '旧摘要', '正文', 'local', 'test', 'now')")
        connection.execute("INSERT INTO artifact_citations VALUES "
                           "('note', 1, 'old-chunk', 'source', 2, '标题', 'manual://old', '{}')")
        assert "excerpt" not in {row[1] for row in connection.execute("PRAGMA table_info(artifact_citations)")}

    def deny_upgrade(action, _, name, *args):
        if action == sqlite3.SQLITE_ALTER_TABLE and name == "artifact_citations":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    with database.connect() as connection:
        connection.set_authorizer(deny_upgrade)
        with pytest.raises(StorageError):
            initialize_schema(connection)
    with database.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 7
        assert "excerpt" not in {row[1] for row in connection.execute("PRAGMA table_info(artifact_citations)")}
        assert connection.execute("SELECT chunk_id FROM artifact_citations").fetchone()[0] == "old-chunk"
    database.initialize()
    database.initialize()
    with database.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        row = connection.execute("SELECT chunk_id, source_generation, excerpt FROM artifact_citations").fetchone()
        assert tuple(row) == ("old-chunk", 2, None)
        assert connection.execute("PRAGMA foreign_key_check").fetchone() is None


@pytest.fixture
def indexed_source(tmp_path):
    db = SQLiteDatabase(tmp_path / "source.sqlite3")
    db.initialize()
    collection = SQLiteCollectionRepository(db).create(Collection(name="资料库"))
    source = SQLiteSourceRepository(db).create(Source(
        collection_id=collection.id, source_type=SourceType.TEXT, title="笔记",
        uri="file:///synthetic.txt", status=SourceStatus.READY, current_generation=1,
        content_hash="a" * 64,
    ))
    chunk = Chunk(id="current", collection_id=collection.id, source_id=source.id, generation=1,
                  ordinal=0, source_content_hash=source.content_hash,
                  text="test evidence", normalized_text="test evidence")
    SQLiteChunkRepository(db).add_many([chunk])
    SQLiteKeywordIndex(db).index([chunk])
    _, fingerprint, namespace = SQLiteEmbeddingProfileRepository(db).initialize(EmbeddingSettings())
    gate = SQLiteEmbeddingOperationGate(db, (fingerprint, namespace))
    with ChromaVectorStore(tmp_path / "vectors") as vectors:
        vectors.upsert([chunk], [[1.0, 0.0]])
        yield db, collection, source, chunk, gate, vectors


def test_sqlite_delete_failure_keeps_source_searchable(indexed_source):
    db, collection, source, chunk, gate, vectors = indexed_source
    with db.connect() as connection:
        connection.execute("CREATE TRIGGER delete_failure BEFORE DELETE ON sources "
                           "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END")
    service = SourceService(SQLiteSourceRepository(db), vectors, operation_gate=gate)
    with pytest.raises(StorageError):
        service.delete(source.id)
    assert service.get(source.id) == source
    assert vectors.has_chunks(collection.id, [chunk.id])
    assert SQLiteKeywordIndex(db).search(collection.id, "evidence", 1)[0].chunk.id == chunk.id


def test_source_delete_clears_orphan_generations_in_active_namespace(indexed_source):
    db, collection, source, chunk, gate, vectors = indexed_source
    retired = chunk.model_copy(update={"id": "orphan", "generation": 2})
    vectors.upsert([retired], [[0.0, 1.0]])
    repository = SQLiteSourceRepository(db)
    SourceService(repository, vectors, operation_gate=gate).delete(source.id)
    assert repository.get(source.id) is None
    assert not SQLiteKeywordIndex(db).search(collection.id, "evidence", 1)
    assert not vectors.present_chunk_ids(collection.id, [chunk.id, retired.id])


@pytest.mark.parametrize("kind", ["source", "collection"])
def test_cleanup_failure_reports_committed_catalog_deletion(indexed_source, monkeypatch, kind):
    db, collection, source, _, gate, vectors = indexed_source

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic private error")

    for method in ("delete_collection", "delete_stale_source_generations", "delete_source_generation"):
        monkeypatch.setattr(vectors, method, fail)
    with pytest.raises(StorageError, match="已删除") as exc:
        if kind == "source":
            SourceService(SQLiteSourceRepository(db), vectors, operation_gate=gate).delete(source.id)
        else:
            CollectionService(SQLiteCollectionRepository(db), vectors, operation_gate=gate).delete_by_name(collection.name)
    assert "private" not in str(exc.value)
    assert SQLiteSourceRepository(db).get(source.id) is None
    assert bool(SQLiteCollectionRepository(db).get(collection.id)) == (kind == "source")
    with gate.rebuild():
        pass


def test_collection_deletion_excludes_ingestion_and_checks_active_profile(indexed_source, monkeypatch):
    db, collection, _, chunk, gate, vectors = indexed_source
    repository = SQLiteCollectionRepository(db)
    service = CollectionService(repository, vectors, operation_gate=gate)
    with SQLiteEmbeddingOperationGate(db).ingestion():
        with pytest.raises(StorageError):
            service.delete_by_name(collection.name)
    assert repository.get(collection.id) == collection
    assert vectors.has_chunks(collection.id, [chunk.id])

    original = vectors.delete_collection

    def check_exclusivity(collection_id):
        with pytest.raises(StorageError):
            with SQLiteEmbeddingOperationGate(db).ingestion():
                pytest.fail("import admitted before vector deletion finished")
        original(collection_id)

    monkeypatch.setattr(vectors, "delete_collection", check_exclusivity)
    profiles = SQLiteEmbeddingProfileRepository(db)
    switched = EmbeddingSettings(local_model="new")
    profiles.activate(switched, embedding_profile_fingerprint(switched))
    with pytest.raises(StorageError, match="已切换"):
        service.delete_by_name(collection.name)
    profiles.activate(EmbeddingSettings(), "legacy")
    assert service.delete_by_name(collection.name).id == collection.id
    assert repository.get(collection.id) is None


def test_index_cleanup_checks_exact_active_ids_before_removing_any_old_index(indexed_source, tmp_path):
    from ragdb.application.index_maintenance import IndexMaintenanceService

    db, collection, _, chunk, _, active = indexed_source
    directory = tmp_path / "vectors"
    with ChromaVectorStore(directory, "b" * 64) as old:
        old.upsert([chunk], [[1.0, 0.0]])
        active.delete_source_generation(collection.id, chunk.source_id, chunk.generation)
        active.upsert([chunk.model_copy(update={"id": "wrong-id"})], [[1.0, 0.0]])
        service = IndexMaintenanceService(db, directory)
        with pytest.raises(StorageError, match="缺少活动"):
            service.clean(service.preview().preview_id)
        assert old.has_chunks(collection.id, [chunk.id])
        active.upsert([chunk], [[1.0, 0.0]])
        assert len(service.clean(service.preview().preview_id).deleted) == 1
        assert active.has_chunks(collection.id, [chunk.id])


def test_index_cleanup_rejects_partial_active_generation_mismatch(indexed_source, tmp_path):
    from ragdb.application.index_maintenance import IndexMaintenanceService

    db, collection, _, chunk, _, _ = indexed_source
    other = chunk.model_copy(update={"id": "mismatched", "ordinal": 1, "source_content_hash": "b" * 64})
    SQLiteChunkRepository(db).add_many([other])
    directory = tmp_path / "vectors"
    with ChromaVectorStore(directory, "b" * 64) as old:
        old.upsert([chunk], [[1.0, 0.0]])
        service = IndexMaintenanceService(db, directory)
        with pytest.raises(StorageError, match="活动切片"):
            service.clean(service.preview().preview_id)
        assert old.has_chunks(collection.id, [chunk.id])

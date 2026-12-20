"""Round-trip archives through the real account path resolver and both entry points."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from zipfile import ZipFile

import pytest
from typer.testing import CliRunner

import ragdb.cli as cli
from ragdb.application.backup import BackupService
from ragdb.auth import account_settings
from ragdb.config import AppSettings, AuthSettings, StorageSettings, load_settings
from ragdb.domain.enums import ArtifactType, SourceStatus, SourceType
from ragdb.domain.errors import ConflictError, StorageError
from ragdb.domain.models import ArtifactCitation, Chunk, Collection, LearningArtifact, Source
from ragdb.infrastructure.database import (
    SQLiteArtifactRepository,
    SQLiteChunkRepository,
    SQLiteCollectionRepository,
    SQLiteDatabase,
    SQLiteEmbeddingProfileRepository,
    SQLiteKeywordIndex,
    SQLiteSourceRepository,
)
from ragdb.infrastructure.vectorstore import ChromaVectorStore


@pytest.fixture(scope="module")
def original(tmp_path_factory):
    root = tmp_path_factory.mktemp("backup_integrity")
    settings = AppSettings(
        storage=StorageSettings(data_dir=root / "library"),
        auth=AuthSettings(url="https://archived.example", publishable_key="old-project"),
    )
    service = BackupService(settings)
    db = service.database
    db.initialize()
    SQLiteEmbeddingProfileRepository(db).initialize(settings.embedding)
    collection = SQLiteCollectionRepository(db).create(Collection(name="恢复资料"))
    source = SQLiteSourceRepository(db).create(Source(
        collection_id=collection.id, source_type=SourceType.MANUAL_TEXT,
        title="合成笔记", uri="manual://backup", status=SourceStatus.READY, current_generation=1,
        content_hash="a" * 64, embedding_provider="local", embedding_model=settings.embedding.local_model,
    ))
    chunk = Chunk(id="live", collection_id=collection.id, source_id=source.id, generation=1,
                  ordinal=0, source_content_hash=source.content_hash,
                  text="synthetic evidence", normalized_text="synthetic evidence")
    SQLiteChunkRepository(db).add_many([chunk])
    SQLiteKeywordIndex(db).index([chunk])
    with ChromaVectorStore(service.chroma) as store:
        store.upsert([chunk], [[1.0, 0.0]])
    archive = root / "original.zip"
    service.create(archive)
    return archive


def _rewrite_archive(original, destination, change):
    with ZipFile(original) as source:
        manifest = json.loads(source.read("manifest.json"))
        payloads = {name: source.read(name) for name in manifest["files"]}
    change(manifest, payloads)
    manifest["files"] = {key: hashlib.sha256(data).hexdigest() for key, data in payloads.items()}
    with ZipFile(destination, "w") as output:
        for name, data in payloads.items():
            output.writestr(name, data)
        output.writestr("manifest.json", json.dumps(manifest))
    return destination


def _assert_scoped_restore(config_path: Path, user_id, auth):
    settings = load_settings(config_path, config_path.parent / "missing.env")
    assert settings.auth == auth
    assert settings.storage.data_dir == config_path.parent
    assert not (config_path.parent / "ragdb.sqlite3").exists()
    data_dir = account_settings(settings, user_id).storage.data_dir
    db = SQLiteDatabase(data_dir / "ragdb.sqlite3", read_only=True)
    collection, = SQLiteCollectionRepository(db).list_all()
    assert collection.name == "恢复资料"
    assert SQLiteKeywordIndex(db).search(collection.id, "evidence", 1)[0].chunk.id == "live"
    with ChromaVectorStore(data_dir / "chroma") as store:
        assert store.search(collection.id, [1.0, 0.0], 1)[0].chunk.id == "live"


@pytest.mark.real_auth
def test_cli_restore_then_reopen_with_returned_config_uses_verified_account(original, tmp_path, monkeypatch):
    # Keep account_settings real. Only the remote session is a test double.
    monkeypatch.chdir(tmp_path)
    identity = SimpleNamespace(user_id=uuid4())
    auth = AuthSettings(url="https://current.example", publishable_key="current-project")
    current = tmp_path / "current.toml"
    current.write_text("[auth]\nurl='https://current.example'\npublishable_key='current-project'\n",
                       encoding="utf-8")
    monkeypatch.setattr(cli, "AuthService", lambda _: SimpleNamespace(restore=lambda: identity, close=lambda: None))
    runner = CliRunner()
    restored = runner.invoke(cli.app, ["--config", str(current), "backup", "restore",
                                       str(original), str(tmp_path / "恢复 目录")])
    assert restored.exit_code == 0, restored.output
    config = Path(json.loads(restored.output)["config"])
    args = ["--config", str(config), "collection", "list"]
    first = runner.invoke(cli.app, args)
    assert first.exit_code == 0 and "恢复资料" in first.output
    _assert_scoped_restore(config, identity.user_id, auth)
    identity.user_id = uuid4()
    second = runner.invoke(cli.app, args)
    assert second.exit_code == 0 and "暂无知识集合" in second.output


def test_desktop_restore_captures_session_before_starting_task(original, tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QThreadPool, Qt
    from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMainWindow
    from ragdb.desktop.backup_widget import BackupWidget

    app = QApplication.instance() or QApplication([])
    host = QMainWindow()
    host.session = SimpleNamespace(user_id=uuid4())
    auth = AuthSettings(url="https://current.example", publishable_key="current-project")
    widget = BackupWidget(SimpleNamespace(settings=AppSettings(auth=auth)))
    host.setCentralWidget(widget)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(original), ""))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("gui", True))
    try:
        widget.restore_button.click()
        assert widget.busy
        assert QThreadPool.globalInstance().waitForDone(15000)
        app.processEvents()
        assert not widget.busy
        assert "恢复完成" in widget.feedback.text()
        assert widget.feedback.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByKeyboard
        _assert_scoped_restore(tmp_path / "gui" / "config.toml", host.session.user_id, auth)
    finally:
        host.close()
        host.deleteLater()
        app.processEvents()


def test_unscoped_restore_ignores_archived_auth_and_api_keys(original, tmp_path):
    with ZipFile(original) as package:
        assert "auth" not in json.loads(package.read("settings.json"))

    def change(_, payloads):
        values = json.loads(payloads["settings.json"])
        values["auth"] = {"url": "https://archived.example", "publishable_key": "old-project"}
        values["chat"]["cloud_api_key"] = "synthetic-secret"
        values["embedding"]["cloud_api_key"] = "synthetic-secret"
        values["storage"]["sqlite_filename"] = "unrelated.sqlite3"
        payloads["settings.json"] = json.dumps(values).encode()

    archive = _rewrite_archive(original, tmp_path / "legacy.zip", change)
    config = BackupService.restore(archive, tmp_path / "legacy")
    text = config.read_text(encoding="utf-8")
    assert "cloud_api_key" not in text and "synthetic-secret" not in text
    assert "archived.example" not in text and "old-project" not in text
    settings = load_settings(config, tmp_path / "missing.env")
    assert settings.auth == AuthSettings()
    assert (config.parent / settings.storage.sqlite_filename).is_file()


def test_restore_batches_vectors_without_filling_missing_fields(original, tmp_path, monkeypatch):
    from chromadb.api.models.Collection import Collection as ChromaCollection
    from ragdb.infrastructure.vectorstore.clients import close_client, open_client

    def add_legacy_rows(manifest, payloads):
        item, = manifest["collections"]
        rows = [
            {"id": f"extra-{i}", "embedding": [1.0, 0.0], "document": None, "metadata": None}
            for i in range(8)
        ]
        rows.extend([
            {"id": "doc", "embedding": [0.0, 1.0], "document": "only text", "metadata": None},
            {"id": "data", "embedding": [0.0, 1.0], "document": None, "metadata": {"x": 1}},
        ])
        item["count"] += len(rows)
        payloads[item["file"]] += b"".join(json.dumps(row).encode() + b"\n" for row in rows)

    batches = []
    add = ChromaCollection.add

    def track(collection, **kwargs):
        batches.append(len(kwargs["ids"]))
        return add(collection, **kwargs)

    monkeypatch.setattr(ChromaCollection, "add", track)
    archive = _rewrite_archive(original, tmp_path / "mixed.zip", add_legacy_rows)
    config = BackupService.restore(archive, tmp_path / "mixed")
    client = open_client(config.parent / "chroma")
    try:
        collection, = client.list_collections()
        records = collection.get(include=["documents", "metadatas"])
        fields = dict(zip(records["ids"], zip(records["documents"], records["metadatas"])))
        assert fields["extra-7"] == (None, None)
        assert fields["doc"] == ("only text", None)
        assert fields["data"] == (None, {"x": 1})
        assert fields["live"][0] == "synthetic evidence"
        assert sum(batches) == 11 and max(batches) > 1
    finally:
        close_client(client)


def test_count_preserving_write_failure_never_publishes_restored_data(original, tmp_path, monkeypatch):
    from chromadb.api.models.Collection import Collection as ChromaCollection

    add = ChromaCollection.add

    def write_wrong_ids(collection, **kwargs):
        kwargs["ids"] = [f"different-{key}" for key in kwargs["ids"]]
        return add(collection, **kwargs)

    monkeypatch.setattr(ChromaCollection, "add", write_wrong_ids)
    destination = tmp_path / "incorrect-id"
    with pytest.raises(StorageError, match="向量"):
        BackupService.restore(original, destination)
    assert not destination.exists()


def test_snapshot_citations_survive_reopen_even_without_current_source(tmp_path):
    service = BackupService(AppSettings(storage=StorageSettings(data_dir=tmp_path / "snapshot")))
    service.database.initialize()
    collection = SQLiteCollectionRepository(service.database).create(Collection(name="历史资料"))
    artifact = LearningArtifact(collection_id=collection.id, artifact_type=ArtifactType.SUMMARY,
                                title="摘要", content="内容 [1]", provider="local", model="test")
    citation = ArtifactCitation(
        artifact_id=artifact.id, display_index=1, chunk_id="retired", source_id=uuid4(),
        source_generation=3, source_title="标题", source_uri="manual://old", excerpt="三代原文",
    )
    SQLiteArtifactRepository(service.database).create(artifact, [citation])
    archive = tmp_path / "with-excerpt.zip"
    service.create(archive)
    config = BackupService.restore(archive, tmp_path / "reopened")
    restored = SQLiteDatabase(config.parent / "ragdb.sqlite3", read_only=True)
    assert SQLiteArtifactRepository(restored).get(artifact.id) == artifact
    assert SQLiteArtifactRepository(restored).list_citations(artifact.id) == [citation]
    with restored.connect() as connection:
        assert tuple(connection.execute(
            "SELECT chunk_id, source_generation, excerpt FROM artifact_citations"
        ).fetchone()) == ("retired", 3, "三代原文")


@pytest.mark.parametrize("section", ["embedding", "chat"])
def test_invalid_inactive_endpoint_cannot_leak_credentials_into_backup(tmp_path, section):
    settings = AppSettings(storage=StorageSettings(data_dir=tmp_path))
    getattr(settings, section).cloud_base_url = "https://cloud.invalid/v1?token=synthetic-private"
    service = BackupService(settings)
    service.database.initialize()
    destination = tmp_path / "unsafe.zip"
    with pytest.raises(StorageError) as error:
        service.create(destination)
    assert "synthetic-private" not in str(error.value)
    assert not destination.exists()


def test_restore_retries_transient_windows_sharing_error_before_publication(original, tmp_path, monkeypatch):
    destination = tmp_path / "release"
    attempts = []
    rename = Path.rename

    def release_after_close(path, target):
        if target == destination:
            attempts.append(path)
            if len(attempts) == 1:
                error = PermissionError("synthetic handle")
                error.winerror = 5
                raise error
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", release_after_close)
    config = BackupService.restore(original, destination)
    assert config.is_file()
    assert len(attempts) == 2


def test_restore_never_writes_to_destination_created_during_retry(original, tmp_path, monkeypatch):
    destination = tmp_path / "reserved"
    calls = []

    def block(path, target):
        assert target == destination
        calls.append(path)
        target.mkdir()
        (target / "keep.txt").write_text("existing", encoding="utf-8")
        error = PermissionError("synthetic handle")
        error.winerror = 32
        raise error

    monkeypatch.setattr(Path, "rename", block)
    with pytest.raises(ConflictError):
        BackupService.restore(original, destination)
    assert len(calls) == 1
    assert [path.name for path in destination.iterdir()] == ["keep.txt"]
    assert (destination / "keep.txt").read_text(encoding="utf-8") == "existing"


def test_creation_never_publishes_inconsistent_current_record(original, tmp_path):
    config = BackupService.restore(original, tmp_path / "working")
    backup = BackupService(load_settings(config, tmp_path / "no.env"))
    with backup.database.connect() as connection:
        connection.execute("UPDATE chunks SET text = 'inconsistent content' WHERE id = 'live'")
    destination = tmp_path / "inconsistent.zip"
    with pytest.raises(StorageError, match="正文"):
        backup.create(destination)
    assert not destination.exists()
    with backup.database.connect() as connection:
        assert connection.execute("SELECT rebuild_active FROM embedding_operation_gate").fetchone()[0] == 0


@pytest.mark.parametrize("fault", ["absent", "stale", "wrong_terms", "duplicate"])
def test_restore_repairs_only_the_copy_of_a_missing_or_stale_keyword_index(original, tmp_path, fault):
    catalog = SQLiteDatabase(tmp_path / "before.sqlite3")

    def change(_, payloads):
        catalog.path.write_bytes(payloads["library.sqlite3"])
        with catalog.connect() as connection:
            if fault == "absent":
                connection.execute("DELETE FROM chunks_fts")
            elif fault == "stale":
                connection.execute("UPDATE chunks_fts SET text = 'old edition', search_text = 'old edition'")
            elif fault == "wrong_terms":
                connection.execute("UPDATE chunks_fts SET search_text = 'old edition'")
            else:
                connection.execute("INSERT INTO chunks_fts SELECT * FROM chunks_fts")
        payloads["library.sqlite3"] = catalog.path.read_bytes()

    archive = _rewrite_archive(original, tmp_path / "keywords.zip", change)
    before, before_archive = catalog.path.read_bytes(), archive.read_bytes()
    config = BackupService.restore(archive, tmp_path / "repaired")
    restored = SQLiteDatabase(config.parent / "ragdb.sqlite3", read_only=True)
    collection, = SQLiteCollectionRepository(restored).list_all()
    keywords = SQLiteKeywordIndex(restored)
    hit, = keywords.search(collection.id, "evidence", 2)
    assert hit.chunk.id == "live" and hit.chunk.text == "synthetic evidence"
    assert not keywords.search(collection.id, "edition", 2)
    with restored.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == 1
    assert catalog.path.read_bytes() == before
    assert archive.read_bytes() == before_archive


def test_legacy_sqlite_schema_is_upgraded_only_in_the_temporary_copy(original, tmp_path):
    from ragdb.infrastructure.database.schema import SCHEMA_SQL, SCHEMA_VERSION

    def change(_, payloads):
        database = SQLiteDatabase(tmp_path / "legacy.sqlite3")
        with database.connect() as connection:
            connection.executescript(SCHEMA_SQL)
            connection.execute("PRAGMA user_version = 1")
        SQLiteCollectionRepository(database).create(Collection(name="旧版资料"))
        payloads["library.sqlite3"] = database.path.read_bytes()

    archive = _rewrite_archive(original, tmp_path / "legacy.zip", change)
    before = archive.read_bytes()
    assert BackupService.verify(archive)["valid"]
    restored = BackupService.restore(archive, tmp_path / "restored")
    db = SQLiteDatabase(restored.parent / "ragdb.sqlite3", read_only=True)
    with db.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert SQLiteCollectionRepository(db).list_all()[0].name == "旧版资料"
    assert archive.read_bytes() == before
    with SQLiteDatabase(tmp_path / "legacy.sqlite3", read_only=True).connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1


def test_v7_backup_preserves_pre_upgrade_library_and_upgrades_restored_copy(tmp_path):
    from ragdb.infrastructure.database.schema import _MIGRATIONS, SCHEMA_VERSION

    service = BackupService(AppSettings(storage=StorageSettings(data_dir=tmp_path)))
    with service.database.connect() as connection:
        for script in _MIGRATIONS[:7]:
            connection.executescript(script)
        connection.execute("PRAGMA user_version = 7")
    collection = SQLiteCollectionRepository(service.database).create(Collection(name="旧版工作台"))
    archive = tmp_path / "unmodified-v7.zip"
    service.create(archive)
    assert BackupService.verify(archive)["valid"]
    config = BackupService.restore(archive, tmp_path / "migrated")
    with ZipFile(archive) as package:
        snapshot = SQLiteDatabase(tmp_path / "saved-v7.sqlite3")
        snapshot.path.write_bytes(package.read("library.sqlite3"))
    for database in (service.database, snapshot):
        with database.connect() as connection:
            assert connection.execute("PRAGMA user_version").fetchone()[0] == 7
            assert "excerpt" not in {r[1] for r in connection.execute("PRAGMA table_info(artifact_citations)")}
    restored = SQLiteDatabase(config.parent / "ragdb.sqlite3", read_only=True)
    with restored.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert "excerpt" in {r[1] for r in connection.execute("PRAGMA table_info(artifact_citations)")}
    assert SQLiteCollectionRepository(restored).get(collection.id) == collection


@pytest.mark.parametrize("statement", [
    "DROP TABLE conversations", "DROP TABLE chunks_fts",
    "DROP TRIGGER chunks_after_delete_fts",
    "DELETE FROM embedding_operation_gate", "PRAGMA user_version = 999",
])
def test_consistent_but_unusable_sqlite_is_refused_before_restore(original, tmp_path, statement):
    def change(_, payloads):
        database = SQLiteDatabase(tmp_path / "corrupt.sqlite3")
        database.path.write_bytes(payloads["library.sqlite3"])
        with database.connect() as connection:
            connection.execute(statement)
        payloads["library.sqlite3"] = database.path.read_bytes()

    archive = _rewrite_archive(original, tmp_path / "corrupt.zip", change)
    destination = tmp_path / "rejected"
    with pytest.raises(StorageError):
        BackupService.verify(archive)
    with pytest.raises(StorageError):
        BackupService.restore(archive, destination)
    assert not destination.exists()


def test_archive_rejects_a_credential_in_the_active_sqlite_profile(original, tmp_path):
    def change(_, payloads):
        database = SQLiteDatabase(tmp_path / "profile.sqlite3")
        database.path.write_bytes(payloads["library.sqlite3"])
        with database.connect() as connection:
            profile = json.loads(connection.execute("SELECT settings_json FROM active_embedding_profile").fetchone()[0])
            profile["cloud_api_key"] = "synthetic-secret"
            connection.execute("UPDATE active_embedding_profile SET settings_json = ?", (json.dumps(profile),))
        payloads["library.sqlite3"] = database.path.read_bytes()

    archive = _rewrite_archive(original, tmp_path / "secret.zip", change)
    with pytest.raises(StorageError) as exc:
        BackupService.verify(archive)
    assert "synthetic-secret" not in str(exc.value)
    with pytest.raises(StorageError):
        BackupService.restore(archive, tmp_path / "secret")
    assert not (tmp_path / "secret").exists()


@pytest.mark.parametrize("fault", [
    "wrong_count", "missing_collection", "wrong_id", "duplicate_id", "invalid_vector", "bad_dimension",
    "wrong_generation", "missing_document", "bad_storage", "malformed_collection", "repeated_file",
    "invalid_metadata",
])
def test_invalid_but_checksummed_archives_never_verify_or_publish(original, tmp_path, fault):
    def change(manifest, payloads):
        item, = manifest["collections"]
        key = item["file"]
        row = json.loads(payloads[key])
        if fault == "wrong_count":
            item["count"] += 1
        elif fault == "missing_collection":
            manifest["collections"] = []
            del payloads[key]
        elif fault == "repeated_file":
            manifest["collections"].append({**item, "name": "second"})
        elif fault == "malformed_collection":
            manifest["collections"] = [None]
        elif fault == "bad_storage":
            values = json.loads(payloads["settings.json"])
            values["storage"]["chroma_directory"] = "../outside"
            payloads["settings.json"] = json.dumps(values).encode()
        elif fault in ("bad_dimension", "duplicate_id"):
            item["count"] += 1
            if fault == "bad_dimension":
                row.update(id="different", embedding=[1.0])
            payloads[key] += json.dumps(row).encode() + b"\n"
        else:
            if fault == "wrong_id":
                row["id"] = "unrelated"
            elif fault == "invalid_vector":
                row["embedding"] = [float("nan"), 0.0]
            elif fault == "wrong_generation":
                row["metadata"]["generation"] += 1
            elif fault == "invalid_metadata":
                row["metadata"]["invalid"] = {"nested": "synthetic-private"}
            elif fault == "missing_document":
                row["document"] = None
            payloads[key] = json.dumps(row).encode() + b"\n"

    bad = _rewrite_archive(original, tmp_path / "incomplete.zip", change)
    with pytest.raises(StorageError):
        BackupService.verify(bad)
    destination = tmp_path / "not-published"
    with pytest.raises(StorageError):
        BackupService.restore(bad, destination)
    assert not destination.exists()

"""Versioned logical library archives with non-destructive restore."""

from contextlib import closing
import hashlib
from itertools import groupby, islice
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time
from urllib.parse import urlsplit
from uuid import UUID
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED
from zlib import error as ZlibError

from chromadb.api.types import validate_metadata
from chromadb.errors import ChromaError
import tomlkit

from ragdb.application.index_maintenance import active_chunk_ids
from ragdb.application.model_settings import ModelSettingsService
from ragdb.auth import account_directory
from ragdb.config import AppSettings, AuthSettings, ChatSettings, EmbeddingSettings, StorageSettings
from ragdb.domain.errors import ConflictError, StorageError
from ragdb.infrastructure.database import (
    SQLiteDatabase, SQLiteEmbeddingOperationGate, SQLiteEmbeddingProfileRepository, SQLiteKeywordIndex,
)
from ragdb.infrastructure.database.fts import normalize_for_fts
from ragdb.infrastructure.database.repository import _chunk_from_row
from ragdb.infrastructure.database.schema import SCHEMA_VERSION, verify_library_schema
from ragdb.infrastructure.vectorstore.clients import open_client, close_client
from ragdb.infrastructure.vectorstore.chroma_store import ChromaVectorStore, _chunk_from_chroma
from ragdb.infrastructure.vectorstore.query import read_collection


def _hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, default=lambda item: item.tolist()), encoding="utf-8")


def _validate_model(settings: ChatSettings | EmbeddingSettings) -> None:
    try:
        ModelSettingsService.validate_candidate(settings, require_key=False)
        # Inactive endpoints also travel in the archive. Never export tokens
        # embedded in URL userinfo or query strings for an unused provider.
        for name in type(settings).model_fields:
            if name.endswith("_base_url"):
                parsed = urlsplit(getattr(settings, name))
                if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
                    raise ValueError
    except ValueError:
        raise StorageError("模型配置无效，请检查模型名称及各服务地址，移除地址内的凭据、查询参数和片段。") from None


def _required_vectors(database: SQLiteDatabase) -> dict[str, set[str]]:
    """Require current source generations in their active embedding namespace."""
    chunks = active_chunk_ids(database)
    profile = SQLiteEmbeddingProfileRepository(database).get()
    if profile is not None:
        if profile[0].cloud_api_key is not None:
            raise StorageError("活动嵌入配置包含不应归档的凭据，请检查数据库。")
        _validate_model(profile[0])
    if not chunks:
        return {}
    if profile is None:
        raise StorageError("当前资料缺少有效的活动嵌入配置，备份中止。")
    return {ChromaVectorStore.collection_name(key, profile[2]): ids for key, ids in chunks.items()}


def _portable_settings(settings: AppSettings, data_dir: Path) -> dict:
    # Neither a login project nor any model credential is portable between users.
    values = settings.model_dump(mode="json", exclude_none=True, exclude={
        "auth": True, "embedding": {"cloud_api_key"}, "chat": {"cloud_api_key"},
    })
    values["storage"] = StorageSettings(data_dir=data_dir).model_dump(mode="json")
    return values


def _extract_files(source: ZipFile, root: Path) -> dict:
    names = source.namelist()
    if len(names) != len(set(names)) or "manifest.json" not in names:
        raise StorageError("备份清单缺失或包含重复文件。")
    if any(item.flag_bits & 1 for item in source.infolist()):
        raise StorageError("不支持加密的备份文件。")
    if source.getinfo("manifest.json").file_size > 10_000_000:
        raise StorageError("备份清单过大。")
    manifest = json.loads(source.read("manifest.json"))
    if (not isinstance(manifest, dict) or manifest.get("format") != "ragdb-library"
            or type(manifest.get("version")) is not int or manifest["version"] != 1
            or not isinstance(manifest.get("collections"), list) or not isinstance(manifest.get("files"), dict)):
        raise StorageError("不支持的备份格式。")
    expected = {"library.sqlite3", "settings.json"}
    collection_names = set()
    for item in manifest["collections"]:
        if (not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip()
                or not isinstance(item.get("file"), str) or not re.fullmatch(r"vectors-[0-9]+\.jsonl", item["file"])
                or type(item.get("count")) is not int or item["count"] < 0
                or not isinstance(item.get("hnsw"), dict) or not isinstance(item["metadata"], (dict, type(None)))
                or item["name"] in collection_names or item["file"] in expected):
            raise StorageError("备份向量集合清单无效或包含重复项。")
        expected.add(item["file"])
        collection_names.add(item["name"])
    if set(manifest["files"]) != expected or set(names) != expected | {"manifest.json"}:
        raise StorageError("备份文件清单不一致。")
    if sum(item.file_size for item in source.infolist()) > shutil.disk_usage(root).free:
        raise StorageError("磁盘剩余空间不足，无法展开备份。")
    for name, checksum in manifest["files"].items():
        # The exact file allowlist above excludes directories, drives, and aliases.
        with source.open(name) as incoming, (root / name).open("xb") as outgoing:
            shutil.copyfileobj(incoming, outgoing)
        if _hash(root / name) != checksum:
            raise StorageError("备份校验失败，文件已损坏。")
    return manifest


def _validated_records(rows, connection, active: set[str], count: int, *, output=None) -> None:
    """Apply the same checks to a live export and to a checksummed archive."""
    seen = set()
    dimension = None
    for row in rows:
        key, vector = row["id"], row["embedding"]
        if (not isinstance(key, str) or not key or key in seen
                or not isinstance(vector, list) or not vector
                or dimension not in (None, len(vector))
                or any(type(v) not in (float, int) or not math.isfinite(v) for v in vector)
                or not isinstance(row["document"], (str, type(None)))
                or not isinstance(row["metadata"], (dict, type(None)))):
            raise StorageError("备份中的向量记录重复、维度不一致或格式无效。")
        seen.add(key)
        dimension = len(vector)
        if row["metadata"]:
            try:
                validate_metadata(row["metadata"])
            except (TypeError, ValueError):
                raise StorageError("备份中的向量元数据格式无效。") from None
        if key in active:
            expected = connection.execute("SELECT * FROM chunks WHERE id = ?", (key,)).fetchone()
            vector_chunk = _chunk_from_chroma(key, row["document"], row["metadata"])
            if expected is None or vector_chunk != _chunk_from_row(expected):
                raise StorageError("备份中的活动向量与正文或资料代次不符。")
        if output is not None:
            output.write(json.dumps(row, ensure_ascii=False) + "\n")
    if len(seen) != count or not active.issubset(seen):
        raise StorageError("备份向量条数不符或缺少当前资料的活动向量。")


def _vector_rows(collection, directory: Path, count: int):
    for offset in range(0, count, 500):
        records = read_collection(collection, directory, "get", {
            "limit": 500, "offset": offset, "include": ["embeddings", "documents", "metadatas"],
        })
        vectors = records.get("embeddings")
        if vectors is None or len(vectors) != len(records["ids"]):
            raise StorageError("索引缺少向量，备份中止。")
        for i, key in enumerate(records["ids"]):
            yield {"id": key, "embedding": list(map(float, vectors[i])),
                   "document": records["documents"][i], "metadata": records["metadatas"][i]}


def _export_vectors(root: Path, directory: Path, database: SQLiteDatabase) -> list[dict]:
    required = _required_vectors(database)
    collections = []
    with database.connect() as connection:
        verify_library_schema(connection)
        if (directory / "chroma.sqlite3").exists():
            client = open_client(directory)
            try:
                for index, collection in enumerate(client.list_collections()):
                    count = collection.count()
                    filename = f"vectors-{index}.jsonl"
                    with (root / filename).open("w", encoding="utf-8") as output:
                        _validated_records(_vector_rows(collection, directory, count), connection,
                                           required.pop(collection.name, set()), count, output=output)
                    collections.append(dict(name=collection.name, metadata=collection.metadata,
                        hnsw=(collection.configuration.get("hnsw") or {}), count=count, file=filename))
            finally:
                close_client(client)
    if required:
        raise StorageError("当前资料缺少活动向量索引，备份中止。请先修复或重建索引。")
    return collections


def _verify_vectors(root: Path, manifest: dict, database: SQLiteDatabase) -> None:
    required = _required_vectors(database)
    with database.connect() as connection:
        verify_library_schema(connection)
        for item in manifest["collections"]:
            with (root / item["file"]).open(encoding="utf-8") as incoming:
                _validated_records(map(json.loads, incoming), connection,
                                   required.pop(item["name"], set()), item["count"])
    if required:
        raise StorageError("备份缺少当前资料的活动向量集合。")


def _restore_keywords(database: SQLiteDatabase) -> None:
    """Repair only missing, duplicate, or stale FTS rows in the new library."""
    repair = {key for keys in active_chunk_ids(database).values() for key in keys}
    if not repair:
        return
    index = SQLiteKeywordIndex(database)
    with database.connect() as connection:
        # Drive this scan from FTS: its unindexed chunk_id is not a lookup key.
        rows = connection.execute(
            """SELECT f.chunk_id, s.title, c.text, f.search_text,
                      f.title = s.title AND f.text = c.text AND f.source_id = c.source_id
                      AND f.generation = c.generation AND f.collection_id = c.collection_id
               FROM chunks_fts f JOIN chunks c ON c.id = f.chunk_id
               JOIN sources s ON s.id = c.source_id AND s.current_generation = c.generation"""
        )
        seen = set()
        for key, title, text, search_text, matches in rows:
            if key in seen:
                repair.add(key)
            elif matches and search_text == normalize_for_fts(f"{title} {text}"):
                repair.discard(key)
            seen.add(key)
        remaining = iter(repair)
        while batch := list(islice(remaining, 500)):
            rows = connection.execute(
                "SELECT * FROM chunks WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(batch),)
            )
            index.index_with_connection(connection, [_chunk_from_row(row) for row in rows])


def _restore_vectors(unpacked: Path, manifest: dict, directory: Path) -> None:
    client = open_client(directory)
    try:
        batch_size = min(client.get_max_batch_size(), 500)
        for item in manifest["collections"]:
            collection = client.create_collection(item["name"], metadata=item["metadata"],
                configuration={"hnsw": item["hnsw"]}, embedding_function=None)
            with (unpacked / item["file"]).open(encoding="utf-8") as incoming:
                # Chroma accepts optional fields by column. Keep consecutive
                # records of the same shape together, including legacy nulls.
                groups = groupby(
                    map(json.loads, incoming),
                    key=lambda row: (row["document"] is not None, bool(row["metadata"])),
                )
                for (documents, metadatas), rows in groups:
                    while batch := list(islice(rows, batch_size)):
                        args = {
                            "ids": [row["id"] for row in batch],
                            "embeddings": [row["embedding"] for row in batch],
                        }
                        if documents:
                            args["documents"] = [row["document"] for row in batch]
                        if metadatas:
                            args["metadatas"] = [row["metadata"] for row in batch]
                        collection.add(**args)
                        stored = read_collection(collection, directory, "get", {"ids": args["ids"], "include": []})
                        if set(stored["ids"]) != set(args["ids"]):
                            raise StorageError("恢复向量标识不一致，未发布恢复目录。")
            if collection.count() != item["count"]:
                raise StorageError("恢复向量条数不一致。")
    except (ChromaError, ValueError, TypeError, RuntimeError):
        raise StorageError("向量恢复失败，请检查备份和目标磁盘。") from None
    finally:
        close_client(client)


def _publish_restore(restored: Path, destination: Path) -> None:
    """Wait briefly for Windows to release recently closed Chroma handles."""
    for delay in (0, 0.05, 0.1, 0.2, 0.4):
        if delay:
            time.sleep(delay)
        if destination.exists() or destination.is_symlink():
            raise ConflictError("恢复目录已存在，请选择尚不存在的新目录。")
        try:
            restored.rename(destination)
            return
        except FileExistsError:
            raise ConflictError("恢复目录已存在，请选择尚不存在的新目录。") from None
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
    raise StorageError("恢复目录仍被占用，请检查写入权限，关闭占用程序后重试。")


class BackupService:
    def __init__(self, settings: AppSettings):
        self.settings = settings
        self.database = SQLiteDatabase(settings.storage.data_dir / settings.storage.sqlite_filename)
        self.chroma = settings.storage.data_dir / settings.storage.chroma_directory

    def create(self, destination: Path) -> dict:
        if destination.is_symlink():
            raise ConflictError("备份路径已存在，请使用新文件名。")
        destination = destination.resolve()
        if destination.exists():
            raise ConflictError("备份文件已存在，请使用新文件名。")
        if not self.database.path.is_file():
            raise StorageError("知识库尚未创建。")
        _validate_model(self.settings.chat)
        _validate_model(self.settings.embedding)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ragdb-backup-", dir=destination.parent) as temporary:
            root = Path(temporary)
            with SQLiteEmbeddingOperationGate(self.database).rebuild():
                # Chats and learning artifacts are captured at this snapshot instant.
                # Release the SQLite writer lock before the potentially long vector
                # export; the rebuild gate still freezes all source/vector mutations.
                with self.database.connect() as lock:
                    lock.execute("BEGIN IMMEDIATE")
                    with closing(sqlite3.connect(self.database.path)) as source, closing(sqlite3.connect(root / "library.sqlite3")) as target:
                        source.backup(target)
                snapshot = SQLiteDatabase(root / "library.sqlite3", read_only=True)
                collections = _export_vectors(root, self.chroma, snapshot)
            _json(root / "settings.json", _portable_settings(self.settings, Path(".")))
            manifest = {"format": "ragdb-library", "version": 1, "collections": collections,
                        "files": {path.name: _hash(path) for path in root.iterdir()}}
            _json(root / "manifest.json", manifest)
            archive = root / "archive.zip"
            with ZipFile(archive, "w", ZIP_DEFLATED) as output:
                for name in [*manifest["files"], "manifest.json"]:
                    output.write(root / name, name)
            # Exclusive creation never overwrites an archive created concurrently.
            with destination.open("xb") as output, archive.open("rb") as source:
                shutil.copyfileobj(source, output)
        return {"path": str(destination), "collections": len(collections), "sha256": _hash(destination)}

    @staticmethod
    def _unpack(archive: Path, root: Path) -> tuple[dict, AppSettings]:
        try:
            with ZipFile(archive) as source:
                manifest = _extract_files(source, root)
            database = SQLiteDatabase(root / "library.sqlite3", read_only=True)
            with database.connect() as connection:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if not 1 <= version <= SCHEMA_VERSION:
                    raise StorageError("备份中的数据库版本不受支持。")
                if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise StorageError("SQLite 完整性检查失败。")
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise StorageError("SQLite 关联数据检查失败。")
            values = json.loads((root / "settings.json").read_text(encoding="utf-8"))
            settings = AppSettings.model_validate(values)
            _validate_model(settings.chat)
            _validate_model(settings.embedding)
            if version < SCHEMA_VERSION:
                # Only the extracted copy is upgraded. Older libraries predate
                # model namespaces and use the archived settings with legacy IDs.
                extracted = SQLiteDatabase(database.path)
                extracted.initialize()
                if version < 4:
                    SQLiteEmbeddingProfileRepository(extracted).initialize(settings.embedding)
            _verify_vectors(root, manifest, database)
            return manifest, settings
        except (BadZipFile, sqlite3.Error, ValueError, KeyError, TypeError, OverflowError,
                NotImplementedError, EOFError, RecursionError, ZlibError):
            # Validation errors may include archive-provided settings or document text.
            raise StorageError("备份格式或内容无效，请检查文件并重新备份。") from None

    @staticmethod
    def verify(archive: Path) -> dict:
        with tempfile.TemporaryDirectory(prefix="ragdb-verify-") as temporary:
            manifest, _ = BackupService._unpack(archive, Path(temporary))
        return {"valid": True, "collections": len(manifest["collections"]), "sha256": _hash(archive)}

    @staticmethod
    def restore(archive: Path, destination: Path, *, user_id: UUID | None = None,
                auth: AuthSettings | None = None) -> Path:
        """Publish a standalone library or a library for the verified local account."""
        if destination.is_symlink():
            raise ConflictError("恢复目录必须不存在，原知识库不会被覆盖。")
        destination = destination.resolve()
        if destination.exists():
            raise ConflictError("恢复目录必须不存在；原知识库不会被覆盖。")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ragdb-restore-", dir=destination.parent) as temporary:
            root = Path(temporary)
            unpacked = root / "archive"
            unpacked.mkdir()
            manifest, settings = BackupService._unpack(archive, unpacked)
            restored = root / "restored"
            library = account_directory(restored, user_id) if user_id is not None else restored
            library.mkdir(parents=True)
            database = SQLiteDatabase(library / "ragdb.sqlite3")
            shutil.copyfile(unpacked / "library.sqlite3", database.path)
            database.initialize()
            with database.connect() as connection:
                connection.execute("UPDATE embedding_operation_gate SET rebuild_active = 0, rebuild_owner_pid = NULL")
                connection.execute("DELETE FROM embedding_ingestion_leases")
                connection.execute("DELETE FROM source_ingestion_leases")
            _restore_keywords(database)
            _restore_vectors(unpacked, manifest, library / "chroma")
            values = _portable_settings(settings, destination)
            if auth is not None:
                values["auth"] = auth.model_dump(mode="json")
            (restored / "config.toml").write_text(tomlkit.dumps(values), encoding="utf-8")
            _publish_restore(restored, destination)
        return destination / "config.toml"

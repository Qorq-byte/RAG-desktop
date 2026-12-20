"""SQLite schema initialization and version checks."""

from contextlib import closing
import sqlite3

from ragdb.domain.errors import StorageError


SCHEMA_SQL = """
CREATE TABLE collections (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    description TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE sources (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL,
    title TEXT NOT NULL,
    uri TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    imported_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    parser_name TEXT,
    parser_version TEXT,
    embedding_provider TEXT,
    embedding_model TEXT,
    current_generation INTEGER NOT NULL DEFAULT 0 CHECK (current_generation >= 0),
    error_message TEXT,
    UNIQUE (collection_id, uri)
);

CREATE INDEX idx_sources_collection ON sources(collection_id);
CREATE INDEX idx_sources_hash ON sources(collection_id, content_hash);
CREATE INDEX idx_sources_status ON sources(collection_id, status);

CREATE TABLE chunks (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    source_content_hash TEXT NOT NULL,
    generation INTEGER NOT NULL CHECK (generation >= 1),
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    text TEXT NOT NULL,
    normalized_text TEXT NOT NULL,
    position_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (source_id, generation, ordinal)
);

CREATE INDEX idx_chunks_collection ON chunks(collection_id);
CREATE INDEX idx_chunks_source_generation ON chunks(source_id, generation);

CREATE TABLE ingestion_tasks (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    succeeded INTEGER NOT NULL DEFAULT 0 CHECK (succeeded >= 0),
    updated INTEGER NOT NULL DEFAULT 0 CHECK (updated >= 0),
    skipped INTEGER NOT NULL DEFAULT 0 CHECK (skipped >= 0),
    failed INTEGER NOT NULL DEFAULT 0 CHECK (failed >= 0)
);

CREATE INDEX idx_tasks_collection_started
    ON ingestion_tasks(collection_id, started_at DESC);

CREATE TABLE task_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES ingestion_tasks(id) ON DELETE CASCADE,
    source_uri TEXT NOT NULL,
    status TEXT NOT NULL,
    source_id TEXT REFERENCES sources(id) ON DELETE SET NULL,
    message TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX idx_task_items_task ON task_items(task_id);

CREATE TABLE operation_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    collection_id TEXT REFERENCES collections(id) ON DELETE SET NULL,
    source_id TEXT REFERENCES sources(id) ON DELETE SET NULL,
    action TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX idx_operation_logs_created ON operation_logs(created_at DESC);

CREATE VIRTUAL TABLE chunks_fts USING fts5(
    chunk_id UNINDEXED,
    collection_id UNINDEXED,
    source_id UNINDEXED,
    generation UNINDEXED,
    title UNINDEXED,
    text UNINDEXED,
    search_text,
    tokenize = 'unicode61 remove_diacritics 2'
);

CREATE TRIGGER chunks_after_delete_fts
AFTER DELETE ON chunks
BEGIN
    DELETE FROM chunks_fts WHERE chunk_id = OLD.id;
END;
"""


SCHEMA_V2_SQL = """
CREATE TABLE conversations (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    title TEXT,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX idx_conversations_collection_updated
    ON conversations(collection_id, updated_at DESC);

CREATE TABLE conversation_messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL CHECK (sequence >= 0),
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(conversation_id, sequence)
);

CREATE INDEX idx_conversation_messages_sequence
    ON conversation_messages(conversation_id, sequence);

CREATE TABLE message_citations (
    assistant_message_id TEXT NOT NULL REFERENCES conversation_messages(id) ON DELETE CASCADE,
    display_index INTEGER NOT NULL CHECK (display_index >= 1),
    chunk_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_generation INTEGER NOT NULL CHECK (source_generation >= 1),
    source_title TEXT NOT NULL,
    source_uri TEXT NOT NULL,
    position_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY(assistant_message_id, display_index)
);
"""

SCHEMA_V3_SQL = """
CREATE TABLE learning_artifacts (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    artifact_type TEXT NOT NULL CHECK (artifact_type IN ('summary', 'outline', 'notes', 'quiz', 'cards')),
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_learning_artifacts_collection_created ON learning_artifacts(collection_id, created_at DESC);
CREATE TABLE artifact_citations (
    artifact_id TEXT NOT NULL REFERENCES learning_artifacts(id) ON DELETE CASCADE,
    display_index INTEGER NOT NULL CHECK (display_index >= 1),
    chunk_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_generation INTEGER NOT NULL CHECK (source_generation >= 1),
    source_title TEXT NOT NULL,
    source_uri TEXT NOT NULL,
    position_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY(artifact_id, display_index)
);
"""

SCHEMA_V4_SQL = """
CREATE TABLE active_embedding_profile (
    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
    fingerprint TEXT NOT NULL,
    settings_json TEXT NOT NULL,
    namespace_id TEXT NOT NULL DEFAULT 'legacy',
    updated_at TEXT NOT NULL
);
"""

SCHEMA_V5_SQL = """
CREATE TABLE embedding_operation_gate (
    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
    rebuild_active INTEGER NOT NULL DEFAULT 0 CHECK (rebuild_active IN (0, 1)),
    rebuild_owner_pid INTEGER
);
INSERT INTO embedding_operation_gate (singleton_id, rebuild_active)
VALUES (1, 0);
CREATE TABLE embedding_ingestion_leases (
    lease_id TEXT PRIMARY KEY,
    owner_pid INTEGER NOT NULL,
    started_at TEXT NOT NULL
);
"""


SCHEMA_V6_SQL = """
CREATE TABLE IF NOT EXISTS source_ingestion_leases (
    collection_id TEXT NOT NULL,
    uri TEXT NOT NULL,
    owner_pid INTEGER NOT NULL,
    PRIMARY KEY (collection_id, uri)
);
"""


_MIGRATIONS = (
    SCHEMA_SQL, SCHEMA_V2_SQL, SCHEMA_V3_SQL, SCHEMA_V4_SQL, SCHEMA_V5_SQL, SCHEMA_V6_SQL,
    "ALTER TABLE message_citations ADD COLUMN excerpt TEXT;",
    "ALTER TABLE artifact_citations ADD COLUMN excerpt TEXT;",
)
SCHEMA_VERSION = len(_MIGRATIONS)


def _execute_migration(connection: sqlite3.Connection, script: str) -> None:
    # executescript() implicitly commits an existing transaction. SQLite's own
    # statement check keeps semicolons inside triggers together.
    start = 0
    for offset, character in enumerate(script, 1):
        if character == ";" and sqlite3.complete_statement(script[start:offset]):
            connection.execute(script[start:offset])
            start = offset
    if script[start:].strip():
        raise sqlite3.OperationalError("Incomplete SQLite migration")


def initialize_schema(connection: sqlite3.Connection) -> None:
    try:
        if connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
            return
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            # Another instance may have completed the upgrade while we waited.
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version < 0 or version > SCHEMA_VERSION:
                raise StorageError(f"数据库版本 {version} 不受支持，当前版本为 {SCHEMA_VERSION}。")
            if version == SCHEMA_VERSION:
                return
            for script in _MIGRATIONS[version:]:
                _execute_migration(connection, script)
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    except sqlite3.Error as exc:
        raise StorageError("初始化 SQLite 数据库失败") from exc


def verify_library_schema(connection: sqlite3.Connection) -> None:
    """Check an archive against its declared schema without upgrading the original."""
    # SQLite's integrity_check only covers the records that still exist. Build
    # the expected set from real migrations so new tables cannot be overlooked.
    def structure(database: sqlite3.Connection) -> set[tuple[str, str, str]]:
        return {tuple(row) for row in database.execute(
            """SELECT t.type, t.name, c.name FROM sqlite_schema t, pragma_table_info(t.name) c
               WHERE t.type = 'table' AND t.name NOT GLOB 'sqlite_*'
                 AND t.name NOT GLOB 'chunks_fts_*'
               UNION ALL SELECT type, name, '' FROM sqlite_schema WHERE type = 'trigger'"""
        )}

    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if not 1 <= version <= SCHEMA_VERSION:
        raise StorageError("备份中的数据库版本不受支持。")
    with closing(sqlite3.connect(":memory:")) as expected:
        for script in _MIGRATIONS[:version]:
            _execute_migration(expected, script)
        if not structure(expected).issubset(structure(connection)):
            raise StorageError("备份中的知识库缺少必需的表、字段或索引清理触发器。")
    if version >= 5 and not connection.execute(
        "SELECT 1 FROM embedding_operation_gate WHERE singleton_id = 1"
    ).fetchone():
        raise StorageError("备份中的索引维护状态不完整。")

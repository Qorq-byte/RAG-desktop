from pathlib import Path
import sqlite3

import pytest

from ragdb.domain.enums import RetrievalRoute, SourceType
from ragdb.domain.models import Chunk, Collection, Source
from ragdb.infrastructure.database.fts import (
    SQLiteKeywordIndex,
    build_match_query,
    normalize_for_fts,
)
from ragdb.infrastructure.database.repository import (
    SQLiteChunkRepository,
    SQLiteCollectionRepository,
    SQLiteDatabase,
    SQLiteSourceRepository,
)


CONTENT_HASH = "c" * 64


@pytest.fixture
def indexed_data(tmp_path: Path) -> tuple[SQLiteKeywordIndex, Collection, Source, list[Chunk]]:
    database = SQLiteDatabase(tmp_path / "ragdb.sqlite3")
    database.initialize()
    collection = Collection(name="人工智能")
    SQLiteCollectionRepository(database).create(collection)
    source = Source(
        collection_id=collection.id,
        source_type=SourceType.MARKDOWN,
        title="Transformer 课程笔记",
        uri="notes.md",
        content_hash=CONTENT_HASH,
    )
    SQLiteSourceRepository(database).create(source)
    chunks = [
        Chunk(
            id="attention",
            collection_id=collection.id,
            source_id=source.id,
            source_content_hash=CONTENT_HASH,
            generation=1,
            ordinal=0,
            text="自注意力机制能够建模长距离依赖。",
            normalized_text="自注意力机制能够建模长距离依赖。",
        ),
        Chunk(
            id="cnn",
            collection_id=collection.id,
            source_id=source.id,
            source_content_hash=CONTENT_HASH,
            generation=1,
            ordinal=1,
            text="Convolutional networks use local receptive fields.",
            normalized_text="convolutional networks use local receptive fields.",
        ),
    ]
    SQLiteChunkRepository(database).add_many(chunks)
    index = SQLiteKeywordIndex(database)
    index.index(chunks)
    return index, collection, source, chunks


def test_chinese_and_english_normalization() -> None:
    assert normalize_for_fts("Transformer 注意力") == "transformer 注 意 力"
    assert build_match_query("Transformer 注意力") == '"transformer" AND "注 意 力"'


def test_keyword_search_finds_chinese_phrase(indexed_data: tuple) -> None:
    index, collection, _, _ = indexed_data

    results = index.search(collection.id, "注意力机制", limit=5)

    assert [result.chunk.id for result in results] == ["attention"]
    assert results[0].route == RetrievalRoute.KEYWORD


def test_keyword_search_finds_english_term(indexed_data: tuple) -> None:
    index, collection, _, _ = indexed_data

    results = index.search(collection.id, "convolutional networks", limit=5)

    assert [result.chunk.id for result in results] == ["cnn"]


def test_layered_matches_chinese_question_with_exact_technical_anchor(indexed_data) -> None:
    index, collection, _, _ = indexed_data
    strict = SQLiteKeywordIndex(index.database, match_mode="strict")
    query = "请问 Transformer 的自注意力是怎么建模长距离依赖的？"

    assert strict.search(collection.id, query, limit=5) == []
    assert [hit.chunk.id for hit in index.search(collection.id, query, limit=5)] == ["attention"]
    assert index.search(collection.id, query.replace("Transformer", "ERR_UNKNOWN_7731"), limit=5) == []


@pytest.mark.parametrize(("question", "matches"), [
    ("请问 LN52 是什么？", ["near"]),
    ("LN520 是什么？", ["far"]),
    ("LN5 是什么？", []),
    ("请问，LN52 的费用是多少？", ["near"]),
    ("什么是 LN52？", ["near"]),
    ("如何使用 LN52？", ["near"]),
    ("LN52 需要多长时间预热？", ["near"]),
    ("LN52 风险是多少？", []),
    ("请问费用是多少？", ["near"]),
    ("请问 --include-all 怎么用？", ["near"]),
    ("--include-all-new 怎么用？", []),
    ("请问 3.12 版费用是多少？", ["near"]),
    ("请问 3.2 版费用是多少？", []),
    ("如何？", []),
])
def test_layered_short_questions_retain_identifiers_and_scope(indexed_data, question, matches):
    index, collection, _, (base, _) = indexed_data
    chunks = [
        base.model_copy(update={"id": "near", "ordinal": 2,
                                "text": "LN52 操作手册。3.12 版费用为 90 元。预热五分钟。--include-all 选择所有项目。",
                                "metadata": {"author": "a"}}),
        base.model_copy(update={"id": "far", "ordinal": 3, "text": "LN520 使用说明。3.2 版待定。预热十分钟。",
                                "metadata": {"author": "a"}}),
    ]
    SQLiteChunkRepository(index.database).add_many(chunks)
    index.index(chunks)
    strict = SQLiteKeywordIndex(index.database, match_mode="strict")
    assert strict.search(collection.id, question, 3) == []
    assert [hit.chunk.id for hit in index.search(collection.id, question, 3)] == matches
    assert index.search(collection.id, question, 3, {"author": "other"}) == []


def test_layered_ranks_complete_query_before_short_core_and_does_not_duplicate(indexed_data):
    index, collection, _, (base, _) = indexed_data
    chunks = [
        base.model_copy(update={"id": "question", "ordinal": 2, "text": "请问 ABC123 是什么？"}),
        base.model_copy(update={"id": "reference", "ordinal": 3, "text": "ABC123 是声学控制器。"}),
    ]
    SQLiteChunkRepository(index.database).add_many(chunks)
    index.index(chunks)
    assert [hit.chunk.id for hit in index.search(collection.id, "请问 ABC123 是什么？", 3)] == [
        "question", "reference"
    ]
    assert [hit.chunk.id for hit in index.search(collection.id, "请问 ABC123 是什么？", 1)] == ["question"]


@pytest.mark.parametrize("mode", ["strict", "layered"])
def test_compound_terms_keep_token_order_and_adjacency(indexed_data, mode):
    index, collection, _, (base, _) = indexed_data
    chunks = [
        base.model_copy(update={"id": "current", "ordinal": 2, "text": "固件 2.31 使用 --show-data 打印输出。"}),
        base.model_copy(update={"id": "other", "ordinal": 3, "text": "固件 2.3 更新于 31 日。--show 打印 data 输出。"}),
    ]
    SQLiteChunkRepository(index.database).add_many(chunks)
    index.index(chunks)
    lookup = SQLiteKeywordIndex(index.database, match_mode=mode)
    for query in ("2.31", "--show-data"):
        assert [hit.chunk.id for hit in lookup.search(collection.id, query, 5)] == ["current"]
        if mode == "layered":
            assert [hit.chunk.id for hit in lookup.search(collection.id, f"{query} 怎么用？", 5)] == ["current"]
            assert [hit.chunk.id for hit in lookup.search(collection.id, f"{query} 如何打印输出？", 5)] == ["current"]


def test_english_technical_questions_require_the_complete_identifier(indexed_data):
    index, collection, _, (base, _) = indexed_data
    chunks = [
        base.model_copy(update={"id": "alarm", "ordinal": 2, "text": "IO_78 signals a missing data file."}),
        base.model_copy(update={"id": "other", "ordinal": 3, "text": "ALERT 503 reports a queued operation."}),
    ]
    SQLiteChunkRepository(index.database).add_many(chunks)
    index.index(chunks)
    for question, expected in (
        ("What does IO_78 mean?", ["alarm"]),
        ("What should I do when ALERT 503 occurs?", ["other"]),
        ("How can I find the missing file after IO_78?", ["alarm"]),
        ("What does IO_789 mean?", []),
        ("What should I do about ALERT 502?", []),
        ("Which units are supported by an unknown service?", []),
    ):
        assert [hit.chunk.id for hit in index.search(collection.id, question, 3)] == expected
        assert index.search(collection.id, question, 3, {"author": "other"}) == []


def test_layered_keeps_exact_matches_first_and_discards_single_bigram_noise(indexed_data) -> None:
    index, collection, _, (base, _) = indexed_data
    close = base.model_copy(update={"id": "close", "ordinal": 2, "text": "自注意力常用于定位重点。"})
    noise = base.model_copy(update={"id": "noise", "ordinal": 3, "text": "请注意天气变化。"})
    SQLiteChunkRepository(index.database).add_many([close, noise])
    index.index([close, noise])

    assert [hit.chunk.id for hit in index.search(collection.id, "自注意力机制", limit=5)] == ["attention", "close"]
    assert [hit.chunk.id for hit in index.search(collection.id, "自注意力机制", limit=1)] == ["attention"]


def test_relaxed_candidates_obey_same_metadata_filters(indexed_data) -> None:
    index, collection, _, (base, _) = indexed_data
    metadata = {"tags": ["ai", "nlp"], "course": "算法", "date": "2026-01-01"}
    matched = base.model_copy(update={"id": "matching", "ordinal": 2, "metadata": metadata})
    wrong_date = base.model_copy(update={"id": "earlier", "ordinal": 3, "metadata": {**metadata, "date": "2025-12-31"}})
    wrong_tag = base.model_copy(update={"id": "tag", "ordinal": 4, "metadata": {**metadata, "tags": ["ai"]}})
    SQLiteChunkRepository(index.database).add_many([matched, wrong_date, wrong_tag])
    index.index([matched, wrong_date, wrong_tag])
    filters = {"tags": ["ai", "nlp"], "course": "算法", "date_from": "2026-01-01"}

    hits = index.search(collection.id, "请问自注意力是怎么建模长距离依赖的？", limit=5, filters=filters)

    assert [hit.chunk.id for hit in hits] == ["matching"]


def test_reindexing_chunk_does_not_duplicate_results(indexed_data: tuple) -> None:
    index, collection, _, chunks = indexed_data
    index.index(chunks)

    results = index.search(collection.id, "注意力", limit=5)

    assert [result.chunk.id for result in results] == ["attention"]


def test_large_batches_do_not_depend_on_one_sql_variable_per_chunk(indexed_data):
    index, collection, _, (base, _) = indexed_data
    chunks = [base.model_copy(update={"id": f"long-{i}", "ordinal": i}) for i in range(2, 42)]
    SQLiteChunkRepository(index.database).add_many(chunks)
    with index.database.connect() as connection:
        # A reduced per-connection limit reproduces the same failure as many
        # thousands of short chunks, without allocating a large test corpus.
        connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 32)
        index.index_with_connection(connection, chunks)
        index.index_with_connection(connection, chunks)
    assert len(index.search(collection.id, "注意力机制", limit=50)) == 41


def test_delete_source_generation_removes_fts_rows(indexed_data: tuple) -> None:
    index, collection, source, _ = indexed_data

    deleted = index.delete_source_generation(collection.id, source.id, 1)

    assert deleted == 2
    assert index.search(collection.id, "注意力", limit=5) == []


def test_deleting_source_cascades_to_fts_rows(indexed_data: tuple) -> None:
    index, _, source, _ = indexed_data

    SQLiteSourceRepository(index.database).delete(source.id)

    with index.database.connect() as connection:
        remaining = connection.execute(
            "SELECT COUNT(*) FROM chunks_fts WHERE source_id = ?",
            (str(source.id),),
        ).fetchone()[0]
    assert remaining == 0

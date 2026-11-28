"""SQLite FTS5 keyword index with mixed Chinese/English normalization."""

import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from typing import Literal
from uuid import UUID

from pydantic import JsonValue

from ragdb.application.metadata import date_bounds, filter_tags
from ragdb.domain.enums import RetrievalRoute
from ragdb.domain.models import Chunk, RetrievedChunk
from ragdb.infrastructure.database.repository import (
    SQLiteDatabase,
    _chunk_from_row,
)


_QUERY_PARTS = re.compile(r"[A-Za-z0-9_]+|[\u3400-\u4dbf\u4e00-\u9fff]+")
_QUESTION_WORDS = re.compile(r"请问|请帮我|能不能|有没有|是不是|怎么样|怎么办|为什么|是什么|有什么|如何|怎样|怎么|是否|应该|哪些|什么|能否|吗|呢")
_MAX_BIGRAMS = 32
_MAX_EXTRA_CANDIDATES = 96


def normalize_for_fts(text: str) -> str:
    parts: list[str] = []
    for match in _QUERY_PARTS.finditer(text.lower()):
        value = match.group(0)
        if value[0].isascii():
            parts.append(value)
        else:
            parts.extend(value)
    return " ".join(parts)


def build_match_query(query: str) -> str:
    expressions: list[str] = []
    for match in _QUERY_PARTS.finditer(query.lower()):
        value = match.group(0)
        normalized = value if value[0].isascii() else " ".join(value)
        expressions.append(f'"{normalized.replace(chr(34), chr(34) * 2)}"')
    return " AND ".join(expressions)


def _relaxed_match(query: str) -> tuple[str, list[str], int] | None:
    terms = _QUERY_PARTS.findall(query.lower())
    exact = [f'"{term}"' for term in dict.fromkeys(terms) if term.isascii()]
    bigrams = list(dict.fromkeys(
        f"{left} {right}"
        for term in terms if not term.isascii()
        for segment in _QUESTION_WORDS.split(term)
        for left, right in zip(segment, segment[1:])
    ))
    if len(bigrams) < 2:
        return None
    if len(bigrams) > _MAX_BIGRAMS:
        # Sample across the entire query so a long preamble cannot push out its question.
        last = len(bigrams) - 1
        bigrams = [bigrams[i * last // (_MAX_BIGRAMS - 1)] for i in range(_MAX_BIGRAMS)]
    minimum = min(4, max(2, (len(bigrams) + 3) // 4))
    alternatives = " OR ".join(f'"{pair}"' for pair in bigrams)
    return " AND ".join([*exact, f"({alternatives})"]), bigrams, minimum


class SQLiteKeywordIndex:
    def __init__(self, database: SQLiteDatabase, *, match_mode: Literal["strict", "layered"] = "layered") -> None:
        self.database = database
        self.match_mode = match_mode

    def index(self, chunks: Sequence[Chunk]) -> None:
        with self.database.connect() as connection:
            self.index_with_connection(connection, chunks)

    def index_with_connection(self, connection: sqlite3.Connection, chunks: Sequence[Chunk]) -> None:
        if not chunks:
            return
        chunk_ids = [chunk.id for chunk in chunks]
        placeholders = ",".join("?" for _ in chunk_ids)
        connection.execute(
            f"DELETE FROM chunks_fts WHERE chunk_id IN ({placeholders})",
            chunk_ids,
        )
        source_titles = {
            row["id"]: row["title"]
            for row in connection.execute(
                f"""
                SELECT id, title FROM sources
                WHERE id IN ({','.join('?' for _ in {str(c.source_id) for c in chunks})})
                """,
                list({str(chunk.source_id) for chunk in chunks}),
            ).fetchall()
        }
        connection.executemany(
            """
            INSERT INTO chunks_fts (
                chunk_id, collection_id, source_id, generation,
                title, text, search_text
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    chunk.id,
                    str(chunk.collection_id),
                    str(chunk.source_id),
                    chunk.generation,
                    source_titles.get(str(chunk.source_id), ""),
                    chunk.text,
                    normalize_for_fts(
                        f"{source_titles.get(str(chunk.source_id), '')} {chunk.text}"
                    ),
                )
                for chunk in chunks
            ],
        )

    def search(
        self,
        collection_id: UUID,
        query: str,
        limit: int,
        filters: Mapping[str, JsonValue] | None = None,
    ) -> Sequence[RetrievedChunk]:
        match_query = build_match_query(query)
        if not match_query or limit < 1:
            return []

        conditions = ["f.collection_id = ?"]
        parameters: list[object] = [str(collection_id)]
        if filters:
            supported_filters = {
                "source_id": "c.source_id",
                "generation": "c.generation",
                "source_type": "s.source_type",
            }
            for key, value in filters.items():
                column = supported_filters.get(key)
                if column is not None:
                    conditions.append(f"{column} = ?")
                    parameters.append(value)
                elif key == "tags":
                    for tag in filter_tags(value):
                        conditions.append("json_type(c.metadata_json, '$.tags') = 'array' AND "
                                          "EXISTS (SELECT 1 FROM json_each(c.metadata_json, '$.tags') WHERE value = ?)")
                        parameters.append(tag)
                elif key in {"course", "author"}:
                    conditions.append(f"json_extract(c.metadata_json, '$.{key}') = ?")
                    parameters.append(value)
            start, end = date_bounds(filters)
            if start or end:
                date_field = "json_extract(c.metadata_json, '$.date')"
                conditions.append(f"date({date_field}, '+0 days') = {date_field} AND {date_field} >= '0001-01-01'")
                if start:
                    conditions.append(f"{date_field} >= ?")
                    parameters.append(start)
                if end:
                    conditions.append(f"{date_field} <= ?")
                    parameters.append(end)
        with self.database.connect() as connection:
            connection.execute("BEGIN")
            rows = self._ranked_rows(connection, match_query, conditions, parameters, limit)
            if self.match_mode == "layered" and len(rows) < limit and (relaxed := _relaxed_match(query)):
                match, bigrams, minimum = relaxed
                remaining = limit - len(rows)
                candidates = self._ranked_rows(
                    connection, match, [*conditions, "c.id NOT IN (SELECT value FROM json_each(?))"],
                    [*parameters, json.dumps([row["id"] for row in rows])],
                    remaining + min(remaining * 4, _MAX_EXTRA_CANDIDATES), include_search_text=True,
                )
                probes = [f" {pair} " for pair in bigrams]
                for row in candidates:
                    text = f" {row['matched_text']} "
                    if sum(probe in text for probe in probes) >= minimum:
                        rows.append(row)
                        if len(rows) == limit:
                            break
        return [
            RetrievedChunk(
                chunk=_chunk_from_row(row),
                score=float(row["keyword_score"]),
                route=RetrievalRoute.KEYWORD,
            )
            for row in rows
        ]

    @staticmethod
    def _ranked_rows(connection: sqlite3.Connection, match: str, conditions: list[str], parameters: list[object],
                     limit: int, *, include_search_text: bool = False) -> list[sqlite3.Row]:
        search_text = ", f.search_text AS matched_text" if include_search_text else ""
        return connection.execute(
            f"""
            SELECT c.*, bm25(chunks_fts) AS keyword_score{search_text}
            FROM chunks_fts AS f
            JOIN chunks AS c ON c.id = f.chunk_id
            JOIN sources AS s ON s.id = c.source_id
            WHERE chunks_fts MATCH ? AND {' AND '.join(conditions)}
            ORDER BY keyword_score ASC, c.id ASC
            LIMIT ?
            """,
            [match, *parameters, limit],
        ).fetchall()

    def delete_source_generation(
        self,
        collection_id: UUID,
        source_id: UUID,
        generation: int,
    ) -> int:
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                DELETE FROM chunks_fts
                WHERE collection_id = ? AND source_id = ? AND generation = ?
                """,
                (str(collection_id), str(source_id), generation),
            )
        return cursor.rowcount

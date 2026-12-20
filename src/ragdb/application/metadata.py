"""Controlled source metadata used by ingestion and retrieval."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
import hashlib
from math import isfinite
import unicodedata

from pydantic import JsonValue

CONTROLLED_METADATA_KEYS = frozenset({"tags", "course", "author", "date"})


def tag_index_key(tag: str) -> str:
    """Return the opaque ChromaDB metadata key for a normalized tag."""
    return f"_ragdb_tag_{hashlib.sha256(tag.encode('utf-8')).hexdigest()}"


def normalize_text(value: str, field: str) -> str:
    normalized = unicodedata.normalize("NFC", value).strip()
    if not normalized:
        raise ValueError(f"{field} 不能为空")
    return normalized.casefold()


def normalize_date(value: JsonValue) -> str:
    if isinstance(value, str):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    raise ValueError("日期必须为 YYYY-MM-DD")


def date_bounds(filters: Mapping[str, JsonValue]) -> tuple[str | None, str | None]:
    start = normalize_date(filters["date_from"]) if "date_from" in filters else None
    end = normalize_date(filters["date_to"]) if "date_to" in filters else None
    if start and end and start > end:
        raise ValueError("开始日期不能晚于结束日期")
    return start, end


def filter_tags(value: JsonValue) -> list[str]:
    if isinstance(value, dict) and set(value) == {"$contains"}:
        value = [value["$contains"]]
    if not isinstance(value, list) or not all(isinstance(tag, str) for tag in value):
        raise ValueError("tags 筛选必须是字符串列表")
    return value


def validate_search_filters(filters: Mapping[str, JsonValue] | None) -> None:
    """Validate the intersection of supported hybrid filters before any model call."""
    if filters is None:
        return
    if not isinstance(filters, Mapping):
        raise ValueError("检索筛选条件必须是对象")
    date_bounds(filters)
    for field, value in filters.items():
        if not isinstance(field, str) or not field.removeprefix("metadata.").strip() or field.startswith("$"):
            raise ValueError("检索筛选字段不能为空或为逻辑运算符")
        if field in {"date_from", "date_to"}:
            continue
        if field == "tags":
            filter_tags(value)
        elif field in {"generation", "ordinal"}:
            if type(value) is not int:
                raise ValueError(f"{field} 筛选必须是整数")
        elif field in {"source_id", "collection_id", "source_type", "source_content_hash", "course", "author"}:
            if not isinstance(value, str):
                raise ValueError(f"{field} 筛选必须是字符串")
        elif not isinstance(value, (str, int, float, bool)) or isinstance(value, float) and not isfinite(value):
            raise ValueError("混合检索仅支持自定义元数据的标量等值筛选")
        if type(value) is int and not -(2**63) <= value < 2**63:
            raise ValueError("筛选整数超出存储范围")


def build_ingestion_metadata(
    *, tags: tuple[str, ...] = (), course: str | None = None,
    author: str | None = None, source_date: str | None = None,
) -> dict[str, JsonValue]:
    metadata: dict[str, JsonValue] = {}
    if tags:
        metadata["tags"] = sorted({normalize_text(tag, "标签") for tag in tags})
    if course is not None:
        metadata["course"] = normalize_text(course, "课程")
    if author is not None:
        metadata["author"] = normalize_text(author, "作者")
    if source_date is not None:
        metadata["date"] = normalize_date(source_date)
    return metadata


def build_search_filters(
    *, tags: tuple[str, ...] = (), course: str | None = None,
    author: str | None = None, date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, JsonValue]:
    filters: dict[str, JsonValue] = {}
    if tags:
        filters["tags"] = sorted({normalize_text(tag, "标签") for tag in tags})
    if course is not None:
        filters["course"] = normalize_text(course, "课程")
    if author is not None:
        filters["author"] = normalize_text(author, "作者")
    dates = {key: value for key, value in (("date_from", date_from), ("date_to", date_to)) if value is not None}
    start, end = date_bounds(dates)
    if start:
        filters["date_from"] = start
    if end:
        filters["date_to"] = end
    return filters

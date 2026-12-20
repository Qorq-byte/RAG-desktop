"""Shared chunk construction and boundary helpers."""

from bisect import bisect_right
import hashlib
import json
import re
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import accumulate, groupby
from uuid import UUID

from ragdb.domain.models import Chunk, Document, SourcePosition


@dataclass(frozen=True, slots=True)
class Fragment:
    text: str
    position: SourcePosition
    metadata: dict
    boundary_key: tuple


def normalize_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    return " ".join(normalized.split()).casefold()


def split_at_natural_boundaries(text: str, max_characters: int) -> list[str]:
    """Split oversized text at paragraph, sentence, then hard character boundaries."""
    text = text.strip()
    if not text:
        return []
    if len(text) <= max_characters:
        return [text]

    atoms = [
        atom.strip()
        for atom in re.split(r"\n{2,}|(?<=[。！？.!?；;])\s*", text)
        if atom.strip()
    ]
    pieces: list[str] = []
    current = ""
    for atom in atoms:
        separator = "\n\n" if "\n" in atom or "\n" in current else " "
        candidate = atom if not current else current + separator + atom
        if len(candidate) <= max_characters:
            current = candidate
            continue
        if current:
            pieces.append(current)
            current = ""
        while len(atom) > max_characters:
            cut = _preferred_cut(atom, max_characters)
            pieces.append(atom[:cut].rstrip())
            atom = atom[cut:].lstrip()
        current = atom
    if current:
        pieces.append(current)
    return pieces


def _preferred_cut(text: str, limit: int) -> int:
    window = text[:limit]
    candidates = [
        window.rfind(marker)
        for marker in ("\n\n", "\n", "。", "！", "？", ".", "!", "?", "；", ";", " ", "，", ",")
    ]
    cut = max(candidates)
    return cut + 1 if cut >= limit // 2 else limit


def _pieces(
    fragments: Sequence[Fragment], limit: int, overlap: int,
) -> Iterator[tuple[str, SourcePosition, dict]]:
    for _, group in groupby(fragments, key=lambda fragment: fragment.boundary_key):
        section = [fragment for fragment in group if fragment.text.strip()]
        if not section:
            continue
        first = section[0]
        parts = [fragment.text.strip() for fragment in section]
        text = "\n\n".join(parts)
        position = first.position
        line = position.line_start
        previous_start = 0
        paragraph_offsets = []
        if first.metadata.get("block_type") == "paragraph" and all("paragraph_index" in f.metadata for f in section):
            # Each join adds two newlines. Record offsets once, even for overlapping windows.
            paragraph_offsets = list(accumulate((len(part) + 2 for part in parts), initial=0))
        prefer_lines = "language" in first.metadata or first.metadata.get("block_type") == "table"
        for start, piece in _windows(text, limit, overlap, prefer_lines=prefer_lines):
            metadata = first.metadata
            if line is not None:
                # Count only the distance advanced, including overlapping chunks.
                line += text.count("\n", previous_start, start)
                previous_start = start
                position = first.position.model_copy(update={
                    "line_start": line, "line_end": line + piece.count("\n"),
                })
            if paragraph_offsets:
                left = section[bisect_right(paragraph_offsets, start) - 1]
                right = section[bisect_right(paragraph_offsets, start + len(piece) - 1) - 1]
                begin = left.metadata["paragraph_index"]
                end = right.metadata["paragraph_index"]
                label = str(begin) if begin == end else f"{begin}–{end}"
                position = left.position.model_copy(update={"anchor": f"第 {label} 段"})
                metadata = {**left.metadata, "paragraph_end": end}
            yield piece, position, metadata


def build_chunks(
    *,
    document: Document,
    fragments: Sequence[Fragment],
    collection_id: UUID,
    source_content_hash: str,
    generation: int,
    max_characters: int,
    overlap_characters: int,
    chunker_name: str,
) -> tuple[Chunk, ...]:
    drafts = _pieces(fragments, max_characters, overlap_characters)
    chunks: list[Chunk] = []
    for ordinal, (text, position, metadata) in enumerate(drafts):
        chunk_metadata = {
            **document.metadata,
            **metadata,
            "chunker": chunker_name,
            "max_characters": max_characters,
            "overlap_characters": overlap_characters,
        }
        chunk_id = stable_chunk_id(
            document.source_id,
            source_content_hash,
            ordinal,
            position,
            text,
            max_characters,
            overlap_characters,
            chunker_name,
        )
        chunks.append(
            Chunk(
                id=chunk_id,
                collection_id=collection_id,
                source_id=document.source_id,
                source_content_hash=source_content_hash,
                generation=generation,
                ordinal=ordinal,
                text=text,
                normalized_text=normalize_text(text),
                position=position,
                metadata=chunk_metadata,
            )
        )
    return tuple(chunks)


def _split_with_overlap(text: str, limit: int, overlap: int) -> list[str]:
    return [piece for _, piece in _windows(text, limit, overlap)]


def _windows(text: str, limit: int, overlap: int, *, prefer_lines: bool = False) -> Iterator[tuple[int, str]]:
    """Yield offsets and excerpts without repeatedly copying the unsplit suffix."""
    start = 0
    while start < len(text):
        window = text[start : start + limit]
        if start + limit >= len(text):
            tail = window.strip()
            if tail:
                yield start, tail
            break
        cut = window.rfind("\n") + 1 if prefer_lines else 0
        cut = cut or _preferred_cut(window, limit)
        piece = window[:cut].strip()
        if piece:
            yield start, piece
        advance = cut - overlap if cut > overlap else cut
        if prefer_lines and advance < cut and window[advance - 1] != "\n":
            # Begin on a complete line when overlapping a previous code block or row.
            newline = window.find("\n", advance, cut)
            if newline != -1:
                advance = newline + 1
        start += advance
        while start < len(text) and text[start].isspace():
            start += 1


def stable_chunk_id(
    source_id: UUID,
    source_content_hash: str,
    ordinal: int,
    position: SourcePosition,
    text: str,
    max_characters: int,
    overlap_characters: int,
    chunker_name: str,
) -> str:
    payload = {
        "source_id": str(source_id),
        "source_content_hash": source_content_hash,
        "ordinal": ordinal,
        "position": position.model_dump(mode="json"),
        "text_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "max_characters": max_characters,
        "overlap_characters": overlap_characters,
        "chunker": chunker_name,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

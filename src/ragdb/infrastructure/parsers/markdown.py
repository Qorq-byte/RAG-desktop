"""Markdown parser that preserves heading paths and source line ranges."""

import re

from ragdb.domain.enums import SourceType
from ragdb.domain.errors import DocumentParseError
from ragdb.domain.models import Document, DocumentUnit, Source, SourcePosition
from ragdb.infrastructure.parsers._common import push_heading, source_path, trimmed_lines
from ragdb.infrastructure.parsers.text import read_text


_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


class MarkdownParser:
    name = "markdown"
    version = "1.1"

    def supports(self, source: Source) -> bool:
        return source.source_type is SourceType.MARKDOWN

    def parse(self, source: Source) -> Document:
        path = source_path(source)
        text, encoding = read_text(path, source.uri)
        lines = text.splitlines()
        units: list[DocumentUnit] = []
        headings: list[tuple[int, str]] = []
        fence = None
        section: list[str] = []
        section_start = 1
        section_path: tuple[str, ...] = ()

        def flush() -> None:
            content, start, end = trimmed_lines("\n".join(section), section_start)
            if content:
                units.append(
                    DocumentUnit(
                        text=content,
                        position=SourcePosition(
                            line_start=start,
                            line_end=end,
                            heading_path=section_path,
                        ),
                        metadata={"format": "markdown"},
                    )
                )

        for line_number, line in enumerate(lines, start=1):
            marker = _FENCE.match(line)
            if fence is not None:
                section.append(line)
                if marker and marker[1].startswith(fence) and not marker[2].strip():
                    fence = None
                continue
            if marker:
                fence = marker[1]
                section.append(line)
                continue
            match = _HEADING.match(line)
            if match:
                flush()
                level = len(match.group(1))
                heading = re.sub(r"\s+#+$", "", match.group(2)).strip()
                section_path = push_heading(headings, level, heading)
                section = [line]
                section_start = line_number
            else:
                section.append(line)
        flush()

        if not units:
            raise DocumentParseError(source.uri, "文件不包含可解析文本")
        return Document(
            source_id=source.id,
            title=source.title,
            units=tuple(units),
            metadata={"format": "markdown", "filename": path.name, "encoding": encoding},
        )

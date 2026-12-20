"""Shared, deliberately small helpers for local-file parsers."""

from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

from ragdb.domain.errors import DocumentParseError
from ragdb.domain.models import Source


def source_path(source: Source) -> Path:
    """Resolve and validate a plain path or local ``file://`` URI."""
    if source.uri.lower().startswith("file:"):
        parsed = urlparse(source.uri)
        if parsed.netloc not in ("", "localhost"):
            raise DocumentParseError(source.uri, "仅支持本地 file URI")
        # url2pathname already unescapes percent-encoded bytes. A second
        # decoding could silently select a different file named with spaces.
        path = Path(url2pathname(parsed.path))
    else:
        path = Path(source.uri)

    if not path.is_file():
        raise DocumentParseError(source.uri, "文件不存在或不是普通文件")
    return path


def non_whitespace_count(text: str) -> int:
    return sum(not char.isspace() for char in text)


def trimmed_lines(text: str, first_line: int = 1) -> tuple[str, int, int]:
    """Keep physical line numbers when removing surrounding blank lines."""
    first_line += text.count("\n", 0, len(text) - len(text.lstrip()))
    text = text.strip()
    return text, first_line, first_line + text.count("\n")


def push_heading(stack: list[tuple[int, str]], level: int, title: str) -> tuple[str, ...]:
    """Heading levels can skip numbers. Track the actual level of each parent."""
    while stack and stack[-1][0] >= level:
        stack.pop()
    stack.append((level, title))
    return tuple(name for _, name in stack)

"""Text for source locations and answer citations in the desktop and CLI."""

from ragdb.domain.models import ArtifactCitation, MessageCitation, SourcePosition


def format_source_position(position: SourcePosition) -> str:
    parts = []
    if position.page is not None:
        parts.append(f"第 {position.page} 页")
    if position.slide is not None:
        parts.append(f"第 {position.slide} 张幻灯片")
    if position.line_start is not None:
        start = position.line_start
        lines = f"{start}–{position.line_end}" if position.line_end and position.line_end != start else str(start)
        parts.append(f"第 {lines} 行")
    if position.heading_path:
        parts.append(" / ".join(position.heading_path))
    if position.code_symbol:
        parts.append(position.code_symbol)
    if position.anchor:
        parts.append(f"#{position.anchor}")
    return " · ".join(parts)


def format_citation(citation: MessageCitation | ArtifactCitation) -> str:
    lines = [f"[{citation.display_index}] {citation.source_title}", citation.source_uri]
    location = format_source_position(citation.position)
    if location:
        lines.append(location)
    if citation.excerpt:
        lines.extend(("", citation.excerpt))
    return "\n".join(lines)

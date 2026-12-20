"""Parsed positions must still identify the right text after chunking."""

from uuid import uuid4

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from pptx import Presentation
from pptx.util import Inches
import pytest

from ragdb.domain.enums import SourceType
from ragdb.infrastructure.chunking import CodeChunker, TextChunker
from ragdb.infrastructure.chunking._common import _split_with_overlap
from ragdb.infrastructure.parsers.code import CodeParser
from ragdb.infrastructure.parsers.markdown import MarkdownParser
from ragdb.infrastructure.parsers.powerpoint import PowerPointParser
from ragdb.infrastructure.parsers.text import TextParser
from ragdb.infrastructure.parsers.word import WordParser


def _chunks(chunker, document):
    return chunker.chunk(document, uuid4(), "b" * 64, generation=1)


@pytest.mark.parametrize("marker", ["```", "~~~~"])
def test_markdown_fences_and_skipped_heading_levels_keep_their_parent(tmp_path, make_source, marker):
    path = tmp_path / "guide.md"
    path.write_text(
        f"# C#\n### First\n{marker}python\n# comment\n{marker[0] * 3} example\n## still code\n"
        f"{marker}\n\n### Second ###\nend\n", encoding="utf-8",
    )
    document = MarkdownParser().parse(make_source(path, SourceType.MARKDOWN))
    chunks = _chunks(TextChunker(), document)
    assert [c.position.heading_path for c in chunks] == [("C#",), ("C#", "First"), ("C#", "Second")]
    assert "# comment" in chunks[1].text and "## still code" in chunks[1].text
    assert [(c.position.line_start, c.position.line_end) for c in chunks] == [(1, 1), (2, 7), (9, 10)]


def test_same_markdown_heading_does_not_merge_distinct_line_ranges(tmp_path, make_source):
    path = tmp_path / "duplicate.md"
    path.write_text("\nintro\n\n# Note\none\n\n# Note\ntwo", encoding="utf-8")
    document = MarkdownParser().parse(make_source(path, SourceType.MARKDOWN))
    chunks = _chunks(TextChunker(), document)
    assert [(c.position.line_start, c.position.line_end) for c in chunks] == [(2, 2), (4, 5), (7, 8)]


def test_docx_tables_keep_their_own_metadata_and_section(tmp_path, make_source):
    word = Document()
    word.add_heading("Guide", level=1)
    word.add_heading("Spring", level=3)
    word.add_heading("Autumn", level=3)
    word.add_paragraph("Rates")
    for label in ("Fee", "Materials"):
        table = word.add_table(rows=1, cols=2)
        table.cell(0, 0).text = label
        table.cell(0, 1).text = "100"
    word.add_paragraph("Total 200")
    path = tmp_path / "rates.docx"
    word.save(path)
    chunks = _chunks(TextChunker(), WordParser().parse(make_source(path, SourceType.WORD)))

    tables = [c for c in chunks if c.metadata["block_type"] == "table"]
    assert [(c.metadata["table_index"], c.text) for c in tables] == [(1, "Fee | 100"), (2, "Materials | 100")]
    assert all(c.position.heading_path == ("Guide", "Autumn") for c in tables)
    assert chunks[-1].text == "Total 200"


def test_docx_positions_track_actual_paragraphs_and_tables(tmp_path, make_source):
    word = Document()
    word.add_paragraph("首段正文")
    word.add_paragraph("")
    word.add_paragraph("另一段正文")
    word.add_paragraph("最后的说明")
    table = word.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "费用"
    path = tmp_path / "positions.docx"
    word.save(path)
    document = WordParser().parse(make_source(path, SourceType.WORD))
    chunks = _chunks(TextChunker(12, 0), document)
    assert [c.text for c in chunks] == ["首段正文\n\n另一段正文", "最后的说明", "费用"]
    assert [(c.metadata["paragraph_index"], c.metadata["paragraph_end"]) for c in chunks[:2]] == [(1, 3), (4, 4)]
    assert [c.position.anchor for c in chunks] == ["第 1–3 段", "第 4 段", "表 1"]


def test_word_recognizes_locally_named_chinese_heading_styles(tmp_path, make_source):
    word = Document()
    for label in ("标题 1", "标题3"):
        style = word.styles.add_style(label, WD_STYLE_TYPE.PARAGRAPH)
        word.add_paragraph(f"章节{label[-1]}", style=style)
    word.add_paragraph("正文")
    path = tmp_path / "本地样式.docx"
    word.save(path)
    document = WordParser().parse(make_source(path, SourceType.WORD))
    assert document.units[-1].position.heading_path == ("章节1", "章节3")


def test_powerpoint_preserves_nested_group_text_and_physical_slide(tmp_path, make_source):
    deck = Presentation()
    deck.slides.add_slide(deck.slide_layouts[6])
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    outer = slide.shapes.add_group_shape()
    inner = outer.shapes.add_group_shape()
    inner.shapes.add_textbox(Inches(0), Inches(0), Inches(2), Inches(1)).text = "第一条数据"
    outer.shapes.add_textbox(Inches(0), Inches(1), Inches(2), Inches(1)).text = "第二条数据"
    path = tmp_path / "组图.pptx"
    deck.save(path)
    document = PowerPointParser().parse(make_source(path, SourceType.POWERPOINT))
    unit, = document.units
    assert unit.text == "第一条数据\n第二条数据"
    assert unit.position.slide == 2 and unit.metadata["shape_text_count"] == 2


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_text_overlap_keeps_exact_source_lines_even_with_leading_blanks(tmp_path, make_source, newline):
    lines = ["", " ", "row001", "row002", "row003", "row004", "row005", ""]
    path = tmp_path / "rows.txt"
    path.write_bytes(newline.join(lines).encode("utf-8"))
    document = TextParser().parse(make_source(path, SourceType.TEXT))
    chunks = _chunks(TextChunker(max_characters=14, overlap_characters=7), document)
    assert [(c.position.line_start, c.position.line_end) for c in chunks] == [(3, 4), (4, 5), (5, 6), (6, 7)]
    for c in chunks:
        assert c.text.splitlines() == lines[c.position.line_start - 1 : c.position.line_end]


def test_code_chunk_positions_include_decorators_and_respect_split_ranges(tmp_path, make_source):
    lines = ["", "@cache", "def load():", "    x = 1234", "    y = 5678", "    return x + y"]
    path = tmp_path / "loader.py"
    path.write_text("\n".join(lines), encoding="utf-8")
    document = CodeParser().parse(make_source(path, SourceType.CODE))
    chunks = _chunks(CodeChunker(max_characters=25, overlap_characters=0), document)
    assert len(chunks) > 1
    assert chunks[0].text.startswith("@cache") and chunks[0].position.line_start == 2
    assert chunks[-1].position.line_end == 6
    for c in chunks:
        assert c.position.code_symbol == "load"
        assert c.text in "\n".join(lines[c.position.line_start - 1 : c.position.line_end])
        assert c.position.line_end - c.position.line_start == c.text.count("\n")


def test_large_text_split_is_bounded_by_the_window_and_keeps_every_character():
    class BoundedText(str):
        def __getitem__(self, key):
            if isinstance(key, slice):
                assert len(range(*key.indices(len(self)))) <= 1200
            return super().__getitem__(key)

    text = BoundedText("甲乙丙丁。" * 10000)
    chunks = _split_with_overlap(text, 1200, 200)
    assert all(len(c) <= 1200 for c in chunks)
    assert chunks[0] + "".join(c[200:] for c in chunks[1:]) == text

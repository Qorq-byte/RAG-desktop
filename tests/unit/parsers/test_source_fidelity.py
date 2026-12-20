"""Local file identity, sparse PDF handling and OCR cleanup."""

from pathlib import Path
import subprocess
import tempfile

import pymupdf
import pytest

from ragdb.domain.enums import SourceType
from ragdb.domain.errors import DocumentParseError
from ragdb.infrastructure.parsers._common import source_path
from ragdb.infrastructure.parsers.ocr import TesseractOcr
from ragdb.infrastructure.parsers.pdf import PdfParser
from ragdb.infrastructure.parsers.text import TextParser


def test_literal_percent_escape_in_filename_reads_only_the_selected_file(tmp_path, make_source):
    selected = tmp_path / "课程%20笔记 #1.txt"
    selected.write_text("指定文件", encoding="utf-8")
    (tmp_path / "课程 笔记 #1.txt").write_text("另一份文件", encoding="utf-8")
    source = make_source(selected, SourceType.TEXT).model_copy(update={"uri": selected.as_uri()})

    assert source_path(source) == selected
    assert TextParser().parse(source).units[0].text == "指定文件"


def test_remote_file_uri_is_rejected_before_opening(tmp_path, make_source):
    remote = make_source(tmp_path / "local.txt", SourceType.TEXT).model_copy(
        update={"uri": "file://non-local.invalid/doc.txt"}
    )
    with pytest.raises(DocumentParseError, match="仅支持本地"):
        source_path(remote)


def test_plain_text_rejects_binary_null_bytes_but_accepts_utf16_bom(tmp_path, make_source):
    path = tmp_path / "两种编码.txt"
    path.write_bytes("中文 123".encode("utf-16"))
    source = make_source(path, SourceType.TEXT)
    assert TextParser().parse(source).units[0].text == "中文 123"
    path.write_bytes(b"header\0payload\0\0")
    with pytest.raises(DocumentParseError, match="UTF-8"):
        TextParser().parse(source)


@pytest.mark.parametrize("ocr", [None, lambda *_: "  "])
def test_pdf_keeps_short_native_text_with_or_without_ocr(tmp_path, make_source, ocr):
    path = tmp_path / "short.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "Ref 9831")
        pdf.save(path)

    document = PdfParser(ocr_page=ocr).parse(make_source(path, SourceType.PDF))
    unit, = document.units
    assert unit.text == "Ref 9831"
    assert unit.metadata["character_count"] == 7
    assert unit.position.page == 1


def test_pdf_ocr_counts_final_text_and_handles_empty_output(tmp_path, make_source):
    path = tmp_path / "scan.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page()
        pdf.save(path)
    source = make_source(path, SourceType.PDF)
    parsed = PdfParser(ocr_page=lambda page, _: "编号 123" if page.number == 1 else "").parse(source)
    unit, = parsed.units
    assert unit.position.page == 2
    assert unit.metadata["character_count"] == 5
    with pytest.raises(DocumentParseError, match="OCR"):
        PdfParser(ocr_page=lambda *_: " ").parse(source)


@pytest.mark.parametrize(
    ("recognized", "expected"),
    [("", "Ref 9831"), ("Ref 9831\nNew", "Ref 9831\nNew"), ("New", "Ref 9831\nNew")],
)
def test_pdf_image_ocr_preserves_native_label(tmp_path, make_source, recognized, expected):
    path = tmp_path / "mixed.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((72, 72), "Ref 9831")
        page.insert_image(pymupdf.Rect(72, 90, 120, 128), stream=page.get_pixmap().tobytes("png"))
        pdf.save(path)

    doc = PdfParser(ocr_page=lambda *_: recognized).parse(make_source(path, SourceType.PDF))
    assert doc.units[0].text == expected


@pytest.mark.parametrize("outcome", ["success", "failed", "timeout"])
def test_tesseract_removes_page_images_on_every_exit(tmp_path, monkeypatch, outcome):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    executable = tmp_path / "test-ocr"
    executable.touch()
    seen = []

    def recognize(command, **kwargs):
        path = Path(command[1])
        assert path.is_relative_to(tmp_path)
        assert path.read_bytes().startswith(b"\x89PNG")
        seen.append(path)
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return subprocess.CompletedProcess(command, int(outcome == "failed"), "scan 123\n", "error")

    monkeypatch.setattr(subprocess, "run", recognize)
    ocr = TesseractOcr(executable, "chi_sim+eng", 72)
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=120, height=60)
        if outcome == "success":
            assert ocr.recognize_page(page, "file:///scan.pdf") == "scan 123"
        else:
            with pytest.raises(DocumentParseError, match="Tesseract"):
                ocr.recognize_page(page, "file:///scan.pdf")
    assert seen and not seen[0].exists()
    assert list(tmp_path.iterdir()) == [executable]

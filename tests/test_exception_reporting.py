"""Regression tests for conversion exception reporting."""

import logging
from types import SimpleNamespace

import pytest

from conversions import documents, pdf
from core.errors import ConversionError


def _one_record(caplog, logger_name):
    records = [record for record in caplog.records if record.name == logger_name]
    assert len(records) == 1
    return records[0]


def _run_with_font(font):
    return SimpleNamespace(
        text="text",
        font=font,
        bold=False,
        italic=False,
        underline=False,
    )


class _Font:
    def __init__(self, *, color=None, highlight_error=False):
        self.superscript = False
        self.subscript = False
        self.strike = False
        self.size = None
        self.color = color or SimpleNamespace(rgb=None)
        self.all_caps = False
        self.small_caps = False
        self._highlight_error = highlight_error

    @property
    def highlight_color(self):
        if self._highlight_error:
            raise RuntimeError("synthetic highlight failure")
        return None


def test_run_html_unexpected_color_error_propagates():
    class BrokenColor:
        @property
        def rgb(self):
            raise RuntimeError("synthetic colour failure")

    with pytest.raises(RuntimeError, match="synthetic colour failure"):
        documents._run_html(_run_with_font(_Font(color=BrokenColor())))


def test_run_html_unexpected_highlight_error_propagates():
    with pytest.raises(RuntimeError, match="synthetic highlight failure"):
        documents._run_html(_run_with_font(_Font(highlight_error=True)))


def test_paragraph_style_unexpected_alignment_error_propagates():
    class BrokenParagraph:
        paragraph_format = SimpleNamespace(line_spacing=None)

        @property
        def alignment(self):
            raise RuntimeError("synthetic alignment failure")

    with pytest.raises(RuntimeError, match="synthetic alignment failure"):
        documents._paragraph_style(BrokenParagraph())


def test_paragraph_style_unexpected_indent_error_propagates():
    class BrokenFormat:
        @property
        def left_indent(self):
            raise RuntimeError("synthetic indent failure")

    paragraph = SimpleNamespace(alignment=None, paragraph_format=BrokenFormat())
    with pytest.raises(RuntimeError, match="synthetic indent failure"):
        documents._paragraph_style(paragraph)


def test_cell_style_unexpected_width_error_propagates():
    class BrokenCell:
        _tc = SimpleNamespace(tcPr=None)

        @property
        def width(self):
            raise RuntimeError("synthetic width failure")

    with pytest.raises(RuntimeError, match="synthetic width failure"):
        documents._cell_style(BrokenCell())


def test_docx_title_metadata_error_logged_and_falls_back(caplog):
    class BrokenDocument:
        @property
        def core_properties(self):
            raise RuntimeError("synthetic title failure")

    with caplog.at_level(logging.WARNING, logger="conversions.documents"):
        assert documents._docx_title(BrokenDocument(), "fallback-stem") == "fallback-stem"

    record = _one_record(caplog, "conversions.documents")
    assert "docx title metadata unreadable" in record.message
    assert "error_type=RuntimeError" in record.message
    assert "synthetic title failure" not in record.message
    assert "fallback-stem" not in record.message


def test_pdf_decrypt_error_logged_and_rejected(monkeypatch, tmp_path, caplog):
    class BrokenEncryptedReader:
        is_encrypted = True

        def decrypt(self, password):
            assert password == ""
            raise RuntimeError("synthetic decrypt failure")

    monkeypatch.setattr("pypdf.PdfReader", lambda _path: BrokenEncryptedReader())

    with caplog.at_level(logging.WARNING, logger="conversions.pdf"):
        with pytest.raises(ConversionError, match="password-protected"):
            pdf._open(tmp_path / "input.pdf")

    record = _one_record(caplog, "conversions.pdf")
    assert "pdf empty-password decryption failed" in record.message
    assert "error_type=RuntimeError" in record.message
    assert "synthetic decrypt failure" not in record.message


def test_pdf_page_text_error_logged_and_page_falls_back_to_empty(monkeypatch, tmp_path, caplog):
    class BrokenPage:
        def extract_text(self):
            raise RuntimeError("synthetic extraction failure")

    class FakeReader:
        is_encrypted = False
        pages = [BrokenPage()]

    monkeypatch.setattr("pypdf.PdfReader", lambda _path: FakeReader())
    input_path = tmp_path / "broken.pdf"
    input_path.write_bytes(b"%PDF-not-really-a-pdf")
    output_path = tmp_path / "out.txt"

    with caplog.at_level(logging.WARNING, logger="conversions.pdf"):
        result = pdf.to_txt(input_path, output_path, {})

    assert output_path.read_text(encoding="utf-8") == ""
    assert any("No text could be recognised" in note for note in result.notes)
    record = _one_record(caplog, "conversions.pdf")
    assert "pdf text extraction failed" in record.message
    assert "page=1" in record.message
    assert "error_type=RuntimeError" in record.message
    assert "synthetic extraction failure" not in record.message

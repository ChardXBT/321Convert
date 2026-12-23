import io
import itertools
import json
import zipfile
from types import SimpleNamespace

import pytest
from docx import Document

from conversions import pdf as pdf_module
from core import config
from core.errors import ConversionError
from tests import samples


def notes_of(response):
    return json.loads(response.headers.get("X-Conversion-Notes", "[]"))


def _forbid_ocr(monkeypatch):
    from conversions import ocr

    def fail(_image):
        raise AssertionError("selectable text must not use OCR")

    monkeypatch.setattr(ocr, "recognize", fail)


def test_pdf_to_txt_two_pages(client, monkeypatch):
    _forbid_ocr(monkeypatch)
    response = samples.convert(
        client,
        "doc.pdf",
        samples.pdf_text(["alpha page selectable text", "beta page selectable text"]),
        "txt",
    )
    assert response.status_code == 200
    assert response.mimetype == "text/plain"
    text = response.data.decode("utf-8")
    assert "alpha page" in text and "beta page" in text


def test_pdf_to_docx_text_and_page_break(client):
    response = samples.convert(
        client, "doc.pdf", samples.pdf_text(["first page text", "second page text"]), "docx"
    )
    assert response.status_code == 200
    document = Document(io.BytesIO(response.data))
    text = "\n".join(p.text for p in document.paragraphs)
    assert "first page text" in text and "second page text" in text
    xml = document.element.xml
    assert "w:br" in xml and 'type="page"' in xml


def test_pdf_to_docx_embeds_images(client):
    response = samples.convert(client, "img.pdf", samples.pdf_with_image(), "docx")
    assert response.status_code == 200
    document = Document(io.BytesIO(response.data))
    assert len(document.inline_shapes) >= 1


def test_owner_only_encrypted_pdf_works(client, monkeypatch):
    _forbid_ocr(monkeypatch)
    response = samples.convert(client, "own.pdf", samples.pdf_owner_only(), "txt")
    assert response.status_code == 200
    assert b"secret" in response.data


def test_user_password_pdf_rejected(client):
    response = samples.convert(client, "pw.pdf", samples.pdf_encrypted(), "txt")
    assert response.status_code == 422
    assert b"password-protected" in response.data


@pytest.mark.parametrize(
    ("text", "expected_ocr_calls"),
    [
        ("hi", 1),
        ("12345678901", 1),
        ("123456789012", 0),
        ("ab cd ef gh", 1),
    ],
)
def test_pdf_ocr_text_threshold(client, monkeypatch, text, expected_ocr_calls):
    from conversions import ocr

    calls = []

    def fake_recognize(_image):
        calls.append(1)
        return ""

    monkeypatch.setattr(ocr, "recognize", fake_recognize)
    response = samples.convert(client, "threshold.pdf", samples.pdf_text([text]), "txt")
    assert response.status_code == 200
    assert len(calls) == expected_ocr_calls


@pytest.mark.ocr
def test_blank_pdf_notes_no_text(client):
    response = samples.convert(client, "blank.pdf", samples.pdf_blank(), "txt")
    assert response.status_code == 200
    assert any("No text could be recognised" in note for note in notes_of(response))


def test_pdf_single_page_png(client):
    response = samples.convert(client, "one.pdf", samples.pdf_text(["x"]), "png")
    assert response.status_code == 200
    assert response.mimetype == "image/png"


def test_pdf_render_bitmap_capped(client):
    from PIL import Image

    response = samples.convert(client, "huge.pdf", samples.pdf_huge_page(), "png")
    assert response.status_code == 200
    image = Image.open(io.BytesIO(response.data))
    assert max(image.size) <= 4000


def test_pdf_multi_page_zip(client):
    response = samples.convert(client, "three.pdf", samples.pdf_text(["a", "b", "c"]), "png")
    assert response.status_code == 200
    assert response.mimetype == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(response.data)).namelist()
    assert names == ["page-001.png", "page-002.png", "page-003.png"]


def test_pdf_render_page_cap(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_PDF_RENDER_PAGES", 2)
    response = samples.convert(client, "three.pdf", samples.pdf_text(["a", "b", "c"]), "png")
    assert response.status_code == 200
    assert len(zipfile.ZipFile(io.BytesIO(response.data)).namelist()) == 2
    assert any("first 2 pages" in note for note in notes_of(response))


def test_pdf_to_jpg_quality_changes_size(client):
    small = samples.convert(client, "q.pdf", samples.pdf_text(["text"]), "jpg", quality=20)
    large = samples.convert(client, "q.pdf", samples.pdf_text(["text"]), "jpg", quality=95)
    assert small.status_code == 200 and large.status_code == 200
    assert len(small.data) != len(large.data)


@pytest.mark.parametrize("quality", ["-1", "0", "101", "abc"])
def test_pdf_to_jpg_quality_validation(client, quality):
    response = samples.convert(client, "q.pdf", samples.pdf_text(["text"]), "jpg", quality=quality)
    assert response.status_code == 400


def test_pdf_page_limit(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_PDF_PAGES", 1)
    response = samples.convert(client, "two.pdf", samples.pdf_text(["a", "b"]), "txt")
    assert response.status_code == 422
    assert b"limited to" in response.data


@pytest.mark.ocr
def test_pdf_to_docx_notes_blank(client):
    response = samples.convert(client, "blank.pdf", samples.pdf_blank(), "docx")
    assert response.status_code == 200
    assert any("No text could be recognised" in note for note in notes_of(response))


class _FakePage:
    def __init__(self, text="", images=()):
        self._text = text
        self.images = list(images)

    def extract_text(self):
        return self._text


class _FakeReader:
    is_encrypted = False

    def __init__(self, pages, metadata=None):
        self.pages = pages
        self.metadata = metadata


def _write_input(tmp_path, data, name="input.pdf"):
    payload = data.getvalue() if hasattr(data, "getvalue") else data
    path = tmp_path / name
    path.write_bytes(payload)
    return path


def _blank_pdf_bytes(count):
    from pypdf import PdfWriter

    buffer = io.BytesIO()
    writer = PdfWriter()
    for _ in range(count):
        writer.add_blank_page(width=100, height=100)
    writer.write(buffer)
    return buffer.getvalue()


def _reader_with_text_pages(count):
    return _FakeReader([_FakePage("selectable text") for _ in range(count)])


def _use_reader(monkeypatch, pages, metadata=None):
    reader = _FakeReader(pages, metadata)
    monkeypatch.setattr("pypdf.PdfReader", lambda _path: reader)


def _install_clock(monkeypatch, times):
    values = itertools.chain(times, itertools.repeat(times[-1]))
    monkeypatch.setattr(pdf_module, "time", SimpleNamespace(monotonic=lambda: next(values)))


def test_to_txt_unicode_line_endings_and_trailing_space(tmp_path, monkeypatch):
    _use_reader(
        monkeypatch,
        [
            _FakePage("Café\r\nnaïve   \r\n\nsecond line\t "),
            _FakePage("Grüße über alles  "),
        ],
    )
    input_path = _write_input(tmp_path, b"pdf")
    output_path = tmp_path / "out.txt"

    result = pdf_module.to_txt(input_path, output_path, {})

    assert output_path.read_text(encoding="utf-8") == "Café\nnaïve\n\nsecond line\n\nGrüße über alles"
    assert result.path == str(output_path)
    assert result.extension == "txt"
    assert result.notes == []


def test_to_txt_scanned_threshold_boundary(tmp_path, monkeypatch):
    from conversions import ocr

    monkeypatch.setattr(config, "OCR_MIN_TEXT_CHARS", 12)
    calls = []

    def recognize(_image):
        calls.append(1)
        return ""

    monkeypatch.setattr(ocr, "recognize", recognize)
    input_path = _write_input(tmp_path, samples.pdf_text(["x" * 12, "y" * 11, ""]))
    output_path = tmp_path / "out.txt"

    pdf_module.to_txt(input_path, output_path, {})

    assert len(calls) == 2
    text = output_path.read_text(encoding="utf-8")
    assert "x" * 12 in text and "y" * 11 in text


def test_to_txt_applies_ocr_page_text_and_notes(tmp_path, monkeypatch):
    from conversions import ocr

    monkeypatch.setattr(ocr, "recognize", lambda _image: "recognised écriture")
    input_path = _write_input(tmp_path, samples.pdf_text(["selectable words", ""]))
    output_path = tmp_path / "out.txt"

    result = pdf_module.to_txt(input_path, output_path, {})

    assert output_path.read_text(encoding="utf-8") == "selectable words\n\nrecognised écriture"
    assert "Text on page(s) 2 was recognised with OCR; check it for errors." in result.notes


@pytest.mark.parametrize("payload", [b"", b"not a PDF"], ids=["empty", "malformed"])
@pytest.mark.parametrize(
    ("converter", "suffix"),
    [
        (pdf_module.to_txt, "txt"),
        (pdf_module.to_docx, "docx"),
        (pdf_module.to_images, "png"),
    ],
)
def test_public_converters_reject_empty_or_malformed_pdf(tmp_path, converter, suffix, payload):
    input_path = _write_input(tmp_path, payload)

    with pytest.raises(ConversionError):
        converter(input_path, tmp_path / f"out.{suffix}", {})


@pytest.mark.parametrize(
    ("converter", "suffix"),
    [
        (pdf_module.to_txt, "txt"),
        (pdf_module.to_docx, "docx"),
        (pdf_module.to_images, "png"),
    ],
)
def test_zero_page_pdf_rejected_by_all_public_converters(tmp_path, converter, suffix):
    input_path = _write_input(tmp_path, _blank_pdf_bytes(0))

    with pytest.raises(ConversionError):
        converter(input_path, tmp_path / f"out.{suffix}", {})


@pytest.mark.parametrize(
    ("converter", "suffix"),
    [
        (pdf_module.to_txt, "txt"),
        (pdf_module.to_docx, "docx"),
        (pdf_module.to_images, "png"),
    ],
)
def test_user_password_pdf_rejected_direct(tmp_path, converter, suffix):
    input_path = _write_input(tmp_path, samples.pdf_encrypted())

    with pytest.raises(ConversionError):
        converter(input_path, tmp_path / f"out.{suffix}", {})


def test_to_images_owner_only_pdf_opens(tmp_path):
    input_path = _write_input(tmp_path, samples.pdf_owner_only())
    output_path = tmp_path / "out.png"

    result = pdf_module.to_images(input_path, output_path, {})

    assert result.path == str(output_path)
    assert result.extension == "png"
    assert output_path.is_file()


def test_to_txt_page_limit_exact_and_over_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MAX_PDF_PAGES", 2)
    monkeypatch.setattr(
        "pypdf.PdfReader",
        lambda path: _reader_with_text_pages(2 if str(path).endswith("two.pdf") else 3),
    )
    two = _write_input(tmp_path, b"two", name="two.pdf")
    three = _write_input(tmp_path, b"three", name="three.pdf")

    result = pdf_module.to_txt(two, tmp_path / "two.txt", {})

    assert result.extension == "txt"
    with pytest.raises(ConversionError, match="limited to 2 pages"):
        pdf_module.to_txt(three, tmp_path / "three.txt", {})


def test_to_docx_paragraphs_unicode_and_metadata(tmp_path, monkeypatch):
    _use_reader(
        monkeypatch,
        [_FakePage("  Café   first  \nline\n\n\n Second\tparagraph  \n\n\nThird  ")],
        metadata={"/Title": "  " + "T" * 250 + "  "},
    )
    input_path = _write_input(tmp_path, b"pdf")
    output_path = tmp_path / "out.docx"

    result = pdf_module.to_docx(input_path, output_path, {})

    document = Document(output_path)
    assert [paragraph.text for paragraph in document.paragraphs] == [
        "Café first line",
        "Second paragraph",
        "Third",
    ]
    assert document.core_properties.title == "T" * 200
    assert result.notes == []


def test_to_docx_embedded_image_size_boundary_duplicates_and_bad_data(tmp_path, monkeypatch):
    payload = samples.png((8, 8)).getvalue()
    monkeypatch.setattr(config, "MAX_EMBEDDED_IMAGE_BYTES", len(payload))
    images = [
        SimpleNamespace(data=payload),
        SimpleNamespace(data=payload),
        SimpleNamespace(data=payload + b"x"),
        SimpleNamespace(data=b"not an image"),
        SimpleNamespace(data=b""),
    ]
    _use_reader(monkeypatch, [_FakePage("selectable text", images)])
    input_path = _write_input(tmp_path, b"pdf")
    output_path = tmp_path / "out.docx"

    pdf_module.to_docx(input_path, output_path, {})

    assert len(Document(output_path).inline_shapes) == 2


def test_to_docx_embedded_image_count_cap_across_pages(tmp_path, monkeypatch):
    payload = samples.png((8, 8)).getvalue()
    monkeypatch.setattr(config, "MAX_EMBEDDED_IMAGES", 2)
    first_images = [SimpleNamespace(data=payload) for _ in range(3)]
    second_images = [SimpleNamespace(data=payload) for _ in range(2)]
    _use_reader(
        monkeypatch,
        [
            _FakePage("selectable text", first_images),
            _FakePage("more selectable text", second_images),
        ],
    )
    input_path = _write_input(tmp_path, b"pdf")
    output_path = tmp_path / "out.docx"

    pdf_module.to_docx(input_path, output_path, {})

    assert len(Document(output_path).inline_shapes) == 2


def test_to_txt_ocr_page_cap_exact_boundary(tmp_path, monkeypatch):
    from conversions import ocr

    monkeypatch.setattr(config, "OCR_MAX_PAGES", 2)
    calls = []

    def recognize(image):
        calls.append(image.size)
        return ""

    monkeypatch.setattr(ocr, "recognize", recognize)
    input_path = _write_input(tmp_path, _blank_pdf_bytes(2))

    result = pdf_module.to_txt(input_path, tmp_path / "out.txt", {})

    assert len(calls) == 2
    assert not any("OCR stopped" in note for note in result.notes)


def test_to_txt_ocr_time_budget_exact_boundary_stops_before_page(tmp_path, monkeypatch):
    from conversions import ocr

    monkeypatch.setattr(config, "OCR_TIME_BUDGET", 10.0)
    _install_clock(monkeypatch, [0.0, 10.0])
    calls = []

    def recognize(_image):
        calls.append(1)
        return "ocr text"

    monkeypatch.setattr(ocr, "recognize", recognize)
    input_path = _write_input(tmp_path, _blank_pdf_bytes(1))

    result = pdf_module.to_txt(input_path, tmp_path / "out.txt", {})

    assert calls == []
    assert any("stopped after 0 page(s)" in note for note in result.notes)


def test_to_txt_ocr_predictive_exact_boundary_allows_page(tmp_path, monkeypatch):
    from conversions import ocr

    monkeypatch.setattr(config, "OCR_TIME_BUDGET", 10.0)
    _install_clock(monkeypatch, [0.0, 0.0, 0.0, 5.0, 5.0, 5.0, 10.0])
    calls = []

    def recognize(_image):
        calls.append(1)
        return "ocr text"

    monkeypatch.setattr(ocr, "recognize", recognize)
    input_path = _write_input(tmp_path, _blank_pdf_bytes(2))

    result = pdf_module.to_txt(input_path, tmp_path / "out.txt", {})

    assert len(calls) == 2
    assert not any("time limit" in note for note in result.notes)


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (-100.0, -100.0),
        (-100.0, 100.0),
        (100.0, -100.0),
        (0.0, 100.0),
        (100.0, 0.0),
    ],
    ids=["negative-negative", "negative-width", "negative-height", "zero-width", "zero-height"],
)
def test_to_images_rejects_negative_negative_page_size(tmp_path, monkeypatch, width, height):
    from PIL import Image

    class Bitmap:
        def to_pil(self):
            return Image.new("RGB", (1, 1))

        def close(self):
            pass

    class InvalidPage:
        def __init__(self):
            self.scales = []

        def get_size(self):
            return (width, height)

        def render(self, scale):
            self.scales.append(scale)
            return Bitmap()

        def close(self):
            pass

    class FakeDocument:
        def __init__(self, page):
            self.page = page

        def __len__(self):
            return 1

        def __getitem__(self, _index):
            return self.page

        def close(self):
            pass

    page = InvalidPage()
    monkeypatch.setattr("pypdfium2.PdfDocument", lambda _path: FakeDocument(page))
    input_path = _write_input(tmp_path, b"pdf")

    with pytest.raises(ConversionError, match="invalid page size"):
        pdf_module.to_images(input_path, tmp_path / "out.png", {})
    assert page.scales == []


def test_to_images_single_page_png_with_missing_quality_key(tmp_path):
    from PIL import Image

    input_path = _write_input(tmp_path, samples.pdf_text(["render me"]))
    output_path = tmp_path / "out.png"

    result = pdf_module.to_images(input_path, output_path, {})

    assert result.path == str(output_path)
    assert result.extension == "png"
    assert result.notes == []
    with Image.open(output_path) as image:
        image.load()
        assert image.format == "PNG"
        assert image.width > 0 and image.height > 0


@pytest.mark.parametrize("quality", [1, 100])
def test_to_images_jpg_quality_boundaries(tmp_path, quality):
    from PIL import Image

    input_path = _write_input(tmp_path, samples.pdf_text(["quality"]))
    output_path = tmp_path / "out.jpg"

    result = pdf_module.to_images(input_path, output_path, {"quality": quality})

    assert result.extension == "jpg"
    with Image.open(output_path) as image:
        image.load()
        assert image.format == "JPEG"


def test_to_images_jpg_missing_quality_uses_default_82(tmp_path):
    input_path = _write_input(tmp_path, samples.pdf_text(["quality"]))
    default_output = tmp_path / "default.jpg"
    explicit_output = tmp_path / "explicit.jpg"
    low_output = tmp_path / "low.jpg"

    default_result = pdf_module.to_images(input_path, default_output, {})
    explicit_result = pdf_module.to_images(input_path, explicit_output, {"quality": 82})
    pdf_module.to_images(input_path, low_output, {"quality": 1})

    assert default_result.extension == explicit_result.extension == "jpg"
    assert default_output.read_bytes() == explicit_output.read_bytes()
    assert default_output.read_bytes() != low_output.read_bytes()


def test_to_images_render_page_cap_exact_boundary(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MAX_PDF_RENDER_PAGES", 3)
    input_path = _write_input(tmp_path, samples.pdf_text(["a", "b", "c"]))

    result = pdf_module.to_images(input_path, tmp_path / "out.png", {})

    assert result.extension == "zip"
    assert result.notes == []
    with zipfile.ZipFile(result.path) as archive:
        assert archive.namelist() == ["page-001.png", "page-002.png", "page-003.png"]

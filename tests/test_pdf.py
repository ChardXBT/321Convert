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


def _partial_raster_fixture(monkeypatch, count, failure=None, fail_index=0):
    from pathlib import Path

    from pypdfium2 import PdfiumError

    events = []

    class Document:
        def __len__(self):
            return count

        def __getitem__(self, index):
            events.append(("open", index))
            if failure == "open" and index == fail_index:
                raise PdfiumError("synthetic page open detail")
            return Page(index)

        def close(self):
            events.append(("document_close", None))

    class Page:
        def __init__(self, index):
            self.index = index

        def close(self):
            events.append(("page_close", self.index))

    class Raster:
        def __init__(self, index):
            self.index = index

        def save(self, target, *_args, **_kwargs):
            events.append(("save", self.index))
            if isinstance(target, Path):
                target.write_bytes(b"fixture-prefix")
            else:
                target.write(b"fixture-prefix")
            if failure == "save" and self.index == fail_index:
                raise OSError("synthetic save detail")

        def close(self):
            events.append(("image_close", self.index))

    def render(page, **_kwargs):
        if failure == "render" and page.index == fail_index:
            raise PdfiumError("synthetic page render detail")
        return Raster(page.index)

    monkeypatch.setattr("pypdfium2.PdfDocument", lambda _path: Document())
    monkeypatch.setattr(pdf_module, "_render_page", render)
    return events


@pytest.mark.parametrize("mode", ["open", "render", "save"])
@pytest.mark.parametrize("count", [1, 3])
def test_raster_failure_closes_objects_without_replacing_output(tmp_path, monkeypatch, mode, count):
    failure_index = 0 if count == 1 else 1
    events = _partial_raster_fixture(monkeypatch, count, mode, failure_index)
    original = tmp_path / "out.png"
    destination = original if count == 1 else original.with_suffix(".zip")
    destination.write_bytes(b"prior output")
    source = _write_input(tmp_path, b"synthetic")
    paths_before = sorted(tmp_path.iterdir())

    with pytest.raises(ConversionError, match="could not be rendered") as exc:
        pdf_module.to_images(source, original, {})

    assert "synthetic" not in str(exc.value)
    assert destination.read_bytes() == b"prior output"
    assert sorted(tmp_path.iterdir()) == paths_before
    assert events.count(("document_close", None)) == 1
    assert events[-1] == ("document_close", None)
    assert ("open", failure_index + 1) not in events
    if count > 1:
        assert events.count(("page_close", 0)) == 1
        assert events.count(("image_close", 0)) == 1
    assert events.count(("page_close", failure_index)) == int(mode != "open")
    assert events.count(("image_close", failure_index)) == int(mode == "save")


def test_raster_zip_write_failure_does_not_leave_partial_artifact(tmp_path, monkeypatch):
    events = _partial_raster_fixture(monkeypatch, 2)
    real_write = zipfile.ZipFile.writestr

    def fail_second(archive, name, payload):
        if name == "page-002.png":
            raise OSError("synthetic zip write detail")
        return real_write(archive, name, payload)

    monkeypatch.setattr(zipfile.ZipFile, "writestr", fail_second)
    source = _write_input(tmp_path, b"synthetic")
    paths_before = sorted(tmp_path.iterdir())

    with pytest.raises(ConversionError, match="could not be rendered") as exc:
        pdf_module.to_images(source, tmp_path / "out.png", {})

    assert "synthetic" not in str(exc.value)
    assert sorted(tmp_path.iterdir()) == paths_before
    closed_images = [index for event, index in events if event == "image_close"]
    assert closed_images == [0, 1]
    assert events[-1] == ("document_close", None)


@pytest.mark.parametrize("mode", ["open", "render"])
def test_ocr_keeps_readable_and_later_ocr_on_page_failure(tmp_path, monkeypatch, mode):
    from conversions import ocr

    events = _partial_raster_fixture(monkeypatch, 3, mode, 1)
    text = "Selectable text remains available."
    _use_reader(monkeypatch, [_FakePage(text), _FakePage(""), _FakePage("")])
    monkeypatch.setattr(ocr, "recognize", lambda _image: "later OCR result")
    target = tmp_path / "out.txt"

    result = pdf_module.to_txt(_write_input(tmp_path, b"synthetic"), target, {})

    output = target.read_text(encoding="utf-8")
    assert text in output
    assert "later OCR result" in output
    assert any("OCR skipped 1 page(s)" in note for note in result.notes)
    assert any("Text on page(s) 3" in note for note in result.notes)
    assert events.count(("page_close", 1)) == int(mode == "render")
    assert events.count(("page_close", 2)) == 1
    assert events.count(("image_close", 2)) == 1
    assert events[-1] == ("document_close", None)


def test_ocr_engine_error_is_not_swallowed_by_raster_recovery(tmp_path, monkeypatch):
    from conversions import ocr

    events = _partial_raster_fixture(monkeypatch, 1)

    def fail(_image):
        raise ConversionError("recognition unavailable")

    monkeypatch.setattr(ocr, "recognize", fail)

    with pytest.raises(ConversionError, match="recognition unavailable"):
        pdf_module._ocr_pages(tmp_path / "dummy.pdf", [0], [])

    assert events == [("open", 0), ("image_close", 0), ("page_close", 0), ("document_close", None)]


def test_failed_ocr_raster_time_counts_toward_predictive_budget(tmp_path, monkeypatch):
    events = _partial_raster_fixture(monkeypatch, 2, "render", 0)
    monkeypatch.setattr(config, "OCR_TIME_BUDGET", 10.0)
    _install_clock(monkeypatch, [0.0, 0.0, 0.0, 6.0, 6.0])
    notes = []

    assert pdf_module._ocr_pages(tmp_path / "dummy.pdf", [0, 1], notes) == {}

    assert events == [("open", 0), ("page_close", 0), ("document_close", None)]
    assert any("time limit" in note for note in notes)
    assert any("OCR skipped 1 page(s)" in note for note in notes)


def test_ocr_invalid_page_size_validation_is_not_swallowed(tmp_path, monkeypatch):
    events = []

    class Document:
        def __getitem__(self, index):
            events.append(("open", index))
            return InvalidPage(index)

        def close(self):
            events.append(("document_close", None))

    class InvalidPage:
        def __init__(self, index):
            self.index = index

        def get_size(self):
            return (-100.0, 100.0)

        def render(self, **_kwargs):
            events.append(("render", self.index))
            raise AssertionError("invalid page reached native render")

        def close(self):
            events.append(("page_close", self.index))

    monkeypatch.setattr("pypdfium2.PdfDocument", lambda _path: Document())
    notes = []

    with pytest.raises(ConversionError, match="invalid page size"):
        pdf_module._ocr_pages(tmp_path / "dummy.pdf", [0], notes)

    assert notes == []
    assert events == [("open", 0), ("page_close", 0), ("document_close", None)]

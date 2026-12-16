"""PDF input conversions: pdf -> txt/docx (pypdf) and pdf -> png/jpg
(pypdfium2 rasterisation)."""

import logging
import math
import re
import time
import zipfile
from contextlib import ExitStack, closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import conversions
from core import config
from core.errors import ConversionError
from core.runner import ConversionResult

logger = logging.getLogger(__name__)

_IMAGE_FORMATS = ["JPEG", "PNG", "TIFF", "JPEG2000", "BMP", "GIF", "WEBP"]

_EMPTY_NOTE = "No text could be recognised on these pages."


def _open(path: Path):
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
    except Exception as exc:
        raise ConversionError("The PDF could not be opened. It may be damaged or corrupted.") from exc
    if reader.is_encrypted:
        try:
            unlocked = reader.decrypt("")
        except Exception as exc:
            logger.warning(
                "pdf empty-password decryption failed; treating as password-protected error_type=%s",
                type(exc).__name__,
            )
            unlocked = 0
        if not unlocked:
            raise ConversionError("This PDF is password-protected. Remove the password and try again.")
    try:
        pages = len(reader.pages)
    except Exception as exc:
        raise ConversionError("The PDF could not be opened. It may be damaged or corrupted.") from exc
    if pages == 0:
        raise ConversionError("The PDF has no pages.")
    if pages > config.MAX_PDF_PAGES:
        raise ConversionError(f"PDFs are limited to {config.MAX_PDF_PAGES} pages.")
    return reader


def _page_text(page, page_number: int | None = None) -> str:
    try:
        text = page.extract_text() or ""
    except Exception as exc:
        logger.warning(
            "pdf text extraction failed page=%s; treating page as empty error_type=%s",
            page_number if page_number is not None else "unknown",
            type(exc).__name__,
        )
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n"))


def _ocr_pages(pdf_path: Path, candidates: list[int], notes: list[str]) -> dict[int, str]:
    """Render each candidate page with pypdfium2 and OCR it.

    Bounded by ``config.OCR_MAX_PAGES`` and a wall-clock budget measured from
    the first OCR attempt; pages beyond either limit are simply skipped.
    """
    if not candidates:
        return {}
    import pypdfium2 as pdfium

    from conversions import ocr

    results = {}
    done = 0
    failed = 0
    capped = len(candidates) > config.OCR_MAX_PAGES
    timed_out = False
    try:
        pdf = pdfium.PdfDocument(str(pdf_path))
    except pdfium.PdfiumError:
        return results
    try:
        started = time.monotonic()
        last_duration = 0.0
        for index in candidates[: config.OCR_MAX_PAGES]:
            elapsed = time.monotonic() - started
            # Predictive: don't start a page that probably would not finish.
            if elapsed >= config.OCR_TIME_BUDGET or (
                (done or failed) and elapsed + last_duration > config.OCR_TIME_BUDGET
            ):
                timed_out = True
                break
            page_start = time.monotonic()
            with ExitStack() as resources:
                try:
                    page = resources.enter_context(closing(pdf[index]))
                    rendered = _render_page(
                        page, scale_cap=config.OCR_RENDER_SCALE, max_side=ocr.MAX_OCR_SIDE
                    )
                    image = resources.enter_context(closing(rendered))
                except ConversionError:
                    raise
                except (pdfium.PdfiumError, OSError, ValueError) as exc:
                    # Raster failure is local to this page; OCR-engine errors are not.
                    failed += 1
                    last_duration = time.monotonic() - page_start
                    logger.warning(
                        "pdf OCR raster failed page=%s error_type=%s", index + 1, type(exc).__name__
                    )
                    continue
                text = ocr.recognize(image)
                last_duration = time.monotonic() - page_start
            done += 1
            if text.strip():
                results[index] = text
    finally:
        pdf.close()
    if timed_out:
        notes.append(f"OCR stopped after {done} page(s) to stay within the time limit.")
    elif capped:
        notes.append(
            f"OCR stopped after {done} page(s): at most {config.OCR_MAX_PAGES} scanned pages "
            "are recognised per file."
        )
    if failed:
        notes.append(f"OCR skipped {failed} page(s) that could not be rendered.")
    if results:
        pages = ", ".join(str(index + 1) for index in sorted(results))
        notes.append(f"Text on page(s) {pages} was recognised with OCR; check it for errors.")
    return results


def _scanned_indices(page_texts: list[str]) -> list[int]:
    return [
        index
        for index, text in enumerate(page_texts)
        if len("".join(text.split())) < config.OCR_MIN_TEXT_CHARS
    ]


def to_txt(input_path: Path, output_path: Path, options: dict) -> ConversionResult:
    reader = _open(input_path)
    pages = [_page_text(page, page_number) for page_number, page in enumerate(reader.pages, start=1)]
    notes = []
    for index, text in _ocr_pages(input_path, _scanned_indices(pages), notes).items():
        pages[index] = text
    text = "\n\n".join(pages).strip()
    if not text:
        notes.append(_EMPTY_NOTE)
    output_path.write_text(text, encoding="utf-8")
    return ConversionResult(str(output_path), "txt", notes)


def _paragraphs(text: str) -> list[str]:
    return [" ".join(chunk.split()) for chunk in re.split(r"\n\s*\n", text) if chunk.strip()]


def _pdf_page_images(page, document, budget, page_number: int | None = None):
    """Embed up to *budget* images from one page; returns images embedded."""
    Image = conversions._pillow()
    from docx.shared import Inches

    embedded = 0
    try:
        images = list(page.images)
    except Exception as exc:
        logger.warning(
            "pdf image extraction failed page=%s; skipping embedded images error_type=%s",
            page_number if page_number is not None else "unknown",
            type(exc).__name__,
        )
        return 0
    for image in images:
        if embedded >= budget:
            break
        try:
            data = image.data
        except Exception:  # noqa: S112 -- an unreadable image is skipped
            continue
        if not data or len(data) > config.MAX_EMBEDDED_IMAGE_BYTES:
            continue
        try:
            opened = Image.open(BytesIO(data), formats=_IMAGE_FORMATS)
            opened.load()
            if opened.format == "JPEG":
                payload = data
            else:
                buffer = BytesIO()
                mode = "RGBA" if opened.mode in {"RGBA", "LA", "PA"} else "RGB"
                opened.convert(mode).save(buffer, "PNG")
                payload = buffer.getvalue()
            document.add_picture(BytesIO(payload), width=Inches(6))
            embedded += 1
        except Exception:  # noqa: S112 -- an unusable image is skipped
            continue
    return embedded


def to_docx(input_path: Path, output_path: Path, options: dict) -> ConversionResult:
    from docx import Document

    reader = _open(input_path)
    try:
        document = Document()
    except Exception as exc:
        raise ConversionError("The Word document could not be created.") from exc

    try:
        title = (reader.metadata or {}).get("/Title") if reader.metadata else None
        if isinstance(title, str) and title.strip():
            document.core_properties.title = title.strip()[:200]
    except Exception:  # noqa: S110 -- metadata is best-effort
        pass

    notes = []
    page_texts = [_page_text(page, page_number) for page_number, page in enumerate(reader.pages, start=1)]
    for index, text in _ocr_pages(input_path, _scanned_indices(page_texts), notes).items():
        page_texts[index] = text
    any_text = any(text.strip() for text in page_texts)
    image_budget = config.MAX_EMBEDDED_IMAGES
    for index, page in enumerate(reader.pages):
        text = page_texts[index]
        for paragraph in _paragraphs(text):
            document.add_paragraph(paragraph)
        image_budget -= _pdf_page_images(page, document, image_budget, page_number=index + 1)
        if index < len(reader.pages) - 1:
            document.add_page_break()
    if not any_text:
        notes.append(_EMPTY_NOTE)
    try:
        document.save(str(output_path))
    except Exception as exc:
        raise ConversionError("The Word document could not be created.") from exc
    return ConversionResult(str(output_path), "docx", notes)


def _render_page(page, scale_cap=None, max_side=4000):
    """Render one page, capped at ``max_side`` px on the long side and the
    global image-pixel budget. The returned RGB image owns its bytes."""
    width, height = page.get_size()
    if width <= 0 or height <= 0:
        raise ConversionError("The PDF has an invalid page size.")
    scale = min(
        scale_cap if scale_cap is not None else config.PDF_RENDER_SCALE,
        max_side / max(width, height),
        math.sqrt(config.MAX_IMAGE_PIXELS / (width * height)),
    )
    bitmap = page.render(scale=scale)
    try:
        pil_image = bitmap.to_pil()
        try:
            return pil_image.convert("RGB")
        finally:
            pil_image.close()
    finally:
        bitmap.close()


def _save_raster(pdf, index, target, ext, quality):
    with closing(pdf[index]) as page, closing(_render_page(page)) as image:
        if ext == "jpg":
            image.save(target, "JPEG", quality=quality)
        else:
            image.save(target, "PNG", optimize=False)


def to_images(input_path: Path, output_path: Path, options: dict) -> ConversionResult:
    import pypdfium2 as pdfium

    ext = output_path.suffix.lower().lstrip(".")
    quality = options.get("quality", 82)
    notes = []

    try:
        # Stage complete output on the same filesystem before publishing it.
        with TemporaryDirectory(dir=output_path.parent, prefix=".pdf-raster-") as stage:
            try:
                pdf = pdfium.PdfDocument(str(input_path))
            except pdfium.PdfiumError as exc:
                raise ConversionError(
                    "The PDF could not be opened. It may be damaged or password-protected."
                ) from exc

            with closing(pdf):
                total = len(pdf)
                if total == 0:
                    raise ConversionError("The PDF has no pages.")
                count = min(total, config.MAX_PDF_RENDER_PAGES)
                if count < total:
                    notes.append(f"Only the first {count} pages were rendered.")
                destination = output_path if count == 1 else output_path.with_suffix(".zip")
                pending = Path(stage) / destination.name
                if count == 1:
                    _save_raster(pdf, 0, pending, ext, quality)
                else:
                    with zipfile.ZipFile(pending, "w", zipfile.ZIP_STORED) as archive:
                        for index in range(count):
                            with BytesIO() as buffer:
                                _save_raster(pdf, index, buffer, ext, quality)
                                archive.writestr(f"page-{index + 1:03d}.{ext}", buffer.getvalue())
            pending.replace(destination)
    except ConversionError:
        raise
    except (pdfium.PdfiumError, OSError, ValueError, zipfile.LargeZipFile) as exc:
        raise ConversionError("The PDF could not be rendered to images.") from exc
    return ConversionResult(str(destination), ext if count == 1 else "zip", notes)

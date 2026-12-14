"""Dependency-load budget checks.

The web process and the forkserver preload must stay import-light: converter
backends (Pillow, pypdf, openpyxl, python-docx, xhtml2pdf, RapidOCR/ONNX) load
lazily inside the isolated worker, and the OCR engine is never preloaded. When
an optional backend is absent -- pillow-heif in a minimal dev install, or a
partial RapidOCR install -- conversions must still finish in a user-safe
``ConversionError``, never an escaping ``KeyError``/``ImportError``.

Every probe runs ``tests/dependency_probe.py`` in a fresh interpreter because
the suite itself imports the heavy stack; in-process assertions would be
order-dependent.
"""

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests import samples

REPO_ROOT = Path(__file__).resolve().parent.parent

# Third-party roots the web tier is allowed to load at startup.
WEB_STACK = {"flask", "jinja2", "markupsafe", "werkzeug"}
# Converter backends that must stay out of the forkserver preload: the OCR
# engine is the largest lazy dependency and is constructed per worker.
OCR_STACK = {"rapidocr", "onnxruntime", "cv2"}
PRELOAD_BACKENDS = {"PIL", "pypdf", "pypdfium2", "openpyxl", "docx", "nh3", "markdown", "xhtml2pdf"}


def _probe_json(*args: str, timeout: int = 180):
    result = subprocess.run(  # noqa: S603 -- fixed interpreter and repo-local module
        [sys.executable, "-m", "tests.dependency_probe", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


def _avif_bytes() -> bytes:
    """AVIF fixture via Pillow's native codec so no pillow-heif import is
    needed in the parent process."""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), (200, 10, 200)).save(buffer, "AVIF")
    return buffer.getvalue()


def test_startup_import_surface_stays_light():
    """core.registry/conversions import no third-party code; app loads only the
    web stack; preload warms converter backends but never the OCR engine."""
    steps = {row["label"]: row for row in _probe_json("imports")}
    assert set(steps) == {"core.registry", "conversions", "app", "preload"}

    for label in ("core.registry", "conversions"):
        assert steps[label]["watched_loaded"] == [], steps[label]

    app_loaded = set(steps["app"]["watched_loaded"])
    assert app_loaded <= WEB_STACK, steps["app"]

    preload_loaded = set(steps["preload"]["watched_loaded"])
    assert OCR_STACK.isdisjoint(preload_loaded), steps["preload"]
    assert PRELOAD_BACKENDS <= preload_loaded, steps["preload"]


def test_image_family_without_heif_backend(tmp_path):
    """pillow-heif is optional: without it, HEIC in/out degrades to user
    errors, AVIF still works in Pillow wheels with native AVIF support, and
    unreadable input reports the normal message instead of crashing."""
    png_in = _write(tmp_path / "in.png", samples.png().read())
    avif_in = _write(tmp_path / "in.avif", _avif_bytes())
    garbage_in = _write(tmp_path / "in.bin", b"this is not an image at all")

    cases = [
        ("image", "jpg", png_in, "success"),
        ("image", "jpg", avif_in, "success"),
        ("image", "avif", png_in, "success"),
        ("image", "jpg", garbage_in, "user_error"),
        ("image", "heic", png_in, "user_error"),
    ]
    try:
        heic_bytes = samples.heic().read()
    except ImportError:
        pass  # pillow-heif absent in this environment: no HEIC fixture exists
    else:
        heic_in = _write(tmp_path / "in.heic", heic_bytes)
        cases.append(("image", "jpg", heic_in, "user_error"))

    for family, target, input_path, expected in cases:
        row = _probe_json("absent", "pillow_heif", family, target, str(input_path))[0]
        assert row["outcome"] == expected, row
        if expected == "user_error":
            assert "could not be read" in row["message"] or "not available" in row["message"], row


@pytest.mark.parametrize("blocked", ["rapidocr", "onnxruntime", "cv2", "numpy"])
def test_ocr_backend_absent_is_user_error(tmp_path, blocked):
    """Any missing piece of the OCR stack surfaces as the documented
    'unavailable' ConversionError, not a crash."""
    image_in = _write(tmp_path / "scan.png", samples.png().read())
    row = _probe_json("absent", blocked, "image", "txt", str(image_in))[0]
    assert row["outcome"] == "user_error", row
    assert row["message"] == "Text recognition is unavailable right now.", row


def test_missing_required_backend_is_crash_contract(tmp_path):
    """A missing *required* backend (pypdf for pdf->txt) still maps to
    ConversionCrashed -- the designed contract: the app answers a generic 422
    rather than leaking the missing module name."""
    pdf_in = _write(tmp_path / "in.pdf", samples.pdf_text().read())
    row = _probe_json("absent", "pypdf", "pdf", "txt", str(pdf_in))[0]
    assert row["outcome"] == "crashed", row
    assert row["error_type"] == "ModuleNotFoundError", row


def test_measure_probe_text_to_html_is_import_light(tmp_path):
    """The measurement probe itself records the durable structural fact that
    text->html stays on the standard library. No timing or RSS threshold is
    asserted: those are measurements, not budgets."""
    text_in = _write(tmp_path / "in.txt", samples.text().read())
    row = _probe_json("measure", "text", "html", str(text_in))[0]
    assert row["outcome"] == "success", row
    assert row["before"]["third_party_roots"] == [], row
    assert row["third_party_roots_added"] == [], row
    assert row["watched_added"] == [], row
    assert row["elapsed_ms"] >= 0, row

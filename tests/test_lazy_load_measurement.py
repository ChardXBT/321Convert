"""Checks for the reproducible lazy-load measurement command and fixtures."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

import conversions
from scripts.measure_lazy_load import (
    FIXTURES,
    GENERATED_END,
    GENERATED_START,
    measurement_cases,
    ocr_model_error,
    replace_generated_section,
)
from tests import samples

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_pdf_text_fixture_is_byte_reproducible():
    """Measurement fixtures must not embed a fresh timestamp in every run."""
    assert samples.pdf_text().read() == samples.pdf_text().read()


@pytest.mark.parametrize("fixture_key", sorted(FIXTURES))
def test_measurement_fixture_is_byte_reproducible(fixture_key):
    fixture = FIXTURES[fixture_key]
    assert fixture.builder().read() == fixture.builder().read(), fixture.filename


def test_measurement_fixture_hashes_survive_a_fresh_process():
    """The documented hashes must mean the same bytes in a later measurement
    process, not merely repeated calls in one pytest process. The child crosses
    a one-second boundary because the original Office/PDF builders embedded
    wall-clock seconds."""
    code = """
import hashlib
import json
import time
from scripts.measure_lazy_load import FIXTURES

time.sleep(1.1)
hashes = {
    key: hashlib.sha256(fixture.builder().read()).hexdigest()
    for key, fixture in FIXTURES.items()
}
print(json.dumps(hashes))
"""
    result = subprocess.run(  # noqa: S603 -- fixed interpreter and inline test probe
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    expected = {
        key: hashlib.sha256(fixture.builder().read()).hexdigest() for key, fixture in FIXTURES.items()
    }
    assert json.loads(result.stdout) == expected


def test_measurement_cases_cover_every_registered_converter():
    """The generated table cannot silently omit a public conversion pair."""
    cases = measurement_cases()
    ordinary = [case for case in cases if not case.supplementary]
    scanned_pdf = [case for case in cases if case.fixture_key == "scan-pdf"]

    assert {(case.family, case.target) for case in ordinary} == set(conversions.CONVERTERS)
    assert len(ordinary) == len(conversions.CONVERTERS)
    assert {(case.family, case.target) for case in scanned_pdf} == {("pdf", "txt"), ("pdf", "docx")}
    assert all(case.fixture_key in FIXTURES for case in cases)


def test_replace_generated_section_only_replaces_marked_region():
    document = f"before\n{GENERATED_START}\nold table\n{GENERATED_END}\nafter\n"
    updated = replace_generated_section(document, "new table")
    assert updated == f"before\n{GENERATED_START}\nnew table\n{GENERATED_END}\nafter\n"


def test_replace_generated_section_requires_both_markers():
    with pytest.raises(ValueError, match="markers"):
        replace_generated_section("no marked region", "new table")


def test_missing_ocr_models_are_a_clear_offline_prerequisite_error(tmp_path, monkeypatch):
    """The measurement must fail fast rather than download or emit a partial table."""
    from conversions import ocr_models

    monkeypatch.setattr(ocr_models, "model_directory", lambda: tmp_path)
    error = ocr_model_error()
    assert error is not None
    assert "OCR model is missing" in error

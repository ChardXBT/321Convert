"""Checks for the reproducible lazy-load measurement command and fixtures."""

from tests import samples


def test_pdf_text_fixture_is_byte_reproducible():
    """Measurement fixtures must not embed a fresh timestamp in every run."""
    assert samples.pdf_text().read() == samples.pdf_text().read()

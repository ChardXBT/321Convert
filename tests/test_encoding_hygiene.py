"""Regression tests for first-party EncodingWarning cleanup outside core/."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _run_warning_enabled_python(arguments, timeout):
    env = os.environ.copy()
    # Match the UTF-8 decoder below regardless of the child locale. This
    # setting affects stdio, not the implicit file encodings under test.
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("PYTHONWARNINGS", None)
    return subprocess.run(  # noqa: S603 -- fixed interpreter and literal arguments
        [sys.executable, "-X", "warn_default_encoding", *arguments],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )


def _encoding_warning(output, path):
    return re.search(rf"{re.escape(str(path))}:\d+: EncodingWarning", output)


def _assert_no_encoding_warning_from(result, path):
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _encoding_warning(output, path) is None, output


def test_warning_probe_captures_unicode_with_non_utf8_locale(monkeypatch):
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("PYTHONCOERCECLOCALE", "0")
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.setenv("PYTHONIOENCODING", "ascii:strict")
    result = _run_warning_enabled_python(
        ["-c", "import sys; print(chr(0x96EA)); print(chr(0x96EA), file=sys.stderr)"],
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["\N{CJK UNIFIED IDEOGRAPH-96EA}"]
    assert result.stderr.splitlines() == ["\N{CJK UNIFIED IDEOGRAPH-96EA}"]


def test_health_probe_does_not_warn_about_implicit_encoding():
    result = _run_warning_enabled_python(
        [
            "-c",
            "import app; "
            "client = app.app.test_client(); "
            "response = client.get('/health'); "
            "assert response.status_code == 200",
        ],
        timeout=30,
    )

    _assert_no_encoding_warning_from(result, REPO / "app.py")


@pytest.mark.parametrize(
    ("test_id", "path"),
    [
        ("tests/test_frontend_js.py", REPO / "tests" / "test_frontend_js.py"),
        (
            "tests/test_runner.py::test_limit_memory_bounds_allocation",
            REPO / "tests" / "test_runner.py",
        ),
    ],
)
def test_text_subprocess_caller_does_not_warn_about_implicit_encoding(test_id, path):
    result = _run_warning_enabled_python(["-m", "pytest", "-q", test_id], timeout=120)

    _assert_no_encoding_warning_from(result, path)


_IMPLICIT_READ_TEXT = re.compile(r"\.read_text\(\s*\)")


@pytest.mark.parametrize(
    "path",
    [
        REPO / "tests" / "dependency_probe.py",
        REPO / "tests" / "test_public_api_inventory.py",
        REPO / "tests" / "test_benchmark_cold_start_timeout.py",
        REPO / "scripts" / "check_dependency_budget.py",
        REPO / "scripts" / "benchmark_cold_start.py",
    ],
)
def test_remaining_first_party_reads_declare_utf8(path):
    source = path.read_text(encoding="utf-8")
    assert _IMPLICIT_READ_TEXT.search(source) is None, path
    assert 'read_text(encoding="utf-8")' in source or "read_text(encoding='utf-8')" in source

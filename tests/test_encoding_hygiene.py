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
    env.pop("PYTHONIOENCODING", None)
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

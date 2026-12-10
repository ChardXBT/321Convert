"""Worker interruption lifecycle: cancelled or dead workers must never
publish incomplete output, and the next call must recover.

"Commit" is the child's single result message on the pipe: before it the
outcome is uncommitted (a timeout kill or a silent exit leaves only whatever
the converter already wrote at ``output_path``), after it the outcome is
durable (the output file was fully written before ``send``). These tests run
real child processes through ``forkserver``/``spawn`` with fake worker mains
from ``tests.worker_fakes`` -- no mocked pipes for the lifecycle cases -- and
inspect the real filesystem and process state afterwards.

What this evidence can and cannot establish is recorded in each test; nothing
here is a whole-system guarantee.
"""

import inspect
import io
import multiprocessing
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from PIL import Image

from core import config, runner
from core.errors import ConversionCrashed, ConversionError, ConversionTimeout
from tests import samples, worker_fakes

# Generous vs. the ~0.5 s a forkserver child needs to boot, recv the job and
# write the partial file; the test costs this much wall time per timeout.
INTERRUPTION_TIMEOUT = 4.0

_REAL_WORKER_MAIN = runner._worker_main


@pytest.fixture()
def process_mode(monkeypatch):
    monkeypatch.setattr(config, "CONVERSION_ISOLATION", "process")
    yield
    runner._stop_idle()
    for child in multiprocessing.active_children():
        child.kill()
        child.join(2)


def _install_fake(monkeypatch, fake):
    monkeypatch.setattr(runner, "_worker_main", fake)


def _restore_worker(monkeypatch):
    """Real worker main plus no stale idle worker (spawn platforms)."""
    monkeypatch.setattr(runner, "_worker_main", _REAL_WORKER_MAIN)
    runner._stop_idle()


def _png(tmp_path):
    path = tmp_path / "input.png"
    path.write_bytes(samples.png().read())
    return path


def _assert_workers_reaped(timeout=10.0):
    """No conversion child survives; a spawn-platform idle worker is allowed."""
    deadline = time.monotonic() + timeout
    survivors = []
    while time.monotonic() < deadline:
        idle_proc = runner._IDLE.proc if runner._IDLE else None
        survivors = [child for child in multiprocessing.active_children() if child is not idle_proc]
        if not survivors:
            return
        time.sleep(0.05)
    assert not survivors


def _assert_valid_jpg(path):
    with Image.open(path) as image:
        assert image.format == "JPEG"
        image.load()


def _assert_valid_jpg_bytes(data):
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == "JPEG"
        image.load()


# --- runner level: the outcome never becomes a result ---------------------


def test_timeout_never_returns_partial_output(process_mode, monkeypatch, tmp_path):
    """Pre-commit cancellation: SIGKILL after a partial write -> ConversionTimeout.

    Filesystem evidence: the truncated file the child left at ``output_path``
    is exactly the fake's partial bytes -- it exists on disk but was never
    returned, so nothing downstream can publish it. OS evidence: the child is
    dead (``active_children`` empty afterwards) and the next call converts.
    """
    monkeypatch.setattr(config, "CONVERSION_TIMEOUT", INTERRUPTION_TIMEOUT)
    _install_fake(monkeypatch, worker_fakes.hang_after_partial_write)
    output = tmp_path / "out.jpg"

    with pytest.raises(ConversionTimeout):
        runner.run("image", "jpg", _png(tmp_path), output, {})

    assert output.read_bytes() == worker_fakes.PARTIAL_JPEG
    _assert_workers_reaped()

    _restore_worker(monkeypatch)
    result = runner.run("image", "jpg", _png(tmp_path), tmp_path / "out2.jpg", {})
    assert result.extension == "jpg"
    _assert_valid_jpg(result.path)


def test_crash_before_commit_never_returns_partial_output(process_mode, monkeypatch, tmp_path):
    """Pre-commit fake process exit: child dies without a message -> EOF ->
    ConversionCrashed. The partial output on disk is never returned, and the
    next call recovers with a fresh worker."""
    _install_fake(monkeypatch, worker_fakes.exit_after_partial_write)
    output = tmp_path / "out.png"

    with pytest.raises(ConversionCrashed, match="EOFError"):
        runner.run("image", "png", _png(tmp_path), output, {})

    assert output.read_bytes() == worker_fakes.PARTIAL_PNG
    _assert_workers_reaped()

    _restore_worker(monkeypatch)
    result = runner.run("image", "jpg", _png(tmp_path), tmp_path / "out2.jpg", {})
    assert result.extension == "jpg"
    _assert_valid_jpg(result.path)


def test_error_after_partial_write_never_returns_output(process_mode, monkeypatch, tmp_path):
    """Terminal failure with partial output: a user error is raised, the
    truncated file stays unpublished, and the next call recovers."""
    _install_fake(monkeypatch, worker_fakes.error_after_partial_write)
    output = tmp_path / "out.jpg"

    with pytest.raises(ConversionError, match="could not be converted"):
        runner.run("image", "jpg", _png(tmp_path), output, {})

    assert output.read_bytes() == worker_fakes.PARTIAL_JPEG
    _assert_workers_reaped()

    _restore_worker(monkeypatch)
    result = runner.run("image", "jpg", _png(tmp_path), tmp_path / "out2.jpg", {})
    assert result.extension == "jpg"
    _assert_valid_jpg(result.path)


def test_committed_result_survives_worker_death(process_mode, monkeypatch, tmp_path):
    """Post-commit interruption: the child wrote a complete output, sent its
    result, then died abruptly. The committed outcome is still delivered and
    the file on disk is a complete, decodable JPEG -- the send happens only
    after the converter returns, i.e. after the file is fully written."""
    _install_fake(monkeypatch, worker_fakes.report_complete_then_exit)
    output = tmp_path / "out.jpg"

    result = runner.run("image", "jpg", _png(tmp_path), output, {})

    assert result.path == str(output)
    assert result.extension == "jpg"
    _assert_valid_jpg(result.path)
    _assert_workers_reaped()


# --- app level: nothing incomplete is published; temp dir is cleaned -------


def _spy_on_output(monkeypatch):
    """Wrap ``runner.run`` to snapshot the output file while it still exists.

    ``app._convert`` removes the whole request directory when its
    ``TemporaryDirectory`` exits, which happens while the conversion
    exception is still propagating -- i.e. after ``runner.run`` raises but
    before the error response is built. Reading the file in this wrapper's
    ``finally`` is the last moment the partial output is observable.
    """
    seen = {}
    real_run = runner.run
    signature = inspect.signature(real_run)

    def spy_run(*args, **kwargs):
        bound = signature.bind(*args, **kwargs)
        output_path = Path(bound.arguments["output_path"])
        try:
            return real_run(*args, **kwargs)
        finally:
            seen["directory"] = output_path.parent
            seen["existed"] = output_path.exists()
            seen["head"] = output_path.read_bytes()[:16] if output_path.exists() else None

    monkeypatch.setattr(runner, "run", spy_run)
    return seen, real_run


def test_app_timeout_publishes_nothing_and_recovers(client, process_mode, monkeypatch):
    """End-to-end pre-commit cancellation through the normal entry point:
    504, the partial output existed only inside the request temp dir (gone
    afterwards), no file bytes in the response, next POST succeeds."""
    monkeypatch.setattr(config, "CONVERSION_TIMEOUT", INTERRUPTION_TIMEOUT)
    _install_fake(monkeypatch, worker_fakes.hang_after_partial_write)
    seen, real_run = _spy_on_output(monkeypatch)

    response = samples.convert(client, "x.png", samples.png(), "jpg")

    assert response.status_code == 504
    assert response.get_json()["success"] is False
    assert seen["existed"] is True
    assert seen["head"] == worker_fakes.PARTIAL_JPEG[:16]
    assert worker_fakes.PARTIAL_JPEG not in response.data
    assert not seen["directory"].exists()
    _assert_workers_reaped()

    _restore_worker(monkeypatch)
    monkeypatch.setattr(runner, "run", real_run)
    retry = samples.convert(client, "y.png", samples.png(), "jpg")
    assert retry.status_code == 200
    _assert_valid_jpg_bytes(retry.data)


def test_app_crash_before_commit_publishes_nothing(client, process_mode, monkeypatch):
    """End-to-end fake process exit: 422, partial output cleaned with the
    request dir, nothing published."""
    _install_fake(monkeypatch, worker_fakes.exit_after_partial_write)
    seen, _real_run = _spy_on_output(monkeypatch)

    response = samples.convert(client, "x.png", samples.png(), "png")

    assert response.status_code == 422
    assert response.get_json()["success"] is False
    assert seen["existed"] is True
    assert seen["head"] == worker_fakes.PARTIAL_PNG[:16]
    assert worker_fakes.PARTIAL_PNG not in response.data
    assert not seen["directory"].exists()
    _assert_workers_reaped()


def test_app_error_after_partial_write_publishes_nothing(client, process_mode, monkeypatch):
    """End-to-end terminal failure after a partial write: 422, request temp
    dir cleaned, no partial file bytes in the response."""
    _install_fake(monkeypatch, worker_fakes.error_after_partial_write)
    seen, _real_run = _spy_on_output(monkeypatch)

    response = samples.convert(client, "x.png", samples.png(), "jpg")

    assert response.status_code == 422
    assert response.get_json()["success"] is False
    assert seen["existed"] is True
    assert seen["head"] == worker_fakes.PARTIAL_JPEG[:16]
    assert worker_fakes.PARTIAL_JPEG not in response.data
    assert not seen["directory"].exists()
    _assert_workers_reaped()


def test_app_committed_output_survives_worker_death(client, process_mode, monkeypatch):
    """Post-commit at the HTTP boundary: worker dies after reporting success;
    the complete committed file is still served."""
    _install_fake(monkeypatch, worker_fakes.report_complete_then_exit)

    response = samples.convert(client, "x.png", samples.png(), "jpg")

    assert response.status_code == 200
    assert response.mimetype == "image/jpeg"
    _assert_valid_jpg_bytes(response.data)


def test_app_missing_output_after_commit_is_crash(client, process_mode, monkeypatch):
    """Post-commit anomaly guard: a success message for a file that does not
    exist maps to ConversionCrashed -> 422, never a publish."""
    _install_fake(monkeypatch, worker_fakes.report_missing_output)

    response = samples.convert(client, "x.png", samples.png(), "jpg")

    assert response.status_code == 422
    assert response.get_json()["success"] is False


# --- OS boundary: what happens when the parent itself dies -----------------


def test_sigkilled_parent_leaves_tempdir_without_app_cleanup():
    """Filesystem/OS boundary evidence.

    ``TemporaryDirectory`` cleanup runs in the request thread; a parent killed
    by SIGKILL mid-conversion cannot run it, so the ``321convert-*`` directory
    -- upload, partial output, everything -- is still present immediately after
    the parent's death. This test reproduces that with a real subprocess (real
    Flask test-client application request, real forkserver child, real SIGKILL
    to the whole process group), records the leftover bytes, then cleans up
    after itself.

    What it establishes: the no-publish guarantee covers worker interruption
    only while the parent lives; parent death is outside it. It does NOT
    establish anything about other filesystems, tmp reapers, or hosts.
    """
    repo = Path(__file__).resolve().parent.parent
    script = (
        "from unittest.mock import patch\n"
        "from core import config, runner\n"
        "from tests import samples, worker_fakes\n"
        "import app as app_module\n"
        "config.CONVERSION_ISOLATION = 'process'\n"
        "config.CONVERSION_TIMEOUT = 120.0\n"
        "app_module.app.config['TESTING'] = True\n"
        "client = app_module.app.test_client()\n"
        "with patch.object(runner, '_worker_main', worker_fakes.hang_after_partial_write):\n"
        "    client.post('/api/convert', data={'file': (samples.png(), 'x.png'), 'target': 'jpg'},"
        " content_type='multipart/form-data')\n"
    )
    tempdir = Path(tempfile.gettempdir())
    before = set(tempdir.glob("321convert-*"))
    proc = subprocess.Popen(  # noqa: S603 -- fixed interpreter, literal script
        [sys.executable, "-c", script],
        cwd=repo,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    leaked = None
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=10)
                pytest.fail(f"subprocess exited early rc={proc.returncode}\n{out}\n{err}")
            for directory in set(tempdir.glob("321convert-*")) - before:
                partial = directory / "output.jpg"
                if partial.exists() and partial.read_bytes() == worker_fakes.PARTIAL_JPEG:
                    leaked = directory
                    break
            if leaked is not None:
                break
            time.sleep(0.2)
        assert leaked is not None, "timed out waiting for partial output in the request temp dir"

        # Kill the whole process group: request thread, forkserver and the
        # sleeping fake worker all die; no cleanup handler can run.
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)

        # The request directory and its partial output survive the parent's
        # death -- the documented boundary of the cleanup guarantee.
        assert leaked.is_dir()
        assert (leaked / "input.png").is_file()
        assert (leaked / "output.jpg").read_bytes() == worker_fakes.PARTIAL_JPEG
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        if leaked is not None:
            shutil.rmtree(leaked, ignore_errors=True)

    # Only this test's leaked directory is asserted gone: other 321convert-*
    # entries in the shared temp dir belong to unrelated processes.
    assert leaked is not None and not leaked.exists()

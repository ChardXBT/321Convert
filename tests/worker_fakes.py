"""Fake ``core.runner._worker_main`` entry points for interruption tests.

Each function has the ``(job_conn, result_conn)`` signature of the real
worker main and is installed by patching ``runner._worker_main`` before
``_start_worker`` runs, so a real child process executes it. Keep this
module import-light: forkserver/spawn children import it by name.
"""

import os
import time
from pathlib import Path

PARTIAL_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 60  # SOI + APP0 pad, truncated
PARTIAL_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 60  # signature + truncated IHDR


def _output_path(job_conn) -> Path:
    _family_id, _output_ext, _input_path, output_path, _options = job_conn.recv()
    return Path(output_path)


def hang_after_partial_write(job_conn, result_conn):
    """Pre-commit stall: leave a truncated output, then never report."""
    output_path = _output_path(job_conn)
    output_path.write_bytes(PARTIAL_JPEG)
    time.sleep(3600)


def exit_after_partial_write(job_conn, result_conn):
    """Pre-commit crash: truncated output, then die without a message."""
    output_path = _output_path(job_conn)
    output_path.write_bytes(PARTIAL_PNG)
    os._exit(1)


def error_after_partial_write(job_conn, result_conn):
    """Terminal user error after a partial write: reported, never returned."""
    output_path = _output_path(job_conn)
    output_path.write_bytes(PARTIAL_JPEG)
    result_conn.send(
        {
            "ok": False,
            "user_message": "The file could not be converted.",
            "error_type": "ConversionError",
        }
    )
    result_conn.close()
    os._exit(0)


def report_missing_output(job_conn, result_conn):
    """Post-commit anomaly: claim success for a file that was never written."""
    output_path = _output_path(job_conn)
    result_conn.send(
        {
            "ok": True,
            "result": {"path": str(output_path), "extension": "jpg", "notes": []},
        }
    )
    result_conn.close()
    os._exit(0)


def report_complete_then_exit(job_conn, result_conn):
    """Post-commit interruption: full output + result, then die abruptly."""
    output_path = _output_path(job_conn)
    from PIL import Image

    Image.new("RGB", (8, 8), (200, 30, 40)).save(output_path, "JPEG")
    result_conn.send(
        {
            "ok": True,
            "result": {"path": str(output_path), "extension": "jpg", "notes": []},
        }
    )
    result_conn.close()
    time.sleep(0.2)
    os._exit(0)

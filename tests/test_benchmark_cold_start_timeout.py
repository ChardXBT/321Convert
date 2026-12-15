import json
import os
import sys
import time

from scripts import benchmark_cold_start as cold_start


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A killed child that has not been reaped yet is a zombie, not a live process.
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def test_run_timed_timeout_returns_json_serializable_text():
    code = "import sys, time; print('partial', flush=True); time.sleep(30)"
    row = cold_start.run_timed([sys.executable, "-c", code], timeout=1)

    assert row["timed_out"] is True
    assert isinstance(row["stdout"], str)
    assert isinstance(row["stderr"], str)
    assert "partial" in row["stdout"]
    json.dumps(row)


def test_run_timed_timeout_stops_grandchildren(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    code = (
        "import subprocess, sys, pathlib; "
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid)); "
        "child.wait()"
    )
    row = cold_start.run_timed([sys.executable, "-c", code], timeout=2)

    assert row["timed_out"] is True
    grandchild = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while _alive(grandchild) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(grandchild)


def test_run_timed_success_path_is_unchanged():
    row = cold_start.run_timed([sys.executable, "-c", "print('ok')"], timeout=30)

    assert row["timed_out"] is False
    assert row["returncode"] == 0
    assert row["stdout"].strip() == "ok"

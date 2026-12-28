import json
import os
import signal
import subprocess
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
    grandchild = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 5
    while _alive(grandchild) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(grandchild)


def test_run_timed_success_path_is_unchanged():
    row = cold_start.run_timed([sys.executable, "-c", "print('ok')"], timeout=30)

    assert row["timed_out"] is False
    assert row["returncode"] == 0
    assert row["stdout"].strip() == "ok"


def test_run_timed_keeps_text_when_child_writes_non_utf8_diagnostics():
    command = [
        sys.executable,
        "-c",
        "import os; os.write(1, b'{\"ok\": true}\\n'); os.write(2, b'diagnostic: \\xff\\n')",
    ]

    row = cold_start.run_timed(command)

    assert row["returncode"] == 0
    assert row["timed_out"] is False
    assert cold_start.last_json(row["stdout"]) == {"ok": True}
    assert row["stderr"] == "diagnostic: \ufffd\n"
    json.dumps(row)


def test_terminate_process_group_stops_term_resistant_grandchildren(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    ready_file = tmp_path / "grandchild.ready"
    grandchild_code = (
        "import signal,time,pathlib; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"pathlib.Path({str(ready_file)!r}).write_text('ready'); "
        "time.sleep(60)"
    )
    parent_code = (
        "import subprocess,sys,pathlib; "
        f"child=subprocess.Popen([sys.executable,'-c',{grandchild_code!r}], "
        "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid)); "
    )
    proc = subprocess.Popen(  # noqa: S603 -- fixed interpreter and test-generated process tree
        [sys.executable, "-c", parent_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    deadline = time.monotonic() + 5
    while not ready_file.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ready_file.exists()
    grandchild = int(pid_file.read_text(encoding="utf-8"))

    cold_start.terminate_process_group(proc, term_timeout=0.2)

    deadline = time.monotonic() + 2
    while _alive(grandchild) and time.monotonic() < deadline:
        time.sleep(0.05)
    survived = _alive(grandchild)
    if survived:
        os.kill(grandchild, signal.SIGKILL)
    assert not survived

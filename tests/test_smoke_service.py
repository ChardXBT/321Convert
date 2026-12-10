import subprocess
import sys
import time

import pytest

from scripts import smoke_service


def _capture_check_output(monkeypatch, result="output\n"):
    calls = {}

    def fake_check_output(command, **kwargs):
        calls["command"] = command
        calls["kwargs"] = kwargs
        return result

    monkeypatch.setattr(smoke_service.subprocess, "check_output", fake_check_output)
    return calls


def test_docker_uses_named_timeout_and_preserves_success_output(monkeypatch):
    calls = _capture_check_output(monkeypatch)

    assert smoke_service.docker("smoke-container", "top", "-eo", "pid,args") == "output"
    assert calls["command"] == ["docker", "top", "smoke-container", "-eo", "pid,args"]
    assert calls["kwargs"]["text"] is True
    assert hasattr(smoke_service, "DOCKER_COMMAND_TIMEOUT_SECONDS")
    assert smoke_service.DOCKER_COMMAND_TIMEOUT_SECONDS > 0
    assert calls["kwargs"].get("timeout") == smoke_service.DOCKER_COMMAND_TIMEOUT_SECONDS


def test_docker_timeout_fails_run_with_clear_error(monkeypatch):
    def fake_check_output(command, **kwargs):
        timeout = kwargs.get("timeout")
        if timeout is None:
            raise AssertionError("docker subprocess was invoked without a timeout")
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(smoke_service.subprocess, "check_output", fake_check_output)

    with pytest.raises(RuntimeError, match="docker command timed out") as excinfo:
        smoke_service.docker("smoke-container", "exec", "cat", "/sys/fs/cgroup/memory.max")

    message = str(excinfo.value)
    assert str(smoke_service.DOCKER_COMMAND_TIMEOUT_SECONDS) in message
    assert "smoke-container" in message
    assert "/sys/fs/cgroup/memory.max" in message


def test_docker_timeout_fires_for_slow_child(monkeypatch):
    real_check_output = subprocess.check_output
    real_popen = subprocess.Popen
    slow_command = [sys.executable, "-c", "import time; time.sleep(10)"]
    calls = {}
    processes = []

    def fake_slow_check_output(command, **kwargs):
        calls["timeout"] = kwargs.get("timeout")
        return real_check_output(slow_command, **kwargs)

    def recording_popen(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(smoke_service.subprocess, "check_output", fake_slow_check_output)
    monkeypatch.setattr(smoke_service.subprocess, "Popen", recording_popen)
    monkeypatch.setattr(smoke_service, "DOCKER_COMMAND_TIMEOUT_SECONDS", 0.05)

    started = time.monotonic()
    with pytest.raises(RuntimeError, match="docker command timed out"):
        smoke_service.docker("smoke-container", "top", "-eo", "pid,args")
    elapsed = time.monotonic() - started

    assert calls["timeout"] == 0.05
    assert elapsed < 5
    assert len(processes) == 1
    assert processes[0].poll() is not None


def test_docker_nonzero_exit_is_not_rewritten(monkeypatch):
    error = subprocess.CalledProcessError(2, ["docker"], output="daemon error")

    def fake_check_output(command, **kwargs):
        raise error

    monkeypatch.setattr(smoke_service.subprocess, "check_output", fake_check_output)

    with pytest.raises(subprocess.CalledProcessError) as excinfo:
        smoke_service.docker("smoke-container", "top", "-eo", "pid,args")
    assert excinfo.value is error

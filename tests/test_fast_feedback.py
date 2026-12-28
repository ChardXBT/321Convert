"""Unit tests for scripts/test_fast.py."""

import importlib.util
import subprocess
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("test_fast", ROOT / "scripts" / "test_fast.py")
assert SPEC is not None and SPEC.loader is not None
test_fast = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(test_fast)


def _completed(command, returncode=0, stdout=""):
    return subprocess.CompletedProcess(command, returncode, stdout)


def _node_available(monkeypatch, available=True):
    monkeypatch.setattr(
        test_fast.shutil,
        "which",
        lambda _name: "/usr/bin/node" if available else None,
    )


def test_commands_run_concurrently(monkeypatch):
    _node_available(monkeypatch)
    barrier = threading.Barrier(2)
    commands = []

    def fake_run(command, env):
        commands.append(command)
        barrier.wait(timeout=5)
        return _completed(command)

    monkeypatch.setattr(test_fast, "run", fake_run)
    assert test_fast.main() == 0
    assert len(commands) == 2


def test_outputs_keep_command_order_and_first_failure_returns(monkeypatch, capsys):
    _node_available(monkeypatch)
    node_finished = threading.Event()

    def fake_run(command, env):
        if "pytest" in command:
            node_finished.wait(timeout=5)
            return _completed(command, returncode=3, stdout="pytest output\n")
        node_finished.set()
        return _completed(command, returncode=7, stdout="node output\n")

    monkeypatch.setattr(test_fast, "run", fake_run)
    assert test_fast.main() == 3
    output = capsys.readouterr().out
    assert "pytest output" in output
    assert "node output" in output
    assert output.index("pytest output") < output.index("node output")


def test_missing_node_reports_skip_without_running_frontend(monkeypatch, capsys):
    _node_available(monkeypatch, available=False)
    commands = []

    def fake_run(command, env):
        commands.append(command)
        return _completed(command)

    monkeypatch.setattr(test_fast, "run", fake_run)
    assert test_fast.main() == 0
    assert len(commands) == 1
    assert all("--test" not in command for command in commands)
    assert "node is not installed; frontend fast tests skipped" in capsys.readouterr().out


def test_captured_text_handles_empty_unicode_and_invalid_bytes():
    assert test_fast._captured_text(None) == ""
    assert test_fast._captured_text("") == ""
    assert test_fast._captured_text("snowman: \u2603".encode()) == "snowman: \u2603"
    assert test_fast._captured_text(b"bad: \xff") == "bad: �"


def test_child_timeout_is_bounded_and_reported(monkeypatch):
    def raise_timeout(command, **kwargs):
        assert kwargs["timeout"] == 60
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["errors"] == "replace"
        raise subprocess.TimeoutExpired(command, kwargs["timeout"], output=b"partial output\n")

    monkeypatch.setattr(test_fast.subprocess, "run", raise_timeout)
    result = test_fast.run(["tool"], {})
    assert result.returncode == 124
    assert "partial output" in result.stdout
    assert "timed out after 60 seconds" in result.stdout


def test_child_start_failure_is_reported(monkeypatch):
    def raise_oserror(*_args, **_kwargs):
        raise OSError("missing executable")

    monkeypatch.setattr(test_fast.subprocess, "run", raise_oserror)
    result = test_fast.run(["missing-tool"], {})
    assert result.returncode == 127
    assert "could not start missing-tool" in result.stdout
    assert "missing executable" in result.stdout


def test_pytest_user_addopts_do_not_change_the_selection(monkeypatch):
    _node_available(monkeypatch, available=False)
    environments = []

    def fake_run(command, env):
        environments.append(env.copy())
        return _completed(command)

    monkeypatch.setenv("PYTEST_ADDOPTS", "--maxfail=1")
    monkeypatch.setenv("PYTEST_PLUGINS", "third_party_plugin")
    monkeypatch.setattr(test_fast, "run", fake_run)
    assert test_fast.main() == 0
    assert environments
    for env in environments:
        assert "PYTEST_ADDOPTS" not in env
        assert "PYTEST_PLUGINS" not in env
        assert env["PYTHONHASHSEED"] == "1"
        assert env["PYTHONDONTWRITEBYTECODE"] == "1"
        assert env["PYTHONIOENCODING"] == "utf-8"
        assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
        assert env["CONVERSION_ISOLATION"] == "inline"


def test_runner_input_overrides_are_excluded_and_node_order_is_controlled(monkeypatch):
    _node_available(monkeypatch)
    commands = []
    environments = []

    def fake_run(command, env):
        commands.append(command)
        environments.append(env.copy())
        return _completed(command)

    monkeypatch.setenv("NODE_OPTIONS", "--require foreign-injected")
    monkeypatch.setenv("PYTHONPATH", "foreign-pythonpath")
    monkeypatch.setenv("PYTHONHOME", "foreign-pythonhome")
    monkeypatch.setenv("APP_REPO_ROOT", "foreign-checkout")
    monkeypatch.setattr(test_fast, "run", fake_run)
    assert test_fast.main() == 0
    node_command = next(command for command in commands if "--test" in command)
    assert "--test-concurrency=1" in node_command
    expected_node_files = sorted(
        str(path.relative_to(ROOT)) for path in (ROOT / "tests" / "js").glob("*.test.mjs")
    )
    assert expected_node_files
    assert "tests/js/format-contract.test.mjs" in expected_node_files
    assert node_command[-len(expected_node_files) :] == expected_node_files
    assert test_fast.NODE_FILES == expected_node_files
    assert environments
    for env in environments:
        assert "NODE_OPTIONS" not in env
        assert "PYTHONPATH" not in env
        assert "PYTHONHOME" not in env
        assert env["APP_REPO_ROOT"] == str(test_fast.ROOT)

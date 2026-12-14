"""Regression tests for explicit text encodings in resource-limit reads."""

import io
import locale
import sys

import pytest

from core import config, resources


def _redirect_resource_paths(monkeypatch, redirects):
    real_path = resources.Path

    def redirected_path(value):
        key = str(value)
        if key in redirects:
            return redirects[key]
        return real_path(value)

    monkeypatch.setattr(resources, "Path", redirected_path)


@pytest.fixture()
def cp1252_default_encoding(monkeypatch):
    """Make pathlib's implicit text encoding behave like a cp1252 Windows host."""
    monkeypatch.setattr(locale, "getpreferredencoding", lambda do_setlocale=True: "cp1252")
    real_text_encoding = io.text_encoding

    def windows_text_encoding(encoding, stacklevel=1):
        if encoding is None:
            return locale.getpreferredencoding(False)
        return real_text_encoding(encoding, stacklevel + 1)

    monkeypatch.setattr(io, "text_encoding", windows_text_encoding)


def test_memory_limit_reads_utf8_when_default_encoding_is_cp1252(
    monkeypatch, tmp_path, cp1252_default_encoding
):
    memory_max = tmp_path / "memory.max"
    memory_max.write_text("１２３\n", encoding="utf-8")
    _redirect_resource_paths(
        monkeypatch,
        {
            "/sys/fs/cgroup/memory.max": memory_max,
            "/sys/fs/cgroup/memory/memory.limit_in_bytes": tmp_path / "memory.limit_in_bytes",
        },
    )

    assert resources.memory_limit() == 123


@pytest.mark.skipif(sys.platform != "linux", reason="limit_memory only reads procfs on Linux")
def test_limit_memory_reads_utf8_when_default_encoding_is_cp1252(
    monkeypatch, tmp_path, cp1252_default_encoding
):
    status = tmp_path / "status"
    status.write_text("Name:\tpython\nVmData:\t    １２３ kB\n", encoding="utf-8")
    _redirect_resource_paths(monkeypatch, {"/proc/self/status": status})
    resource = pytest.importorskip("resource")
    setrlimit_calls = []
    monkeypatch.setattr(config, "CONVERSION_MEMORY_BYTES", 7)
    monkeypatch.setattr(
        resource,
        "getrlimit",
        lambda which: (resource.RLIM_INFINITY, resource.RLIM_INFINITY),
    )
    monkeypatch.setattr(
        resource,
        "setrlimit",
        lambda which, limits: setrlimit_calls.append((which, limits)),
    )

    resources.limit_memory()

    expected_ceiling = 123 * 1024 + 7
    assert setrlimit_calls == [(resource.RLIMIT_DATA, (expected_ceiling, resource.RLIM_INFINITY))]

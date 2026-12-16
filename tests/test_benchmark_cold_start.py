import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCHMARK_SCRIPT = ROOT / "scripts" / "benchmark_cold_start.py"


def _load_benchmark():
    spec = importlib.util.spec_from_file_location("benchmark_cold_start", BENCHMARK_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


benchmark = _load_benchmark()


def test_child_conversion_probe_smoke_schema_counts_and_artifacts(tmp_path):
    input_path = tmp_path / "input.txt"
    input_path.write_text("offline smoke input\n", encoding="utf-8")
    workdir = tmp_path / "conversion-work"
    command = [
        sys.executable,
        str(BENCHMARK_SCRIPT),
        "--child-conversion",
        "--mode",
        "inline",
        "--kind",
        "cold",
        "--family",
        "text",
        "--target",
        "html",
        "--input",
        str(input_path),
        "--workdir",
        str(workdir),
        "--count",
        "2",
    ]
    completed = subprocess.run(  # noqa: S603 -- fixed interpreter and repo-local benchmark script
        command,
        env=benchmark.base_env({"CONVERSION_ISOLATION": "inline", "BENCHMARK_INSTRUMENT_CONVERSION": ""}),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-1000:]
    payload = json.loads(completed.stdout.strip().splitlines()[-1])

    assert set(payload) == {
        "family",
        "target",
        "mode",
        "kind",
        "input",
        "runner_import_ms",
        "sequence",
        "process_wall_ms",
        "self_status",
    }
    assert payload["family"] == "text"
    assert payload["target"] == "html"
    assert payload["mode"] == "inline"
    assert payload["kind"] == "cold"
    assert len(payload["sequence"]) == 2
    assert [row["index"] for row in payload["sequence"]] == [1, 2]
    assert sum(1 for row in payload["sequence"] if row["measured"]) == 2
    assert sum(1 for row in payload["sequence"] if row["ok"]) == 2

    required_row_keys = {
        "index",
        "measured",
        "wall_ms",
        "ok",
        "extension",
        "notes",
        "output_path",
        "output_bytes",
        "raw_sha256",
        "canonical_sha256",
        "cpu_ms",
        "self_status",
    }
    for row in payload["sequence"]:
        assert required_row_keys <= set(row)
        assert row["extension"] == "html"
        assert len(row["raw_sha256"]) == 64
        assert len(row["canonical_sha256"]) == 64
        output_path = Path(row["output_path"])
        assert output_path.is_file()
        assert output_path.parent == workdir
        assert output_path.stat().st_size == row["output_bytes"]
        assert "offline smoke input" in output_path.read_text(encoding="utf-8")


def test_orchestrated_evidence_smoke_schema_sections_and_environment(monkeypatch):
    replacements = {
        "measure_python_launch": {"probe": "python_launch"},
        "measure_imports": {"probe": "imports"},
        "measure_process_probe": {"probe": "process_probe"},
        "measure_route_probe": {"probe": "route_probe"},
        "measure_servers": {"probe": "servers"},
        "measure_error_parity": {"probe": "error_parity"},
    }
    for function_name, payload in replacements.items():
        monkeypatch.setattr(benchmark, function_name, lambda args, payload=payload: payload)
    monkeypatch.setattr(
        benchmark,
        "measure_conversions",
        lambda args, tempdir: {"probe": "conversions", "rows": [], "matrix_size": 0},
    )
    monkeypatch.setattr(benchmark, "git_head", lambda: "0" * 40)

    monkeypatch.setattr(
        benchmark,
        "meminfo_totals",
        lambda: {"total_ram_bytes": 8192, "total_swap_bytes": 0},
    )

    evidence = benchmark.orchestrate(SimpleNamespace())

    assert evidence["schema"] == "321convert-cold-start-benchmark-v2"
    measurement_sections = [
        "python_launch",
        "imports",
        "process_probe",
        "route_probe_in_process",
        "servers",
        "conversions",
        "error_parity",
    ]
    assert len(measurement_sections) == 7
    for section in measurement_sections:
        assert section in evidence
    assert evidence["conversions"]["matrix_size"] == 0
    assert evidence["conversions"]["rows"] == []
    assert isinstance(evidence["benchmark_wall_s"], float)
    assert evidence["git_head_at_start"] == "0" * 40
    assert evidence["environment"]["memory"]["total_ram_bytes"] > 0
    assert "cgroup" in evidence["environment"]["memory"]
    assert "conversion_resource_environment" in evidence["environment"]


def test_environment_info_records_resource_environment_and_numpy(monkeypatch):
    for name in benchmark.CONVERSION_RESOURCE_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CONVERSION_MEMORY_BYTES", "123456")
    monkeypatch.setenv("MAX_CONCURRENT_CONVERSIONS", "1")
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "7")

    from importlib import metadata

    monkeypatch.setattr(
        benchmark,
        "meminfo_totals",
        lambda: {"total_ram_bytes": None, "total_swap_bytes": None},
    )
    monkeypatch.setattr(
        benchmark,
        "cgroup_memory_info",
        lambda: {"version": None, "path": None, "available": False},
    )

    real_version = metadata.version

    def simulated_version(name):
        if name == "numpy":
            return "2.4.0"
        return real_version(name)

    monkeypatch.setattr(metadata, "version", simulated_version)
    info = benchmark.environment_info()

    assert info["memory"]["total_ram_bytes"] is None
    assert info["memory"]["total_swap_bytes"] is None
    assert info["memory"]["cgroup"]["available"] is False
    variables = info["conversion_resource_environment"]
    assert set(variables) == set(benchmark.CONVERSION_RESOURCE_ENV_VARS)
    assert variables["CONVERSION_MEMORY_BYTES"] == "123456"
    assert variables["MAX_CONCURRENT_CONVERSIONS"] == "1"
    assert variables["OPENBLAS_NUM_THREADS"] == "7"
    assert variables["OMP_NUM_THREADS"] is None
    assert info["package_versions"]["numpy"] == "2.4.0"

    def without_numpy(name):
        if name == "numpy":
            raise metadata.PackageNotFoundError(name)
        return real_version(name)

    monkeypatch.setattr(metadata, "version", without_numpy)
    assert benchmark.package_versions()["numpy"] is None


def test_environment_info_records_conversion_resource_caps(monkeypatch):
    monkeypatch.setattr(
        benchmark,
        "meminfo_totals",
        lambda: {"total_ram_bytes": None, "total_swap_bytes": None},
    )
    monkeypatch.setattr(
        benchmark,
        "cgroup_memory_info",
        lambda: {"version": None, "path": None, "available": False},
    )
    examples = {
        "MAX_UPLOAD_BYTES": "1024",
        "MAX_OUTPUT_BYTES": "4096",
        "MAX_IMAGE_PIXELS": "1000",
        "MAX_PDF_PAGES": "3",
        "PDF_RENDER_SCALE": "1.5",
        "MAX_SPREADSHEET_CELLS": "25",
        "MAX_HTML_BYTES": "512",
        "OCR_TIME_BUDGET": "2.5",
        "OCR_RENDER_SCALE": "1.25",
        "RATE_LIMIT_REQUESTS": "30",
        "RATE_LIMIT_WINDOW": "120",
    }
    for name, value in examples.items():
        monkeypatch.setenv(name, value)

    variables = benchmark.environment_info()["conversion_resource_environment"]

    for name, value in examples.items():
        assert variables[name] == value


@pytest.mark.parametrize(
    "option",
    [
        "--import-repeats",
        "--process-probe-repeats",
        "--inner-process-repeats",
        "--server-repeats",
        "--route-repeats",
        "--cold-repeats",
        "--warm-repeats",
        "--error-repeats",
        "--count",
        "--repeats",
        "--inner-repeats",
    ],
)
@pytest.mark.parametrize("value", ["0", "-1"])
def test_benchmark_rejects_non_positive_repeat_counts(option, value):
    with pytest.raises(SystemExit) as excinfo:
        benchmark.build_parser().parse_args([option, value])

    assert excinfo.value.code == 2


@pytest.mark.parametrize("value", ["0", "-0.5", "nan", "inf"])
def test_benchmark_rejects_invalid_child_timeout(value):
    with pytest.raises(SystemExit) as excinfo:
        benchmark.build_parser().parse_args(["--child-timeout", value])

    assert excinfo.value.code == 2


def test_selected_matrix_accepts_whitespace_around_selector_items():
    selected = benchmark.selected_matrix("image->jpg, pdf->txt")

    assert set(selected) == {("image", "jpg"), ("pdf", "txt")}
    assert len(selected) == 2


@pytest.mark.parametrize(
    "workloads", ["image", "image->", "->jpg", "image->jpg,,pdf->txt", "image->jpg->extra"]
)
def test_selected_matrix_rejects_malformed_selectors(workloads):
    with pytest.raises(RuntimeError, match="malformed workload selector"):
        benchmark.selected_matrix(workloads)


def test_main_rejects_malformed_workload_before_orchestration(monkeypatch, tmp_path):
    output = tmp_path / "evidence.json"
    monkeypatch.setattr(
        sys,
        "argv",
        ["benchmark_cold_start.py", "--workloads", "not-a-selector", "--output", str(output)],
    )
    monkeypatch.setattr(benchmark, "orchestrate", lambda args: {"benchmark_wall_s": 0.0})

    with pytest.raises(RuntimeError, match="malformed workload selector"):
        benchmark.main()

    assert not output.exists()


def test_measure_process_probe_preserves_partial_failures_without_time_statistics(monkeypatch):
    def failed_probe(*args, **kwargs):
        return {
            "wall_ms": 12.5,
            "stdout": "child failed before json",
            "stderr": "simulated child failure",
            "returncode": 1,
        }

    monkeypatch.setattr(benchmark, "run_timed", failed_probe)
    args = SimpleNamespace(process_probe_repeats=2, inner_process_repeats=1)

    result = benchmark.measure_process_probe(args)

    assert result["external_wall"]["n"] == 2
    assert result["external_maxrss"] is None
    assert result["warm_up"] is None
    assert result["worker_start_return_medians"] == []
    assert result["worker_close_join_medians"] == []
    assert result["tree_after_warm_first"] is None
    assert len(result["raw"]) == 2
    assert all("simulated child failure" in row["stderr"] for row in result["raw"])


def test_meminfo_totals_parses_ram_and_swap(tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       1024 kB\nSwapTotal:       2048 kB\n", encoding="utf-8")

    totals = benchmark.meminfo_totals(meminfo)

    assert totals == {"total_ram_bytes": 1024 * 1024, "total_swap_bytes": 2048 * 1024}


def test_meminfo_totals_tolerates_missing_and_malformed_values(tmp_path):
    missing = benchmark.meminfo_totals(tmp_path / "missing")
    assert missing == {"total_ram_bytes": None, "total_swap_bytes": None}

    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: not-a-number kB\nSwapTotal: 2 kB\n", encoding="utf-8")
    assert benchmark.meminfo_totals(meminfo) == {"total_ram_bytes": None, "total_swap_bytes": 2048}


def test_cgroup_memory_v2_reads_leaf_state_and_unlimited_values(tmp_path):
    cgroup_root = tmp_path / "cgroup"
    leaf = cgroup_root / "system.slice" / "example.service"
    leaf.mkdir(parents=True)
    (leaf / "memory.max").write_text("max\n", encoding="utf-8")
    (leaf / "memory.current").write_text("123456\n", encoding="utf-8")
    (leaf / "memory.peak").write_text("223456\n", encoding="utf-8")
    (leaf / "memory.swap.max").write_text("999999\n", encoding="utf-8")
    (leaf / "memory.swap.current").write_text("12\n", encoding="utf-8")
    (leaf / "memory.events").write_text("low 0\nhigh 1\nmax 2\noom 3\noom_kill 4\n", encoding="utf-8")
    (leaf / "memory.stat").write_text("anon 100\nfile 200\nswapcached 3\n", encoding="utf-8")
    proc_cgroup = tmp_path / "proc-cgroup"
    proc_cgroup.write_text("0::/system.slice/example.service\n", encoding="utf-8")

    info = benchmark.cgroup_memory_info(cgroup_root, proc_cgroup)

    assert info["version"] == 2
    assert info["available"] is True
    assert info["path"] == "/system.slice/example.service"
    assert info["memory_max_raw"] == "max"
    assert info["memory_max_bytes"] is None
    assert info["memory_current_bytes"] == 123456
    assert info["memory_peak_bytes"] == 223456
    assert info["memory_swap_max_bytes"] == 999999
    assert info["memory_swap_current_bytes"] == 12
    assert info["events"]["oom_kill"] == 4
    assert info["stat"] == {"anon": 100, "file": 200, "swapcached": 3}


def test_cgroup_memory_v1_reads_controller_state(tmp_path):
    cgroup_root = tmp_path / "cgroup"
    leaf = cgroup_root / "memory" / "slice" / "example.service"
    leaf.mkdir(parents=True)
    (leaf / "memory.limit_in_bytes").write_text("1000\n", encoding="utf-8")
    (leaf / "memory.usage_in_bytes").write_text("500\n", encoding="utf-8")
    (leaf / "memory.max_usage_in_bytes").write_text("700\n", encoding="utf-8")
    (leaf / "memory.memsw.limit_in_bytes").write_text("2000\n", encoding="utf-8")
    (leaf / "memory.memsw.usage_in_bytes").write_text("600\n", encoding="utf-8")
    (leaf / "memory.failcnt").write_text("3\n", encoding="utf-8")
    (leaf / "memory.oom_control").write_text(
        "oom_kill_disable 0\nunder_oom 0\noom_kill 2\n", encoding="utf-8"
    )
    proc_cgroup = tmp_path / "proc-cgroup"
    proc_cgroup.write_text("4:cpu,cpuacct:/other\n2:memory:/slice/example.service\n", encoding="utf-8")

    info = benchmark.cgroup_memory_info(cgroup_root, proc_cgroup)

    assert info["version"] == 1
    assert info["available"] is True
    assert info["path"] == "/slice/example.service"
    assert info["memory_limit_bytes"] == 1000
    assert info["memory_usage_bytes"] == 500
    assert info["memory_max_usage_bytes"] == 700
    assert info["memory_memsw_limit_bytes"] == 2000
    assert info["memory_memsw_usage_bytes"] == 600
    assert info["failcnt"] == 3
    assert info["oom_control"]["oom_kill"] == 2


def test_cgroup_memory_missing_path_is_explicitly_unavailable(tmp_path):
    cgroup_root = tmp_path / "cgroup"
    cgroup_root.mkdir()
    proc_cgroup = tmp_path / "proc-cgroup"
    proc_cgroup.write_text("0::/missing.service\n", encoding="utf-8")

    info = benchmark.cgroup_memory_info(cgroup_root, proc_cgroup)

    assert info["version"] == 2
    assert info["available"] is False
    assert info["path"] == "/missing.service"


def test_cgroup_memory_hybrid_uses_legacy_memory_controller(tmp_path):
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "unified.slice").mkdir(parents=True)
    legacy = cgroup_root / "memory" / "legacy.slice"
    legacy.mkdir(parents=True)
    (legacy / "memory.usage_in_bytes").write_text("512\n", encoding="utf-8")
    proc_cgroup = tmp_path / "proc-cgroup"
    proc_cgroup.write_text("0::/unified.slice\n2:memory:/legacy.slice\n", encoding="utf-8")

    info = benchmark.cgroup_memory_info(cgroup_root, proc_cgroup)

    assert info["version"] == 1
    assert info["available"] is True
    assert info["path"] == "/legacy.slice"
    assert info["memory_usage_bytes"] == 512


def test_cgroup_membership_without_readable_memory_data_is_unavailable(tmp_path):
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "no-memory").mkdir(parents=True)
    (cgroup_root / "memory" / "no-memory").mkdir(parents=True)
    proc_cgroup = tmp_path / "proc-cgroup"
    for line, version in (("0::/no-memory\n", 2), ("2:memory:/no-memory\n", 1)):
        proc_cgroup.write_text(line, encoding="utf-8")
        info = benchmark.cgroup_memory_info(cgroup_root, proc_cgroup)
        assert info["version"] == version
        assert info["available"] is False
        assert info["path"] == "/no-memory"

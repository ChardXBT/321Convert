import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_registry_property.py"
SEED = 20261202
PREFIX_ITERATIONS = 384

spec = importlib.util.spec_from_file_location("check_registry_property", SCRIPT)
assert spec is not None and spec.loader is not None
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


def run_prefix():
    return checker.run_property_check(
        seed=SEED,
        iterations=PREFIX_ITERATIONS,
        max_seconds=10.0,
    )


def test_seeded_registry_property_prefix_is_clean_and_deterministic():
    first = run_prefix()
    second = run_prefix()

    assert first["completed_iterations"] == PREFIX_ITERATIONS
    assert first["stopped_reason"] == "completed"
    assert first["mismatch_cases"] == 0
    assert first["mismatch_events"] == 0
    assert first["case_digest"] == second["case_digest"]
    assert first["distinct_inputs"] == second["distinct_inputs"]
    assert 0 < first["distinct_inputs"] <= PREFIX_ITERATIONS

    coverage = first["coverage"]
    assert coverage["families_exercised"] == coverage["families_total"]
    assert coverage["input_extensions_exercised"] == coverage["input_extensions_total"]
    assert coverage["outputs_exercised"] == coverage["outputs_total"]
    assert coverage["pairs_exercised"] == coverage["pairs_total"]


def test_seeded_registry_prefix_covers_representative_option_edges():
    result = run_prefix()
    modes = result["generation_modes"]

    for mode in (
        "int:blank",
        "int:minimum",
        "int:maximum",
        "int:below",
        "int:above",
        "int:nonnumeric",
        "int:huge",
        "str:blank",
        "str:max_length",
        "str:overlong",
        "str:unicode",
        "str:whitespace_wrapped",
    ):
        assert modes[mode] > 0, mode

    coverage = result["coverage"]
    assert coverage["validation_errors"] > 0
    assert coverage["non_applicable_values_supplied"] > 0
    assert coverage["defaulted_option_instances"] > 0


def test_registry_property_time_box_stops_before_excess_cost():
    result = checker.run_property_check(seed=SEED, iterations=1000, max_seconds=0.0)

    assert result["completed_iterations"] == 0
    assert result["case_count"] == 0
    assert result["distinct_case_count"] == 0
    assert result["stopped_reason"] == "time_box_exceeded"


def test_registry_property_positive_time_box_bounds_excess_cost():
    result = checker.run_property_check(seed=SEED, iterations=1000, max_seconds=0.000001)

    assert result["completed_iterations"] < 1000
    assert result["completed_iterations"] <= 128
    assert result["stopped_reason"] == "time_box_exceeded"


def test_registry_property_zero_iterations_are_reported_exactly():
    result = checker.run_property_check(seed=SEED, iterations=0, max_seconds=10.0)

    assert result["completed_iterations"] == 0
    assert result["case_count"] == 0
    assert result["distinct_case_count"] == 0
    assert result["mismatch_cases"] == 0
    assert result["stopped_reason"] == "completed"


def test_registry_property_reports_injected_validation_mismatch(monkeypatch):
    def broken_validate_options(_family_id, _output_ext, _form):
        return {}

    monkeypatch.setattr(checker.registry, "validate_options", broken_validate_options)
    result = checker.run_property_check(seed=SEED, iterations=8, max_seconds=1.0)

    assert result["mismatch_cases"] > 0
    assert result["mismatch_events"] >= result["mismatch_cases"]
    assert any("validation" in item for item in result["first_mismatches"])


@pytest.mark.parametrize("iterations", [-1, -1000])
def test_registry_property_negative_iterations_are_rejected(iterations):
    with pytest.raises(ValueError, match="iterations"):
        checker.run_property_check(seed=SEED, iterations=iterations, max_seconds=10.0)


@pytest.mark.parametrize("max_seconds", [-1.0, float("nan"), float("inf")])
def test_registry_property_invalid_time_box_is_rejected(max_seconds):
    with pytest.raises(ValueError, match="time box"):
        checker.run_property_check(seed=SEED, iterations=10, max_seconds=max_seconds)

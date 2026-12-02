import importlib.util
from pathlib import Path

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
        "str:blank",
        "str:max_length",
        "str:overlong",
        "str:whitespace_wrapped",
    ):
        assert modes[mode] > 0, mode

    coverage = result["coverage"]
    assert coverage["validation_errors"] > 0
    assert coverage["non_applicable_values_supplied"] > 0
    assert coverage["defaulted_option_instances"] > 0


def test_registry_property_time_box_stops_before_excess_cost():
    result = checker.run_property_check(seed=SEED, iterations=1000, max_seconds=-1.0)

    assert result["completed_iterations"] == 0
    assert result["case_count"] == 0
    assert result["distinct_case_count"] == 0
    assert result["stopped_reason"] == "time_box_exceeded"

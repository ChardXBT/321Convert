from importlib import metadata as importlib_metadata

import pytest

from scripts import benchmark_conversion_energy as benchmark


@pytest.mark.parametrize("flag", ["--cold-repetitions", "--warm-repetitions"])
@pytest.mark.parametrize("value", ["0", "-1"])
def test_repetition_arguments_reject_non_positive_counts(flag, value):
    with pytest.raises(SystemExit) as excinfo:
        benchmark.parse_args([flag, value])

    assert excinfo.value.code == 2


def test_package_versions_include_pdf_fixture_generator():
    assert benchmark.package_versions()["reportlab"] == importlib_metadata.version("reportlab")

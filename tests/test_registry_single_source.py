"""Regression guards for single-sourcing family option applicability."""

import pytest

from core import registry


def _pairwise_option_ids(family):
    return {option.id for output in family.outputs for option in registry.options_for(family.id, output)}


@pytest.mark.parametrize(
    ("family_id", "expected"),
    [
        ("image", ["quality", "max_dimension"]),
        ("pdf", ["quality"]),
        ("spreadsheet", ["sheet_name"]),
        ("csv", []),
        ("docx", []),
        ("html", []),
        ("text", ["title"]),
        ("markdown", ["title"]),
    ],
)
def test_family_option_descriptor_contract_and_order(family_id, expected):
    described = {family["id"]: family for family in registry.describe()["families"]}
    assert described[family_id]["options"] == expected


def test_family_options_are_exactly_the_pairwise_union():
    described = {family["id"]: family for family in registry.describe()["families"]}
    for family in registry.FAMILIES:
        assert len(described[family.id]["options"]) == len(set(described[family.id]["options"]))
        assert set(described[family.id]["options"]) == _pairwise_option_ids(family)


def test_no_parallel_family_option_applicability_adapter():
    assert not hasattr(registry, "_applies_to_family")

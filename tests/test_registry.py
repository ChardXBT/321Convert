import pytest

import conversions
from core import registry
from core.errors import RequestValidationError


def test_every_advertised_output_has_a_converter():
    for family in registry.describe()["families"]:
        for output in family["outputs"]:
            assert (family["id"], output["ext"]) in conversions.CONVERTERS


def test_every_converter_is_advertised():
    advertised = {
        (family["id"], output["ext"])
        for family in registry.describe()["families"]
        for output in family["outputs"]
    }
    assert set(conversions.CONVERTERS) == advertised


def test_mimetypes_cover_every_output_including_zip():
    for ext, output in registry.OUTPUT_FORMATS.items():
        assert output.mimetype, ext
    assert registry.output_format("zip").mimetype == "application/zip"


def test_describe_shape():
    described = registry.describe()
    assert described["max_upload_mb"] >= 1
    assert ".heic" in described["accept"] and ".md" in described["accept"]
    image = next(f for f in described["families"] if f["id"] == "image")
    assert {"ext": "avif", "label": "AVIF"} in image["outputs"]
    assert "quality" in image["options"]


def test_quality_bounds_and_type():
    for bad in ("0", "101", "abc"):
        with pytest.raises(RequestValidationError) as info:
            registry.validate_options("image", "jpg", {"quality": bad})
        assert "Quality must be a whole number between 1 and 100." in str(info.value)


def test_blank_option_uses_default():
    assert registry.validate_options("image", "jpg", {"quality": ""}) == {"quality": 82}
    assert registry.validate_options("image", "jpg", {}) == {"quality": 82}


def test_options_not_applicable_are_dropped():
    assert registry.validate_options("image", "png", {"quality": "50"}) == {}
    assert registry.validate_options("spreadsheet", "csv", {"quality": "50"}) == {}
    assert registry.validate_options("text", "html", {"title": "Hi"}) == {"title": "Hi"}
    assert registry.validate_options("text", "pdf", {"title": "Hi"}) == {}


def test_sheet_name_truncated_and_control_chars_stripped():
    value = "A" * 150 + "\x00\x07"
    options = registry.validate_options("spreadsheet", "csv", {"sheet_name": value})
    assert options["sheet_name"] == "A" * 100


def test_stem_is_ignored_from_the_form():
    options = registry.validate_options("image", "jpg", {"_stem": "evil"})
    assert "_stem" not in options


def test_unknown_fields_ignored():
    assert registry.validate_options("image", "jpg", {"nonsense": "x"}) == {"quality": 82}


def _advertised_combinations():
    return [
        (family["id"], output["ext"])
        for family in registry.describe()["families"]
        for output in family["outputs"]
    ]


def _described_option_applies(described_option, family_id, output_ext):
    outputs = described_option["outputs"]
    families = described_option["families"]
    return (outputs is None or output_ext in outputs) and (families is None or family_id in families)


def test_generated_conversion_matrix_has_exactly_one_callable_implementation():
    advertised = _advertised_combinations()
    assert len(advertised) == len(set(advertised))
    assert set(conversions.CONVERTERS) == set(advertised)
    for key in advertised:
        assert list(conversions.CONVERTERS).count(key) == 1
        assert callable(conversions.CONVERTERS[key])
        assert key[1] in registry.OUTPUT_FORMATS


def test_generated_option_matrix_matches_descriptor_and_validation():
    described = registry.describe()
    described_options = described["options"]
    for family in described["families"]:
        output_exts = [output["ext"] for output in family["outputs"]]
        assert len(output_exts) == len(set(output_exts))
        union = set()
        for output_ext in output_exts:
            applicable_now = []
            form = {"unknown": "ignored"}
            expected = {}
            for option in registry.OPTIONS:
                described_option = described_options[option.id]
                for field in (
                    "label",
                    "type",
                    "default",
                    "minimum",
                    "maximum",
                    "max_length",
                    "help",
                    "outputs",
                    "families",
                ):
                    expected_value = getattr(option, field)
                    if field in {"outputs", "families"}:
                        expected_value = sorted(expected_value) if expected_value else None
                    assert described_option[field] == expected_value
                applies = _described_option_applies(described_option, family["id"], output_ext)
                assert applies == (option in registry.options_for(family["id"], output_ext))
                if applies:
                    applicable_now.append(option.id)
                    union.add(option.id)
                    if option.type == "int":
                        form[option.id] = str(option.minimum)
                        expected[option.id] = option.minimum
                    else:
                        form[option.id] = "Evidence"
                        expected[option.id] = "Evidence"
                else:
                    form[option.id] = "1" if option.type == "int" else "ignored"
            assert registry.validate_options(family["id"], output_ext, form) == expected
            assert [option.id for option in registry.options_for(family["id"], output_ext)] == applicable_now
        assert set(family["options"]) == union


def test_generated_option_defaults_and_accepted_ranges():
    combinations = _advertised_combinations()
    for option in registry.OPTIONS:
        applicable = [
            (family_id, output_ext)
            for family_id, output_ext in combinations
            if option in registry.options_for(family_id, output_ext)
        ]
        assert applicable, f"{option.id} is never applicable"
        for family_id, output_ext in applicable:
            empty_expected = {
                other.id: other.default
                for other in registry.options_for(family_id, output_ext)
                if other.default is not None
            }
            assert registry.validate_options(family_id, output_ext, {}) == empty_expected
            assert registry.validate_options(family_id, output_ext, {option.id: ""}) == empty_expected
            assert registry.validate_options(family_id, output_ext, {option.id: "   "}) == empty_expected

            if option.type == "int":
                assert option.minimum is not None
                assert option.maximum is not None
                assert option.minimum <= option.maximum
                for value in (option.minimum, option.maximum):
                    assert registry.validate_options(family_id, output_ext, {option.id: str(value)}) == {
                        **empty_expected,
                        option.id: value,
                    }
                for value in (option.minimum - 1, option.maximum + 1, "not-a-number"):
                    with pytest.raises(RequestValidationError) as info:
                        registry.validate_options(family_id, output_ext, {option.id: str(value)})
                    assert option.label in str(info.value)
                    assert str(option.minimum) in str(info.value)
                    assert str(option.maximum) in str(info.value)
            else:
                assert option.max_length is not None and option.max_length > 0
                exact = "x" * option.max_length
                over = "x" * (option.max_length + 1)
                assert registry.validate_options(family_id, output_ext, {option.id: exact}) == {
                    **empty_expected,
                    option.id: exact,
                }
                assert registry.validate_options(family_id, output_ext, {option.id: over}) == {
                    **empty_expected,
                    option.id: exact,
                }
                assert registry.validate_options(family_id, output_ext, {option.id: " \x00kept\x07 "}) == {
                    **empty_expected,
                    option.id: "kept",
                }

import io
import json
import re

import pytest

from core import config, registry, runner
from core.errors import ConversionCrashed
from core.runner import ConversionResult
from tests import samples

CONTROL_IDS = {
    "quality": "optQuality",
    "max_dimension": "optMaxDimension",
    "sheet_name": "optSheetName",
    "title": "optTitle",
}

FORM_VALUES = {
    "quality": "1",
    "max_dimension": "16",
    "sheet_name": "  Contract sheet  ",
    "title": "  Contract title  ",
}

INPUT_BUILDERS = {
    "image": samples.png,
    "pdf": lambda: samples.pdf_text(["contract text with enough selectable characters"]),
    "spreadsheet": samples.xlsx,
    "csv": samples.csv_text,
    "docx": samples.docx,
    "html": samples.html,
    "text": samples.text,
    "markdown": samples.markdown,
}

INPUT_EXTENSIONS = {
    "image": "png",
    "pdf": "pdf",
    "spreadsheet": "xlsx",
    "csv": "csv",
    "docx": "docx",
    "html": "html",
    "text": "txt",
    "markdown": "md",
}


def _element_attrs(page: str, element_id: str) -> dict[str, str]:
    match = re.search(
        rf"<(?:input|output)\b(?=[^>]*\bid=\"{re.escape(element_id)}\")(?P<attrs>[^>]*)>",
        page,
    )
    assert match, f"missing input/output element #{element_id}"
    return dict(re.findall(r"([\w-]+)=\"([^\"]*)\"", match.group("attrs")))


def _embedded_registry(page: str) -> dict:
    match = re.search(
        r"<script id=\"registry\" type=\"application/json\">(?P<json>.*?)</script>",
        page,
        re.S,
    )
    assert match, "missing embedded registry JSON"
    return json.loads(match.group("json"))


def _capture_runner(monkeypatch, result_extension=None):
    jobs = []

    def fake_run(family_id, output_ext, input_path, output_path, options):
        extension = result_extension or output_ext
        result_path = output_path if extension == output_ext else output_path.with_suffix(f".{extension}")
        result_path.write_bytes(b"contract output")
        jobs.append((family_id, output_ext, input_path, output_path, options))
        return ConversionResult(str(result_path), extension, ["contract note"])

    monkeypatch.setattr(runner, "run", fake_run)
    return jobs


def test_format_descriptor_is_identical_for_http_api_and_web(client):
    described = registry.describe()
    api_response = client.get("/api/formats")
    page = client.get("/").data.decode()

    assert api_response.status_code == 200
    assert api_response.get_json() == described
    assert _embedded_registry(page) == described
    assert _element_attrs(page, "fileInput")["accept"] == described["accept"]


def test_web_option_controls_mirror_registry_metadata(client):
    described = registry.describe()
    page = client.get("/").data.decode()

    assert set(CONTROL_IDS) == set(described["options"])
    for option_id, metadata in described["options"].items():
        control_id = CONTROL_IDS[option_id]
        attrs = _element_attrs(page, control_id)
        label = re.search(rf"<label for=\"{control_id}\">(?P<label>.*?)</label>", page, re.S)
        assert label, f"missing label for {control_id}"
        assert label.group("label") == metadata["label"]

        if metadata["type"] == "int":
            assert attrs["type"] in {"number", "range"}
        elif metadata["type"] == "str":
            assert attrs["type"] == "text"
        else:
            raise AssertionError(f"unhandled registry option type {metadata['type']}")

        for metadata_key, attribute in (("minimum", "min"), ("maximum", "max"), ("max_length", "maxlength")):
            if metadata[metadata_key] is None:
                assert attribute not in attrs
            else:
                assert attrs.get(attribute) == str(metadata[metadata_key])
        if metadata["default"] is None:
            assert attrs.get("value", "") == ""
        else:
            assert attrs.get("value") == str(metadata["default"])

    quality = described["options"]["quality"]
    output_value = re.search(r"<output id=\"optQualityValue\"[^>]*>(?P<value>.*?)</output>", page, re.S)
    assert output_value and output_value.group("value") == str(quality["default"])
    quality_help = re.search(
        r"<div class=\"field\" id=\"fieldQuality\"[^>]*>.*?<p class=\"field-help\">(?P<help>.*?)</p>",
        page,
        re.S,
    )
    assert quality_help, "missing quality help text"
    missing_labels = [
        registry.output_format(ext).label
        for ext in quality["outputs"]
        if registry.output_format(ext).label not in quality_help.group("help")
    ]
    assert missing_labels == []


def test_generated_matrix_hands_validated_options_to_worker(client, monkeypatch):
    described = registry.describe()
    assert set(FORM_VALUES) == set(described["options"])
    jobs = _capture_runner(monkeypatch)

    for family in described["families"]:
        builder = INPUT_BUILDERS.get(family["id"])
        extension = INPUT_EXTENSIONS.get(family["id"])
        assert builder is not None and extension is not None, f"no fixture for family {family['id']}"
        filename = f"contract sample.{extension}"
        for output in family["outputs"]:
            target = output["ext"]
            response = samples.convert(client, filename, builder(), target, **FORM_VALUES)
            assert response.status_code == 200, (family["id"], target, response.get_json(silent=True))
            assert response.data == b"contract output"
            assert response.mimetype == registry.output_format(target).mimetype
            assert json.loads(response.headers["X-Conversion-Notes"]) == ["contract note"]

            family_id, output_ext, input_path, output_path, options = jobs[-1]
            assert (family_id, output_ext) == (family["id"], target)
            assert input_path.name == f"input.{extension}"
            assert output_path.name == f"output.{target}"

            expected = {}
            for option in registry.options_for(family["id"], target):
                raw = FORM_VALUES[option.id]
                expected[option.id] = int(raw) if option.type == "int" else raw.strip()
            expected["_stem"] = "contract sample"
            assert options == expected

            expected_name = f"contract sample.{target}"
            if target == extension:
                expected_name = f"contract sample-converted.{target}"
            assert expected_name in response.headers["Content-Disposition"]

    assert len(jobs) == sum(len(family["outputs"]) for family in described["families"])


def test_worker_reported_zip_extension_drives_mimetype_and_download_name(client, monkeypatch):
    _capture_runner(monkeypatch, result_extension="zip")
    response = samples.convert(
        client,
        "multi page.pdf",
        samples.pdf_text(["contract text with enough selectable characters"]),
        "jpg",
    )

    assert response.status_code == 200
    assert response.mimetype == "application/zip"
    assert "multi page.zip" in response.headers["Content-Disposition"]
    assert json.loads(response.headers["X-Conversion-Notes"]) == ["contract note"]


def test_unsupported_format_requests_fail_before_worker(client, monkeypatch):
    calls = []

    def forbidden_run(*args):
        calls.append(args)
        raise AssertionError("unsupported formats must not reach the worker")

    monkeypatch.setattr(runner, "run", forbidden_run)
    cases = [
        (".png", io.BytesIO(b"x"), "jpg", "The file has no extension."),
        ("noext", io.BytesIO(b"x"), "jpg", "The file has no extension."),
        ("tool.EXE", io.BytesIO(b"x"), "jpg", "Files of type .exe are not supported."),
        ("photo.png", samples.png(), "exe", "Image files cannot be converted to EXE."),
        ("book.xlsx", samples.xlsx(), "jpg", "Spreadsheet files cannot be converted to JPG."),
    ]
    for filename, payload, target, message in cases:
        response = samples.convert(client, filename, payload, target)
        assert response.status_code == 400
        assert response.get_json() == {"success": False, "error": message}
    assert calls == []


def test_unadvertised_worker_pair_is_contained_without_output(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CONVERSION_ISOLATION", "inline")
    source = tmp_path / "input.png"
    output = tmp_path / "output.exe"
    source.write_bytes(b"x")

    with pytest.raises(ConversionCrashed):
        runner.run("image", "exe", source, output, {})
    assert not output.exists()


def test_legacy_routes_keep_public_options_and_output_naming(client, monkeypatch):
    jobs = _capture_runner(monkeypatch)

    image_response = client.post(
        "/convert",
        data={
            "image": (samples.png(), "legacy photo.png"),
            "output_format": "jpg",
            "quality": "1",
        },
        content_type="multipart/form-data",
    )
    assert image_response.status_code == 200
    assert jobs[-1][1] == "jpg"
    assert jobs[-1][4]["quality"] == 1
    assert "legacy photo.jpg" in image_response.headers["Content-Disposition"]

    document_response = client.post(
        "/document/convert",
        data={
            "file": (samples.text(), "legacy note.txt"),
            "conversion_type": "text_to_html",
            "title": "  Legacy title  ",
        },
        content_type="multipart/form-data",
    )
    assert document_response.status_code == 200
    assert jobs[-1][1] == "html"
    assert jobs[-1][4]["title"] == "Legacy title"
    assert "legacy note.html" in document_response.headers["Content-Disposition"]

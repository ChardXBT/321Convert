"""Machine-checkable slices of the public API/configuration inventory.

These tests intentionally describe the current compatibility surface. They are
not a preference for every shape here; changing a redundant representation
should be a conscious contract decision documented in docs/PUBLIC-API-INVENTORY.md.
"""

import json
import re
from pathlib import Path

import app as app_module
import conversions
from core import config, registry
from tests import samples

ROOT = Path(__file__).resolve().parents[1]


def _snake(camel: str) -> str:
    return re.sub(r"(?<!^)([A-Z])", r"_\1", camel).lower()


def test_public_http_route_inventory_exact():
    actual = {rule.rule: set(rule.methods) for rule in app_module.app.url_map.iter_rules()}
    assert actual == {
        "/": {"GET", "HEAD", "OPTIONS"},
        "/api/convert": {"POST", "OPTIONS"},
        "/api/formats": {"GET", "HEAD", "OPTIONS"},
        "/convert": {"POST", "OPTIONS"},
        "/document/convert": {"POST", "OPTIONS"},
        "/health": {"GET", "HEAD", "OPTIONS"},
        "/robots.txt": {"GET", "HEAD", "OPTIONS"},
        "/static/<path:filename>": {"GET", "HEAD", "OPTIONS"},
    }


def test_registry_inventory_counts():
    assert len(registry.FAMILIES) == 8
    assert len({ext for family in registry.FAMILIES for ext in family.extensions}) == 21
    assert len(registry.OUTPUT_FORMATS) == 16
    assert len({output for family in registry.FAMILIES for output in family.outputs}) == 15
    assert len(registry.OPTIONS) == 4
    assert sum(len(family.outputs) for family in registry.FAMILIES) == 26
    assert len(conversions.CONVERTERS) == 26
    option_slots = sum(
        len(registry.options_for(family.id, output))
        for family in registry.FAMILIES
        for output in family.outputs
    )
    assert option_slots == 20


def test_accept_list_is_a_transport_copy_of_family_extensions():
    described = registry.describe()
    canonical = {f".{ext}" for family in registry.FAMILIES for ext in family.extensions}
    assert set(described["accept"].split(",")) == canonical


def test_family_option_unions_are_pairwise_applicability_copies():
    described = {family["id"]: family for family in registry.describe()["families"]}
    for family in registry.FAMILIES:
        expected = [
            option.id
            for option in registry.OPTIONS
            if any(option in registry.options_for(family.id, output) for output in family.outputs)
        ]
        assert described[family.id]["options"] == expected


def test_redundancy_table_arithmetic_matches_the_documented_total():
    inventory = (ROOT / "docs/PUBLIC-API-INVENTORY.md").read_text(encoding="utf-8")
    section = inventory.split("## Redundant-concept count", 1)[1].split("## Three highest-value findings", 1)[
        0
    ]
    counts = []
    total = None
    for line in section.splitlines():
        if not line.startswith("| "):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 3 or cells[0] in {"Redundant representation", "---"}:
            continue
        if cells[0] == "**Total**":
            total = int(cells[1].strip("*"))
        elif cells[1].isdigit():
            counts.append(int(cells[1]))
    assert sum(counts) == 35
    assert total == 35


def test_success_conversion_response_header_contract(client):
    response = samples.convert(client, "inventory.png", samples.png(), "jpg", quality=82)
    assert response.status_code == 200
    assert response.mimetype == "image/jpeg"
    assert response.headers["Content-Disposition"] == "attachment; filename=inventory.jpg"
    assert json.loads(response.headers["X-Conversion-Notes"]) == []
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Permissions-Policy"] == "camera=(), microphone=(), geolocation=(), payment=()"
    assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert response.headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert "Expires" in response.headers
    assert int(response.headers["Content-Length"]) == len(response.data)


def test_exact_cap_file_is_rejected_after_multipart_overhead(client, monkeypatch):
    payload = samples.png((32, 32))
    monkeypatch.setitem(app_module.app.config, "MAX_CONTENT_LENGTH", len(payload.getvalue()))
    response = samples.convert(client, "exact-cap.png", payload, "jpg")
    assert response.status_code == 413


def test_cross_origin_rejection_does_not_consume_rate_limit(client, monkeypatch):
    monkeypatch.setattr(config, "RATE_LIMIT_REQUESTS", 1)
    rejected = client.post("/api/convert", headers={"Sec-Fetch-Site": "cross-site"}, data={"target": "jpg"})
    followup = client.post("/api/convert", data={"target": "jpg"})
    assert rejected.status_code == 403
    assert followup.status_code == 400


def test_upload_size_descriptor_is_the_current_integer_mib_contract(monkeypatch):
    monkeypatch.setattr(config, "MAX_UPLOAD_BYTES", 26_214_401)
    assert registry.describe()["max_upload_mb"] == 25

    monkeypatch.setattr(config, "MAX_UPLOAD_BYTES", 524_288)
    assert registry.describe()["max_upload_mb"] == 0


def test_ui_option_control_inventory_matches_public_options():
    template = (ROOT / "templates/index.html").read_text(encoding="utf-8")
    javascript = (ROOT / "static/app.js").read_text(encoding="utf-8")
    expected = {option.id for option in registry.OPTIONS}

    template_inputs = {_snake(match) for match in re.findall(r'<input id="opt([A-Za-z]+)"', template)}
    fields_match = re.search(r"fields:\s*\{(?P<body>.*?)\n\s*\}", javascript, re.S)
    assert fields_match is not None
    js_fields = set(re.findall(r"^\s*([a-z_]+):\s*document", fields_match.group("body"), re.M))

    assert template_inputs == expected
    assert js_fields == expected


def test_legacy_document_conversion_type_inventory():
    assert app_module.LEGACY_DOCUMENT_CONVERSIONS == {
        "html_to_pdf": "pdf",
        "excel_to_pdf": "pdf",
        "pdf_to_docx": "docx",
        "create_csv_from_excel": "csv",
        "text_to_html": "html",
    }


def test_target_spelling_normalization_inventory(client):
    for target in ("JPG", ".jpg", "..JpG"):
        response = samples.convert(client, "target-normalization.png", samples.png(), target)
        assert response.status_code == 200
        assert response.mimetype == "image/jpeg"
        assert response.headers["Content-Disposition"] == "attachment; filename=target-normalization.jpg"


def test_legacy_aliases_are_target_selectors_not_family_guards(client):
    image_route = client.post(
        "/convert",
        data={"image": (samples.text(), "note.txt"), "output_format": "html"},
        content_type="multipart/form-data",
    )
    assert image_route.status_code == 200
    assert image_route.mimetype == "text/html"

    document_route = client.post(
        "/document/convert",
        data={"file": (samples.markdown(), "note.md"), "conversion_type": "text_to_html"},
        content_type="multipart/form-data",
    )
    assert document_route.status_code == 200
    assert document_route.mimetype == "text/html"

    mismatched_document_route = client.post(
        "/document/convert",
        data={"file": (samples.text(), "note.txt"), "conversion_type": "excel_to_pdf"},
        content_type="multipart/form-data",
    )
    assert mismatched_document_route.status_code == 200
    assert mismatched_document_route.mimetype == "application/pdf"


def test_static_empty_cache_buster_uses_the_short_cache_inventory(client):
    assert client.get("/static/app.js?v=1").headers["Cache-Control"] == "public, max-age=31536000, immutable"
    assert client.get("/static/app.js?v=").headers["Cache-Control"] == "public, max-age=3600"
    assert client.get("/static/app.js").headers["Cache-Control"] == "public, max-age=3600"


def test_deployment_configuration_duplication_inventory():
    procfile = (ROOT / "Procfile").read_text(encoding="utf-8").strip()
    render = (ROOT / "render.yaml").read_text(encoding="utf-8")
    proc_command = procfile.split(" ", 1)[1]
    render_command = re.search(r"startCommand: (.*)", render).group(1).strip()
    assert render_command == proc_command

    render_env = dict(re.findall(r"- key: ([A-Z_]+)\n\s+value: \"?([^\"\n]+?)\"?\n", render))
    duplicate_defaults = {
        "MAX_UPLOAD_BYTES": "26214400",
        "MAX_OUTPUT_BYTES": "78643200",
        "CONVERSION_TIMEOUT": "90",
        "CONVERSION_MEMORY_BYTES": "268435456",
        "RATE_LIMIT_REQUESTS": "60",
    }
    assert sorted(key for key, default in duplicate_defaults.items() if render_env.get(key) == default) == [
        "CONVERSION_MEMORY_BYTES",
        "CONVERSION_TIMEOUT",
        "MAX_OUTPUT_BYTES",
        "MAX_UPLOAD_BYTES",
        "RATE_LIMIT_REQUESTS",
    ]
    assert render_env["MAX_CONCURRENT_CONVERSIONS"] == "1"
    assert render_env["TRUST_PROXY"] == "true"

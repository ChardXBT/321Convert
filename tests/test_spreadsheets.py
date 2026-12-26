import csv
import io
import json
from datetime import UTC, date, datetime, time

import pytest
from openpyxl import Workbook, load_workbook
from pypdf import PdfReader

from conversions.spreadsheets import csv_to_xlsx, format_cell, neutralize, to_csv, to_pdf
from core import config
from core.errors import ConversionError
from tests import samples


def notes_of(response):
    return json.loads(response.headers.get("X-Conversion-Notes", "[]"))


def test_xlsx_to_csv_values(client):
    response = samples.convert(client, "d.xlsx", samples.xlsx(), "csv")
    assert response.status_code == 200
    assert response.mimetype == "text/csv"
    assert response.data[:3] == b"\xef\xbb\xbf"  # BOM for Excel
    text = response.data.decode("utf-8-sig")
    assert "a,3,TRUE,2024-01-05,2024-01-05 13:30:00," in text
    assert "b,2.5,FALSE,,," in text


def test_formula_strings_neutralized(client):
    response = samples.convert(client, "f.xlsx", samples.xlsx_formulas(), "csv")
    assert response.status_code == 200
    text = response.data.decode("utf-8-sig")
    assert "'=cmd" in text
    assert "\n-5" in text or "\r\n-5" in text
    assert "'+1 (555)" in text
    assert "'@handle" in text


def test_sheet_name_selects_second_sheet(client):
    response = samples.convert(client, "two.xlsx", samples.xlsx_two_sheets(), "csv", sheet_name="Second")
    assert response.status_code == 200
    assert b"two" in response.data and b"one" not in response.data


def test_default_csv_sheet_is_first_not_active(client):
    # Documented default is the first sheet; the tab that happened to be
    # selected when the file was saved must not change the result.
    response = samples.convert(client, "a.xlsx", samples.xlsx_active_second_sheet(), "csv")
    assert response.status_code == 200
    assert response.data.decode("utf-8-sig").strip() == "one"


def test_chart_sheet_first_still_converts_to_csv(client):
    # Used to crash with AttributeError (Chartsheet has no iter_rows) and a
    # generic "could not be converted" 422 for a perfectly valid workbook.
    response = samples.convert(client, "c.xlsx", samples.xlsx_chart_sheet_first(), "csv")
    assert response.status_code == 200
    assert response.data.decode("utf-8-sig").split() == ["k", "one", "2"]


def test_chart_sheet_by_name_is_a_clear_422(client):
    for target in ("csv", "pdf"):
        response = samples.convert(
            client, "c.xlsx", samples.xlsx_chart_sheet_first(), target, sheet_name="Chart"
        )
        assert response.status_code == 422, target
        assert "chart sheet" in response.json["error"]


def test_chart_sheet_skipped_in_pdf(client):
    response = samples.convert(client, "c.xlsx", samples.xlsx_chart_sheet_first(), "pdf")
    assert response.status_code == 200
    text = "".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(response.data)).pages)
    assert "Data" in text and "one" in text


def test_missing_sheet_name_422(client):
    response = samples.convert(client, "two.xlsx", samples.xlsx_two_sheets(), "csv", sheet_name="Nope")
    assert response.status_code == 422
    assert "Nope" in response.data.decode()


def test_empty_sheet_422(client):
    response = samples.convert(client, "e.xlsx", samples.xlsx_empty_sheet(), "csv")
    assert response.status_code == 422


def test_trailing_empty_rows_cols_dropped(client):
    response = samples.convert(client, "d.xlsx", samples.xlsx(), "csv")
    lines = [line for line in response.data.decode("utf-8-sig").splitlines() if line]
    assert len(lines) == 3  # header + 2 data rows, no blank tail


def test_cell_cap(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_SPREADSHEET_CELLS", 10)
    response = samples.convert(client, "d.xlsx", samples.xlsx(), "csv")
    assert response.status_code == 422
    assert b"too many cells" in response.data


def test_xlsx_to_pdf_all_sheets(client):
    response = samples.convert(client, "two.xlsx", samples.xlsx_two_sheets(), "pdf")
    assert response.status_code == 200
    text = "".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(response.data)).pages)
    assert "First" in text and "Second" in text
    assert "one" in text and "two" in text


def test_xlsx_to_pdf_named_sheet(client):
    response = samples.convert(client, "two.xlsx", samples.xlsx_two_sheets(), "pdf", sheet_name="Second")
    assert response.status_code == 200
    text = "".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(response.data)).pages)
    assert "Second" in text and "First" not in text


def test_xlsx_to_pdf_row_cap(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_PDF_TABLE_ROWS", 1)
    response = samples.convert(client, "d.xlsx", samples.xlsx(), "pdf")
    assert response.status_code == 200
    assert any("first 1 rows" in note for note in notes_of(response))


def test_csv_to_xlsx_sniffs_delimiters(client):
    for delim in (",", ";"):
        response = samples.convert(client, "in.csv", samples.csv_text(delim), "xlsx")
        assert response.status_code == 200, delim
        book = load_workbook(io.BytesIO(response.data))
        sheet = book.active
        assert sheet["A1"].value == "a" and sheet["B1"].value == "b"


def test_csv_to_xlsx_types_and_formula_safety(client):
    response = samples.convert(client, "in.csv", samples.csv_text(","), "xlsx")
    assert response.status_code == 200
    sheet = load_workbook(io.BytesIO(response.data)).active
    assert sheet["A2"].value == 1 and isinstance(sheet["A2"].value, int)
    assert sheet["B2"].value == 2.5 and isinstance(sheet["B2"].value, float)
    formula_cell = sheet["B3"]
    assert formula_cell.value == "=1+1" and formula_cell.data_type == "s"


def test_csv_to_xlsx_keeps_codes_and_long_numbers_exact(client):
    # These used to become 501, 1.2345678901234568e+18, ... : leading zeros
    # dropped and digits beyond Excel's 15 rounded away.
    data = io.BytesIO(
        b"zip,id,card,neg,small,exact,zero,frac,trail\r\n"
        b"00501,1234567890123456789,4111111111111111,-0042,0.5,123456789012345,0,1.25,2.500\r\n"
    )
    response = samples.convert(client, "n.csv", data, "xlsx")
    assert response.status_code == 200
    row = [cell.value for cell in load_workbook(io.BytesIO(response.data)).active[2]]
    assert row[:4] == ["00501", "1234567890123456789", "4111111111111111", "-0042"]
    assert row[4:] == [0.5, 123456789012345, 0, 1.25, 2.5]
    assert isinstance(row[5], int) and isinstance(row[8], float)


def test_csv_quoted_newline_survives(client):
    data = io.BytesIO(b'a,b\r\n"line1\nline2",2\r\n')
    response = samples.convert(client, "in.csv", data, "xlsx")
    assert response.status_code == 200
    sheet = load_workbook(io.BytesIO(response.data)).active
    assert sheet["A2"].value == "line1\nline2"


def test_csv_cp1252_decodes(client):
    data = io.BytesIO("café;x".encode("cp1252"))
    response = samples.convert(client, "e.csv", data, "xlsx")
    assert response.status_code == 200
    sheet = load_workbook(io.BytesIO(response.data)).active
    assert sheet["A1"].value == "café"


def test_binary_csv_rejected(client):
    response = samples.convert(client, "b.csv", samples.binary_as_txt(), "xlsx")
    assert response.status_code == 400
    assert b"text file" in response.data


def write_xlsx(path, sheet_rows):
    workbook = Workbook()
    first = True
    for title, rows in sheet_rows.items():
        sheet = workbook.active if first else workbook.create_sheet()
        first = False
        sheet.title = title
        for row in rows:
            sheet.append(row)
    workbook.save(path)


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.reader(handle))


def capture_pdf_render(monkeypatch):
    from conversions import pdf_render

    calls = []

    def fake_render(body_html, output_path, **kwargs):
        output_path.write_bytes(b"%PDF-fake")
        calls.append((body_html, kwargs))

    monkeypatch.setattr(pdf_render, "render_pdf", fake_render)
    return calls


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ""),
        (True, "TRUE"),
        (False, "FALSE"),
        (0, "0"),
        (-7, "-7"),
        (10**30, str(10**30)),
        (2.0, "2"),
        (-2.5, "-2.5"),
        (1e15, "1000000000000000.0"),
        (-1e20, "-1e+20"),
        (date(2024, 2, 29), "2024-02-29"),
        (datetime(2024, 2, 29), "2024-02-29"),
        (datetime(2024, 2, 29, 1, 2, 3, 4), "2024-02-29 01:02:03.000004"),
        (
            datetime(2024, 2, 29, 1, 2, 3, tzinfo=UTC),
            "2024-02-29 01:02:03+00:00",
        ),
        (time(1, 2, 3), "01:02:03"),
        (time(1, 2, 3, 123000), "01:02:03.123000"),
        ("unicode café Ω", "unicode café Ω"),
    ],
)
def test_format_cell_values(value, expected):
    assert format_cell(value) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", ""),
        ("plain text", "plain text"),
        ("unicode café Ω", "unicode café Ω"),
        ("0", "0"),
        ("-0", "-0"),
        ("+2.5", "+2.5"),
        ("-1,5", "-1,5"),
        ("-1e-05", "-1e-05"),
        ("-1e+20", "-1e+20"),
        ("+2.5E-3", "+2.5E-3"),
        ("=1+1", "'=1+1"),
        ("+1 (555)", "'+1 (555)"),
        ("-1+1", "'-1+1"),
        ("@handle", "'@handle"),
        ("\t1", "'\t1"),
        ("\r1", "'\r1"),
    ],
)
def test_neutralize_formula_prefixes_and_numeric_text(text, expected):
    assert neutralize(text) == expected


def test_to_csv_preserves_unicode_duplicates_and_scientific_negatives(tmp_path):
    input_path = tmp_path / "in.xlsx"
    output_path = tmp_path / "out.csv"
    write_xlsx(
        input_path,
        {
            "Data": [
                ["name", "value", "note", None],
                ["tiny", -1e-5, "café Ω <tag>", None],
                ["huge", -1e20, "same", None],
                ["huge", -1e20, "same", None],
                [None, None, None, None],
            ]
        },
    )

    result = to_csv(input_path, output_path, {})

    assert result.path == str(output_path)
    assert result.extension == "csv"
    assert result.notes == []
    assert output_path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert read_csv(output_path) == [
        ["name", "value", "note"],
        ["tiny", "-1e-05", "café Ω <tag>"],
        ["huge", "-1e+20", "same"],
        ["huge", "-1e+20", "same"],
    ]


def test_to_csv_cell_cap_boundary(tmp_path, monkeypatch):
    input_path = tmp_path / "in.xlsx"
    write_xlsx(input_path, {"Data": [["a", "b"], ["1", "2"]]})

    monkeypatch.setattr(config, "MAX_SPREADSHEET_CELLS", 4)
    to_csv(input_path, tmp_path / "exact.csv", {})
    assert read_csv(tmp_path / "exact.csv") == [["a", "b"], ["1", "2"]]

    monkeypatch.setattr(config, "MAX_SPREADSHEET_CELLS", 3)
    with pytest.raises(ConversionError, match="too many cells"):
        to_csv(input_path, tmp_path / "over.csv", {})


def test_to_csv_missing_sheet_error(tmp_path):
    input_path = tmp_path / "in.xlsx"
    write_xlsx(input_path, {"Data": [["a"]]})

    with pytest.raises(ConversionError, match="no sheet named"):
        to_csv(input_path, tmp_path / "out.csv", {"sheet_name": "Missing"})


def test_to_csv_empty_sheet_error(tmp_path):
    input_path = tmp_path / "in.xlsx"
    write_xlsx(input_path, {"Data": [[None]]})

    with pytest.raises(ConversionError, match="sheet is empty"):
        to_csv(input_path, tmp_path / "out.csv", {})


def test_to_csv_damaged_workbook_error(tmp_path):
    input_path = tmp_path / "in.xlsx"
    input_path.write_bytes(b"not a workbook")

    with pytest.raises(ConversionError, match="could not be read"):
        to_csv(input_path, tmp_path / "out.csv", {})


def test_to_pdf_escapes_cells_and_sheet_titles(tmp_path, monkeypatch):
    calls = capture_pdf_render(monkeypatch)
    input_path = tmp_path / "in.xlsx"
    output_path = tmp_path / "out.pdf"
    write_xlsx(
        input_path,
        {'<Script "x"> & Ω': [["value"], ["<script>alert(1)</script>"], ["café Ω"]]},
    )

    result = to_pdf(input_path, output_path, {"_stem": "input<title>"})

    assert result.path == str(output_path)
    assert result.extension == "pdf"
    assert result.notes == []
    assert len(calls) == 1
    body, kwargs = calls[0]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script>" not in body
    assert "&lt;Script" in body
    assert "&amp; Ω" in body
    assert "café Ω" in body
    assert kwargs["title"] == "input<title>"


@pytest.mark.parametrize(
    ("columns", "landscape", "font_size"),
    [
        (6, False, "9.5pt"),
        (7, True, "9.5pt"),
        (8, True, "9.5pt"),
        (9, True, "8pt"),
    ],
)
def test_to_pdf_layout_thresholds(tmp_path, monkeypatch, columns, landscape, font_size):
    calls = capture_pdf_render(monkeypatch)
    input_path = tmp_path / "in.xlsx"
    write_xlsx(input_path, {"Data": [list(range(columns))]})

    to_pdf(input_path, tmp_path / "out.pdf", {})

    assert len(calls) == 1
    _body, kwargs = calls[0]
    assert kwargs["landscape"] is landscape
    assert f"font-size: {font_size}" in kwargs["extra_css"]


def test_to_pdf_row_cap_boundary(tmp_path, monkeypatch):
    calls = capture_pdf_render(monkeypatch)
    input_path = tmp_path / "in.xlsx"
    write_xlsx(input_path, {"Data": [["h"], ["one"], ["two"]]})

    monkeypatch.setattr(config, "MAX_PDF_TABLE_ROWS", 3)
    exact = to_pdf(input_path, tmp_path / "exact.pdf", {})
    assert exact.notes == []
    assert calls[-1][0].count("<tr>") == 3

    monkeypatch.setattr(config, "MAX_PDF_TABLE_ROWS", 2)
    over = to_pdf(input_path, tmp_path / "over.pdf", {})
    assert any("first 2 rows" in note for note in over.notes)
    assert calls[-1][0].count("<tr>") == 2
    assert "two" not in calls[-1][0]


def test_to_pdf_empty_workbook_error(tmp_path, monkeypatch):
    capture_pdf_render(monkeypatch)
    input_path = tmp_path / "in.xlsx"
    write_xlsx(input_path, {"Data": [[None]]})

    with pytest.raises(ConversionError, match="workbook is empty"):
        to_pdf(input_path, tmp_path / "out.pdf", {})


@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
def test_csv_to_xlsx_delimiters(tmp_path, delimiter):
    input_path = tmp_path / "in.csv"
    output_path = tmp_path / "out.xlsx"
    input_path.write_text(f"a{delimiter}b\n1{delimiter}2\n", encoding="utf-8")

    result = csv_to_xlsx(input_path, output_path, {})

    assert result.path == str(output_path)
    assert result.extension == "xlsx"
    sheet = load_workbook(output_path).active
    assert [cell.value for cell in sheet[1]] == ["a", "b"]
    assert [cell.value for cell in sheet[2]] == [1, 2]


def test_csv_to_xlsx_edge_values_and_duplicates(tmp_path):
    input_path = tmp_path / "in.csv"
    output_path = tmp_path / "out.xlsx"
    input_path.write_text(
        "label,number,unicode\n007,0,café Ω\n007,0,café Ω\nid,1234567890123456789,你好\nnegative,-2.5,−\n",
        encoding="utf-8",
    )

    csv_to_xlsx(input_path, output_path, {})

    rows = list(load_workbook(output_path).active.values)
    assert rows[0] == ("label", "number", "unicode")
    assert rows[1] == rows[2] == ("007", 0, "café Ω")
    assert rows[3] == ("id", "1234567890123456789", "你好")
    assert rows[4] == ("negative", -2.5, "−")


def test_csv_to_xlsx_cell_cap_boundary(tmp_path, monkeypatch):
    input_path = tmp_path / "in.csv"
    input_path.write_text("a,b\n1,2\n", encoding="utf-8")

    monkeypatch.setattr(config, "MAX_SPREADSHEET_CELLS", 4)
    csv_to_xlsx(input_path, tmp_path / "exact.xlsx", {})
    assert load_workbook(tmp_path / "exact.xlsx").active.max_row == 2

    monkeypatch.setattr(config, "MAX_SPREADSHEET_CELLS", 3)
    with pytest.raises(ConversionError, match="too many cells"):
        csv_to_xlsx(input_path, tmp_path / "over.xlsx", {})


def test_csv_to_xlsx_oversize_field_is_a_conversion_error(tmp_path):
    input_path = tmp_path / "in.csv"
    input_path.write_text("h\n" + "x" * (csv.field_size_limit() + 1), encoding="utf-8")

    with pytest.raises(ConversionError, match="could not be read"):
        csv_to_xlsx(input_path, tmp_path / "out.xlsx", {})


def test_csv_to_xlsx_scientific_notation_numbers(tmp_path):
    input_path = tmp_path / "in.csv"
    output_path = tmp_path / "out.xlsx"
    input_path.write_text(
        "value\n1e3\n-1e-05\n+2.5E-3\n0e0\n",
        encoding="utf-8",
    )

    csv_to_xlsx(input_path, output_path, {})

    cells = [row[0] for row in load_workbook(output_path).active.iter_rows(min_row=2, max_col=1)]
    assert [cell.value for cell in cells] == [1000.0, -1e-05, 0.0025, 0.0]
    assert all(cell.data_type == "n" for cell in cells)


def test_csv_to_xlsx_scientific_notation_precision_and_range_stay_text(tmp_path):
    input_path = tmp_path / "in.csv"
    output_path = tmp_path / "out.xlsx"
    input_path.write_text(
        "value\n1234567890123456e0\n1e309\n1e-324\n00e2\n",
        encoding="utf-8",
    )

    csv_to_xlsx(input_path, output_path, {})

    rows = list(load_workbook(output_path).active.iter_rows(min_row=2, max_col=1, values_only=True))
    assert [row[0] for row in rows] == [
        "1234567890123456e0",
        "1e309",
        "1e-324",
        "00e2",
    ]


@pytest.mark.parametrize("text", ["", "\n\n", ",,\n,,\n"])
def test_csv_to_xlsx_empty_input_is_a_conversion_error(tmp_path, text):
    input_path = tmp_path / "in.csv"
    input_path.write_text(text, encoding="utf-8")

    with pytest.raises(ConversionError, match="CSV file is empty"):
        csv_to_xlsx(input_path, tmp_path / "out.xlsx", {})


def test_csv_to_xlsx_illegal_character_is_a_conversion_error(tmp_path):
    input_path = tmp_path / "in.csv"
    input_path.write_text("value\nbad\x00text\n", encoding="utf-8")

    with pytest.raises(ConversionError, match="characters Excel does not support"):
        csv_to_xlsx(input_path, tmp_path / "out.xlsx", {})


def test_csv_to_xlsx_excel_cell_length_boundary(tmp_path):
    input_path = tmp_path / "in.csv"
    input_path.write_text("value\n" + "x" * 32767 + "\n", encoding="utf-8")
    exact_output = tmp_path / "exact.xlsx"

    csv_to_xlsx(input_path, exact_output, {})

    assert load_workbook(exact_output).active["A2"].value == "x" * 32767

    input_path.write_text("value\n" + "x" * 32768 + "\n", encoding="utf-8")
    with pytest.raises(ConversionError, match="32,767"):
        csv_to_xlsx(input_path, tmp_path / "over.xlsx", {})


def test_csv_to_xlsx_excel_cell_length_boundary_utf16(tmp_path):
    exact_utf16 = "\U0001f600" * 16383 + "a"  # 32,767 UTF-16 code units (16,384 code points)
    assert len(exact_utf16.encode("utf-16-le")) // 2 == 32767
    input_path = tmp_path / "exact_utf16.csv"
    input_path.write_text("value\n" + exact_utf16 + "\n", encoding="utf-8")
    exact_output = tmp_path / "exact_utf16.xlsx"

    csv_to_xlsx(input_path, exact_output, {})

    assert load_workbook(exact_output).active["A2"].value == exact_utf16

    over_utf16 = "\U0001f600" * 16384  # 32,768 UTF-16 code units (16,384 code points)
    assert len(over_utf16.encode("utf-16-le")) // 2 == 32768
    input_path.write_text("value\n" + over_utf16 + "\n", encoding="utf-8")
    with pytest.raises(ConversionError, match="32,767"):
        csv_to_xlsx(input_path, tmp_path / "over_utf16.xlsx", {})

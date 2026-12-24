"""Spreadsheet conversions: xlsx -> csv/pdf, csv -> xlsx (openpyxl)."""

import csv
import html
import io
import math
import re
from datetime import date, datetime, time
from pathlib import Path

from core import config
from core.errors import ConversionError
from core.runner import ConversionResult
from core.uploads import read_text

_NUMERIC_VALUE = re.compile(r"^[-+]?\d+([.,]\d+)?([eE][-+]?\d+)?$")
_INT_VALUE = re.compile(r"^[-+]?\d+$")
_FLOAT_VALUE = re.compile(r"^[-+]?(\d*\.\d+|\d+\.\d*)$")
_SCIENTIFIC_VALUE = re.compile(r"^[-+]?(?:\d+(?:\.\d*)?|\.\d+)[eE][-+]?\d+$")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_EXCEL_DIGITS = 15  # Excel keeps 15 significant digits of any number
_EXCEL_CELL_CHARS = 32767  # Excel's hard maximum characters in one cell


def format_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return repr(value)
    if isinstance(value, datetime):
        if value.time() == time(0, 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.isoformat()
    return str(value)


def neutralize(text: str) -> str:
    """Defuse spreadsheet-formula payloads for CSV export."""
    if text.startswith(_FORMULA_PREFIXES) and not _NUMERIC_VALUE.match(text):
        return "'" + text
    return text


def _workbook(path: Path):
    from openpyxl import load_workbook

    try:
        return load_workbook(path, read_only=True, data_only=True, keep_links=False)
    except Exception as exc:
        raise ConversionError("The workbook could not be read. It may be damaged.") from exc


def _sheet(workbook, name):
    """The named worksheet, or the first worksheet when no name is given.

    Only worksheets hold cells: chart sheets are skipped, so a workbook saved
    with a chart tab active (or first) still converts. ``workbook.active`` is
    deliberately not used — it can be a chart sheet, and the documented
    default is the first sheet, not whichever tab was last selected.
    """
    worksheets = workbook.worksheets
    if name:
        for worksheet in worksheets:
            if worksheet.title == name:
                return worksheet
        if name in workbook.sheetnames:
            raise ConversionError(f"“{name[:100]}” is a chart sheet and has no cells to convert.")
        raise ConversionError(f"The workbook has no sheet named “{name[:100]}”.")
    if not worksheets:
        raise ConversionError("The workbook has no worksheets.")
    return worksheets[0]


def _iter_sheet(worksheet):
    """All rows as formatted strings, trimmed of trailing empty rows/cols."""
    cells = 0
    rows = []
    width = 0
    for row in worksheet.iter_rows(values_only=True):
        cells += len(row)
        if cells > config.MAX_SPREADSHEET_CELLS:
            raise ConversionError("The spreadsheet contains too many cells.")
        formatted = [format_cell(value) for value in row]
        rows.append(formatted)
        for index, value in enumerate(formatted):
            if value != "":
                width = max(width, index + 1)
    while rows and all(value == "" for value in rows[-1]):
        rows.pop()
    return [[value for value in row[:width]] for row in rows]


def to_csv(input_path: Path, output_path: Path, options: dict) -> ConversionResult:
    workbook = _workbook(input_path)
    try:
        worksheet = _sheet(workbook, options.get("sheet_name"))
        rows = _iter_sheet(worksheet)
    finally:
        workbook.close()
    if not rows:
        raise ConversionError("The selected sheet is empty.")
    with output_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        for row in rows:
            writer.writerow([neutralize(value) for value in row])
    return ConversionResult(str(output_path), "csv", [])


def to_pdf(input_path: Path, output_path: Path, options: dict) -> ConversionResult:
    from conversions import pdf_render

    workbook = _workbook(input_path)
    notes = []
    parts = []
    max_columns = 0
    try:
        if options.get("sheet_name"):
            worksheets = [_sheet(workbook, options["sheet_name"])]
        else:
            worksheets = list(workbook.worksheets)
        for worksheet in worksheets:
            rows = _iter_sheet(worksheet)
            if not rows:
                continue
            max_columns = max(max_columns, max(len(row) for row in rows))
            if len(rows) > config.MAX_PDF_TABLE_ROWS:
                notes.append(
                    f"Only the first {config.MAX_PDF_TABLE_ROWS} rows of “{worksheet.title}” were included."
                )
                rows = rows[: config.MAX_PDF_TABLE_ROWS]
            parts.append(_sheet_html(worksheet.title, rows))
    finally:
        workbook.close()
    if not parts:
        raise ConversionError("The workbook is empty.")

    font_size = "8pt" if max_columns > 8 else "9.5pt"
    extra_css = f"table {{ font-size: {font_size}; }}"
    pdf_render.render_pdf(
        "<pdf:nextpage/>".join(parts),
        output_path,
        title=options.get("_stem", ""),
        landscape=max_columns > 6,
        extra_css=extra_css,
    )
    return ConversionResult(str(output_path), "pdf", notes)


def _sheet_html(title: str, rows: list[list[str]]) -> str:
    head = "".join(f"<th>{html.escape(value)}</th>" for value in rows[0])
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(value)}</td>" for value in row) + "</tr>" for row in rows[1:]
    )
    return (
        f"<h2>{html.escape(title)}</h2>"
        f'<table repeat="1"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'
    )


def _csv_value(text: str):
    """(value, is_text): a number only when converting it loses nothing.

    Codes with leading zeros (ZIP codes, phone numbers, "007") and values with
    more significant digits than Excel keeps (15: card, account and ID
    numbers) stay literal text; storing them as numbers silently changed them.
    """
    is_int = bool(_INT_VALUE.match(text))
    is_scientific = bool(_SCIENTIFIC_VALUE.match(text))
    if not is_int and not _FLOAT_VALUE.match(text) and not is_scientific:
        return text, True
    unsigned = text.lstrip("+-")
    mantissa = re.split(r"[eE]", unsigned, maxsplit=1)[0] if is_scientific else unsigned
    whole, _, fraction = mantissa.partition(".")
    if len(whole) > 1 and whole.startswith("0"):
        return text, True
    significant = (whole + fraction.rstrip("0")).lstrip("0")
    if len(significant) > _EXCEL_DIGITS:
        return text, True
    if is_int:
        return int(text), False
    number = float(text)
    if not math.isfinite(number) or (number == 0 and significant):
        return text, True
    return number, False


def _close_write_only(workbook, worksheet) -> None:
    try:
        worksheet.close()
    finally:
        workbook.close()


def csv_to_xlsx(input_path: Path, output_path: Path, options: dict) -> ConversionResult:
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.utils.exceptions import IllegalCharacterError

    text = read_text(input_path)
    try:
        dialect = csv.Sniffer().sniff(text[: 64 * 1024], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel

    workbook = Workbook(write_only=True)
    worksheet = workbook.create_sheet(title="Sheet1")
    cells = 0
    has_value = False
    try:
        for row in csv.reader(io.StringIO(text), dialect):
            cells += len(row)
            if cells > config.MAX_SPREADSHEET_CELLS:
                _close_write_only(workbook, worksheet)
                raise ConversionError("The spreadsheet contains too many cells.")
            has_value = has_value or any(raw != "" for raw in row)
            out = []
            for raw in row:
                if len(raw.encode("utf-16-le")) // 2 > _EXCEL_CELL_CHARS:
                    _close_write_only(workbook, worksheet)
                    raise ConversionError(
                        "The CSV file contains a cell longer than Excel's 32,767 character limit."
                    )
                value, is_text = _csv_value(raw)
                if is_text:
                    # Store literal text even when it starts with "=" so a
                    # formula-looking CSV field cannot execute in Excel. openpyxl
                    # infers "f" for "=..." on assignment; the data_type override
                    # written afterwards is what round-trips as a string.
                    cell = WriteOnlyCell(worksheet, value=str(value))
                    cell.data_type = "s"
                    out.append(cell)
                else:
                    out.append(value)
            worksheet.append(out)
    except csv.Error as exc:
        _close_write_only(workbook, worksheet)
        raise ConversionError(
            "The CSV file could not be read. It may be damaged or contain an oversized field."
        ) from exc
    except IllegalCharacterError as exc:
        _close_write_only(workbook, worksheet)
        raise ConversionError("The CSV file contains characters Excel does not support.") from exc
    if not has_value:
        _close_write_only(workbook, worksheet)
        raise ConversionError("The CSV file is empty.")
    workbook.save(str(output_path))
    return ConversionResult(str(output_path), "xlsx", [])

"""Regenerate the per-converter lazy-load measurement table offline.

Run from the repository root with ``python scripts/measure_lazy_load.py``. The
command uses only local fixture bytes built by ``tests.samples`` and fresh local
Python processes. It does not download anything or use accounts; the pinned OCR
models must already have been prepared by the ordinary development setup.
"""

import argparse
import hashlib
import io
import json
import platform
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conversions  # noqa: E402 -- the repo root is added above for direct script execution
from core import registry  # noqa: E402
from tests import samples  # noqa: E402

GENERATED_START = "<!-- lazy-load-measurements:start -->"
GENERATED_END = "<!-- lazy-load-measurements:end -->"
UPDATE_COMMAND = "python scripts/measure_lazy_load.py --update-doc docs/dependency-budget.md"
MIB = 1024 * 1024


class MeasurementPrerequisiteError(RuntimeError):
    """The local offline measurement environment is incomplete."""


@dataclass(frozen=True)
class Fixture:
    filename: str
    builder: Callable[[], io.BytesIO]
    source: str


FIXTURES = {
    "image": Fixture("tiny.png", samples.png, "tests.samples.png()"),
    "scan-image": Fixture("scan.png", samples.scanned_png, "tests.samples.scanned_png()"),
    "pdf": Fixture(
        "simple.pdf",
        lambda: samples.pdf_text(["first page text"]),
        'tests.samples.pdf_text(["first page text"])',
    ),
    "scan-pdf": Fixture("scan.pdf", samples.scanned_pdf, "tests.samples.scanned_pdf()"),
    "spreadsheet": Fixture("simple.xlsx", samples.xlsx, "tests.samples.xlsx()"),
    "csv": Fixture("simple.csv", samples.csv_text, "tests.samples.csv_text()"),
    "docx": Fixture("simple.docx", samples.docx, "tests.samples.docx()"),
    "html": Fixture("simple.html", samples.html, "tests.samples.html()"),
    "text": Fixture("simple.txt", samples.text, "tests.samples.text()"),
    "markdown": Fixture("simple.md", samples.markdown, "tests.samples.markdown()"),
}

FIXTURE_BY_FAMILY = {
    "image": "image",
    "pdf": "pdf",
    "spreadsheet": "spreadsheet",
    "csv": "csv",
    "docx": "docx",
    "html": "html",
    "text": "text",
    "markdown": "markdown",
}
FIXTURE_BY_PAIR = {
    ("image", "txt"): "scan-image",
}
SCANNED_PDF_TARGETS = {"txt", "docx"}


@dataclass(frozen=True)
class MeasurementCase:
    family: str
    target: str
    fixture_key: str
    supplementary: bool = False

    @property
    def key(self) -> str:
        suffix = "@scan-pdf" if self.supplementary else ""
        return f"{self.family}->{self.target}{suffix}"


def measurement_cases() -> list[MeasurementCase]:
    """Every public converter pair, plus scanned-PDF OCR fallback variants."""
    cases = []
    for family in registry.FAMILIES:
        for target in family.outputs:
            pair = (family.id, target)
            if pair not in conversions.CONVERTERS:
                raise KeyError(f"registry output {pair} has no converter")
            fixture_key = FIXTURE_BY_PAIR.get(pair, FIXTURE_BY_FAMILY[family.id])
            cases.append(MeasurementCase(family.id, target, fixture_key))
            if family.id == "pdf" and target in SCANNED_PDF_TARGETS:
                cases.append(MeasurementCase(family.id, target, "scan-pdf", supplementary=True))
    return cases


def write_fixtures(directory: Path) -> dict[str, dict]:
    """Materialize every pinned fixture and return byte/identity metadata."""
    directory.mkdir(parents=True, exist_ok=True)
    written = {}
    for key, fixture in FIXTURES.items():
        data = fixture.builder().read()
        path = directory / fixture.filename
        path.write_bytes(data)
        written[key] = {
            "path": path,
            "filename": fixture.filename,
            "source": fixture.source,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    return written


def run_measurement(case: MeasurementCase, input_path: Path, timeout: int = 180) -> dict:
    """Run one fresh-interpreter probe and annotate its JSON with the case."""
    try:
        result = subprocess.run(  # noqa: S603 -- fixed interpreter and repo-local probe module
            [
                sys.executable,
                "-m",
                "tests.dependency_probe",
                "measure",
                case.family,
                case.target,
                str(input_path),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{case.key} probe timed out after {timeout} seconds") from exc
    if result.returncode != 0:
        raise RuntimeError(f"{case.key} probe exited {result.returncode}: {result.stderr.strip()}")
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if len(lines) != 1:
        raise RuntimeError(f"{case.key} probe emitted {len(lines)} stdout lines instead of one JSON object")
    try:
        row = json.loads(lines[0])
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{case.key} probe emitted invalid JSON: {lines[0][:200]}") from exc
    row.update(case=case.key, fixture_key=case.fixture_key, supplementary=case.supplementary)
    if result.stderr:
        row["stderr"] = result.stderr[-1000:]
    return row


def ocr_model_error() -> str | None:
    """Return a setup error when the pinned local OCR models are unavailable."""
    from conversions.ocr_models import MODELS, model_directory

    try:
        directory = model_directory()
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    for section, (relative, digest) in MODELS.items():
        path = directory / Path(relative).name
        if not path.is_file():
            return f"{section} OCR model is missing: {path}"
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                return f"{section} OCR model checksum does not match the pinned SHA-256: {path}"
    return None


def package_versions() -> dict[str, str]:
    names = (
        "pillow",
        "pillow-heif",
        "pypdf",
        "pypdfium2",
        "openpyxl",
        "python-docx",
        "xhtml2pdf",
        "nh3",
        "Markdown",
        "rapidocr",
        "onnxruntime",
        "opencv-python-headless",
        "numpy",
    )
    versions = {}
    for name in names:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
    return versions


def collect_environment() -> dict:
    return {
        "python_implementation": platform.python_implementation(),
        "python_version": platform.python_version(),
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "packages": package_versions(),
    }


def generate_report() -> dict:
    """Materialize fixtures, measure all cases in fresh processes and return a report."""
    model_error = ocr_model_error()
    if model_error:
        raise MeasurementPrerequisiteError(model_error)

    started = time.perf_counter()
    cases = measurement_cases()
    with tempfile.TemporaryDirectory(prefix="321convert-lazy-fixtures-") as temporary:
        fixtures = write_fixtures(Path(temporary))
        rows = [run_measurement(case, fixtures[case.fixture_key]["path"]) for case in cases]
    runtime = time.perf_counter() - started

    fixture_metadata = {
        key: {field: value for field, value in fixture.items() if field != "path"}
        for key, fixture in fixtures.items()
    }
    return {
        "schema": 1,
        "command": UPDATE_COMMAND,
        "runtime_seconds": round(runtime, 3),
        "environment": collect_environment(),
        "fixtures": fixture_metadata,
        "cases": rows,
        "measurement_protocol": (
            "Fresh Python process per row: import `conversions`; snapshot `sys.modules` and Linux "
            "`VmRSS`; run one pinned fixture through `core.runner._run_inline` with "
            "production-default options; snapshot again. Converter milliseconds exclude process "
            "startup and fixture generation and include first-use lazy imports. Values are "
            "single-run measurements, not budgets. Reference runtime includes fixture generation "
            "and child measurements, but not script interpreter startup or OCR model verification. "
            "The Markdown table shows curated backend roots; the JSON report retains every "
            "third-party root."
        ),
    }


def _cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _roots(values: list[str]) -> str:
    return ", ".join(values) if values else "none"


def _rss_delta(row: dict) -> str:
    if not row["before"]["rss_bytes"] or not row["after"]["rss_bytes"]:
        return "n/a"
    return f"{row['rss_delta_bytes'] / MIB:+.1f}"


def render_markdown(report: dict) -> str:
    """Render the generated, self-describing Markdown measurement section."""
    environment = report["environment"]
    packages = environment["packages"]
    package_note = ", ".join(
        f"{name} {packages[name]}" for name in ("pillow", "rapidocr", "onnxruntime") if name in packages
    )
    lines = [
        f"Regenerate this section offline from the repository root with `{report['command']}`.",
        "",
        (
            f"Reference run: {report['runtime_seconds']:.1f} s, "
            f"{environment['python_implementation']} {environment['python_version']} on "
            f"{environment['system']} {environment['machine']} ({package_note})."
        ),
        "",
        report["measurement_protocol"],
        "",
        "| conversion | fixture | eager third-party roots before | modules before → after (added) | "
        "watched backend roots added | Δ RSS MiB | converter ms |",
        "| --- | --- | --- | ---: | --- | ---: | ---: |",
    ]
    fixtures = report["fixtures"]
    for row in report["cases"]:
        conversion = f"{row['family']} → {row['target']}"
        if row["supplementary"]:
            conversion += " (scanned input)"
        if row["outcome"] != "success":
            conversion += f" — {row['outcome']}"
        modules = (
            f"{row['before']['module_count']} → {row['after']['module_count']} (+{row['modules_added']})"
        )
        lines.append(
            "| "
            + " | ".join(
                _cell(value)
                for value in (
                    conversion,
                    fixtures[row["fixture_key"]]["filename"],
                    _roots(row["before"]["third_party_roots"]),
                    modules,
                    _roots(row["watched_added"]),
                    _rss_delta(row),
                    f"{row['elapsed_ms']:.0f}",
                )
            )
            + " |"
        )

    lines.extend(
        [
            "",
            "Fixture identities (full hashes are in the JSON output):",
            "",
            "| fixture key | file | builder | bytes | SHA-256 (first 16 hex) |",
            "| --- | --- | --- | ---: | --- |",
        ]
    )
    for key, fixture in fixtures.items():
        lines.append(
            f"| {_cell(key)} | {_cell(fixture['filename'])} | {_cell(fixture['source'])} | "
            f"{fixture['bytes']} | `{fixture['sha256'][:16]}` |"
        )
    return "\n".join(lines)


def replace_generated_section(document: str, section: str) -> str:
    """Replace the content between the generated-section markers."""
    start = document.find(GENERATED_START)
    end = document.find(GENERATED_END)
    if start < 0 or end < 0 or end < start:
        raise ValueError(f"generated-section markers not found: {GENERATED_START} / {GENERATED_END}")
    insertion = start + len(GENERATED_START)
    return document[:insertion] + "\n" + section.strip() + "\n" + document[end:]


def update_doc(path: Path, section: str) -> None:
    document = path.read_text(encoding="utf-8")
    path.write_text(replace_generated_section(document, section), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit the complete machine-readable report")
    destination = parser.add_mutually_exclusive_group()
    destination.add_argument("--output", type=Path, help="write the report to this file instead of stdout")
    destination.add_argument(
        "--update-doc", type=Path, help="replace the marked section in this Markdown file"
    )
    args = parser.parse_args(argv)
    if args.json and args.update_doc:
        parser.error("--json cannot be combined with --update-doc")

    try:
        report = generate_report()
    except MeasurementPrerequisiteError as exc:
        print(
            "lazy-load measurement prerequisites are not complete: "
            f"{exc}\nPrepare the pinned OCR models once with `python -m conversions.ocr_models`; "
            "the measurement itself never downloads them.",
            file=sys.stderr,
        )
        return 2
    except RuntimeError as exc:
        print(f"lazy-load measurement could not complete: {exc}", file=sys.stderr)
        return 2

    rendered = json.dumps(report, indent=2, sort_keys=True) if args.json else render_markdown(report)
    failures = [row["case"] for row in report["cases"] if row["outcome"] != "success"]
    if failures:
        print(rendered)
        print("measurement cases did not succeed: " + ", ".join(failures), file=sys.stderr)
        return 1

    if args.update_doc:
        update_doc(args.update_doc, render_markdown(report))
        print(f"updated {args.update_doc}: {len(report['cases'])} cases in {report['runtime_seconds']:.1f} s")
    elif args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
        print(f"wrote {args.output}: {len(report['cases'])} cases in {report['runtime_seconds']:.1f} s")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

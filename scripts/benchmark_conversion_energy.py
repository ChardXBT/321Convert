"""Offline synthetic-conversion latency/throughput and resource-proxy benchmark.

The harness writes generated fixtures to a temporary directory, invokes conversions through
``core.runner`` with the repository's unchanged runtime limits, and prints/writes JSON. CPU
time and RSS are measurement proxies only: they are not power or energy measurements.

Usage:
    python scripts/benchmark_conversion_energy.py --output /tmp/conversion-benchmark.json
"""

import argparse
import hashlib
import io
import json
import os
import platform
import random
import re
import resource
import statistics
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import metadata as importlib_metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import config, runner  # noqa: E402

PDF_ID_RE = re.compile(rb"/ID\s*\[\s*<[0-9A-Fa-f]+>\s*<[0-9A-Fa-f]+>\s*\]")
PDF_DATE_RE = re.compile(rb"D:\d{14}(?:Z|[+-]\d{2}'\d{2}')?")
PDF_ZERO_ID = b"/ID [<00000000000000000000000000000000><00000000000000000000000000000000>]"
PDF_ZERO_DATE = b"D:00000000000000+00'00'"


@dataclass(frozen=True)
class Workload:
    case_id: str
    family: str
    fixture: str
    target: str
    options: dict
    description: str


WORKLOADS = (
    Workload(
        "image-jpg",
        "image",
        "noise.png",
        "jpg",
        {"quality": 82, "_stem": "synthetic-noise"},
        "640x480 procedural PNG to JPEG",
    ),
    Workload(
        "image-webp",
        "image",
        "noise.png",
        "webp",
        {"quality": 82, "_stem": "synthetic-noise"},
        "640x480 procedural PNG to WebP",
    ),
    Workload(
        "image-avif",
        "image",
        "noise.png",
        "avif",
        {"quality": 82, "_stem": "synthetic-noise"},
        "640x480 procedural PNG to AVIF",
    ),
    Workload(
        "animation-webp",
        "image",
        "animated.gif",
        "webp",
        {"quality": 82, "_stem": "synthetic-animation"},
        "8-frame animated GIF to animated WebP",
    ),
    Workload(
        "text-pdf",
        "text",
        "mixed.txt",
        "pdf",
        {"_stem": "synthetic-text"},
        "mixed-script plain text to PDF",
    ),
    Workload(
        "docx-pdf",
        "docx",
        "sample.docx",
        "pdf",
        {"_stem": "synthetic-docx"},
        "generated DOCX with table and image to PDF",
    ),
    Workload(
        "xlsx-csv",
        "spreadsheet",
        "table.xlsx",
        "csv",
        {"_stem": "synthetic-table"},
        "200-row generated XLSX to CSV",
    ),
    Workload(
        "pdf-txt",
        "pdf",
        "two-page.pdf",
        "txt",
        {"_stem": "synthetic-pdf"},
        "two-page selectable-text PDF to text",
    ),
    Workload(
        "pdf-png",
        "pdf",
        "one-page.pdf",
        "png",
        {"_stem": "synthetic-pdf"},
        "one-page selectable-text PDF to PNG",
    ),
)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fixed_zip_bytes(data: bytes) -> bytes:
    """Rewrite an Office ZIP with fixed member timestamps so fixtures are byte-repeatable."""
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(output, "w") as target:
        for item in source.infolist():
            fixed = zipfile.ZipInfo(item.filename, date_time=(2026, 1, 2, 3, 4, 4))
            fixed.compress_type = item.compress_type
            fixed.external_attr = item.external_attr
            payload = source.read(item.filename)
            if item.filename == "docProps/core.xml":
                payload = re.sub(
                    rb"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",
                    b"2026-01-02T03:04:05Z",
                    payload,
                )
            target.writestr(fixed, payload)
    return output.getvalue()


def canonical_output(data: bytes, extension: str) -> bytes:
    """Remove documented volatile PDF identity/timestamp fields for parity comparison."""
    if extension != "pdf":
        return data
    data = PDF_ID_RE.sub(PDF_ZERO_ID, data)
    return PDF_DATE_RE.sub(PDF_ZERO_DATE, data)


def noisy_png_bytes(width=640, height=480) -> bytes:
    """Deterministic high-frequency image data; flat images make codec costs unrepresentative."""
    from PIL import Image

    rng = random.Random(3212026)  # noqa: S311 -- deterministic fixture data, not secrecy
    pixels = []
    for y in range(height):
        for x in range(width):
            base = ((x * 3 + y * 5) % 256, (x * 7 + y * 11) % 256, (x * 13 + y * 17) % 256)
            pixels.append(tuple((channel + rng.randrange(-24, 25)) % 256 for channel in base))
    image = Image.new("RGB", (width, height))
    image.putdata(pixels)
    output = io.BytesIO()
    image.save(output, "PNG", compress_level=6)
    return output.getvalue()


def animated_gif_bytes() -> bytes:
    from PIL import Image, ImageDraw

    frames = []
    for index in range(8):
        image = Image.new("RGB", (96, 96), (20 + index * 20, 40, 140))
        draw = ImageDraw.Draw(image)
        draw.rectangle((8 + index * 7, 20, 34 + index * 7, 60), fill=(240, 180, 30))
        draw.line((0, index * 10, 95, 95 - index * 6), fill=(20, 220, 120), width=3)
        frames.append(image)
    output = io.BytesIO()
    frames[0].save(output, "GIF", save_all=True, append_images=frames[1:], duration=70, loop=0)
    return output.getvalue()


def docx_bytes() -> bytes:
    from docx import Document

    image_data = noisy_png_bytes(160, 120)
    document = Document()
    document.add_heading("Synthetic benchmark document", level=1)
    for index in range(24):
        document.add_paragraph(
            f"Paragraph {index + 1}: deterministic text with numbers {index * 17 + 3}, "
            "mixed scripts 中文 日本語 한국어, and enough words to exercise layout."
        )
    table = document.add_table(rows=7, cols=4)
    for row_index, row in enumerate(table.rows):
        for column_index, cell in enumerate(row.cells):
            cell.text = f"R{row_index + 1}C{column_index + 1}"
    document.add_paragraph().add_run().add_picture(io.BytesIO(image_data))
    fixed = datetime(2026, 1, 2, 3, 4, 5)
    document.core_properties.created = fixed
    document.core_properties.modified = fixed
    output = io.BytesIO()
    document.save(output)
    return fixed_zip_bytes(output.getvalue())


def xlsx_bytes() -> bytes:
    from openpyxl import Workbook

    workbook = Workbook(write_only=True)
    worksheet = workbook.create_sheet(title="Measurements")
    worksheet.append(["id", "label", "quantity", "price", "when", "note"])
    for index in range(200):
        worksheet.append(
            [
                index + 1,
                f"item-{index + 1:03d}",
                (index * 7) % 31,
                round(1.25 + index * 0.37, 2),
                f"2026-01-{(index % 28) + 1:02d}",
                "synthetic",
            ]
        )
    fixed = datetime(2026, 1, 2, 3, 4, 5)
    workbook.properties.created = fixed
    workbook.properties.modified = fixed
    output = io.BytesIO()
    workbook.save(output)
    return fixed_zip_bytes(output.getvalue())


def pdf_bytes(lines: list[str]) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=A4, invariant=True)
    for index, line in enumerate(lines):
        pdf.drawString(72, 720, line)
        if index < len(lines) - 1:
            pdf.showPage()
    pdf.showPage()
    pdf.save()
    return output.getvalue()


def write_fixtures(directory: Path) -> dict:
    text = (
        "Synthetic conversion benchmark line with Latin text, 中文, 日本語, 한국어, and digits 0123456789.\n"
    ) * 120
    fixtures = {
        "noise.png": noisy_png_bytes(),
        "animated.gif": animated_gif_bytes(),
        "mixed.txt": text.encode("utf-8"),
        "sample.docx": docx_bytes(),
        "table.xlsx": xlsx_bytes(),
        "two-page.pdf": pdf_bytes(["first synthetic PDF page", "second synthetic PDF page"]),
        "one-page.pdf": pdf_bytes(["single synthetic PDF page"]),
    }
    metadata = {}
    for name, data in fixtures.items():
        (directory / name).write_bytes(data)
        metadata[name] = {"bytes": len(data), "sha256": sha256(data)}
    return metadata


def rusage_children() -> tuple[float, int]:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime, usage.ru_maxrss


def stop_forkserver() -> None:
    from multiprocessing import forkserver

    forkserver._forkserver._stop()  # noqa: SLF001 -- benchmark-only reap point for child rusage


def measure_one(workload: Workload, fixture_path: Path, output_path: Path) -> dict:
    before_wall = time.perf_counter()
    before_self = resource.getrusage(resource.RUSAGE_SELF)
    result = runner.run(workload.family, workload.target, fixture_path, output_path, dict(workload.options))
    wall = time.perf_counter() - before_wall
    after_self = resource.getrusage(resource.RUSAGE_SELF)
    data = output_path.read_bytes()
    extension = result.extension
    canonical = canonical_output(data, extension)
    return {
        "wall_seconds": wall,
        "cpu_seconds": (after_self.ru_utime + after_self.ru_stime)
        - (before_self.ru_utime + before_self.ru_stime),
        "self_maxrss_before_kib": before_self.ru_maxrss,
        "self_maxrss_kib": after_self.ru_maxrss,
        "self_maxrss_delta_kib": after_self.ru_maxrss - before_self.ru_maxrss,
        "output_bytes": len(data),
        "output_sha256": sha256(data),
        "canonical_sha256": sha256(canonical),
        "output_extension": extension,
    }


def worker(args) -> None:
    workload = next(item for item in WORKLOADS if item.case_id == args.case_id)
    fixture_path = Path(args.fixture_dir) / workload.fixture
    artifact_dir = Path(args.artifact_dir)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    mode = args.worker_mode
    config.CONVERSION_ISOLATION = "inline" if mode.startswith("inline") else "process"

    measurements = []
    startup_wall_seconds = 0.0
    child_cpu_before, child_maxrss_before = rusage_children()
    batch_started = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="conversion-bench-work-") as work:
        workdir = Path(work)
        if mode == "inline-warm":
            measure_one(workload, fixture_path, workdir / f"prime.{workload.target}")
        elif mode == "process-warm":
            started = time.perf_counter()
            runner.warm_up()
            startup_wall_seconds = time.perf_counter() - started

        count = 1 if mode.endswith("cold") else args.warm_repetitions
        for index in range(count):
            output_path = workdir / f"measured-{index}.{workload.target}"
            measurement = measure_one(workload, fixture_path, output_path)
            if index == 0:
                artifact_name = (
                    f"{mode}-{workload.case_id}-{args.repetition}.{measurement['output_extension']}"
                )
                artifact = artifact_dir / artifact_name
                artifact.write_bytes(output_path.read_bytes())
            measurements.append(measurement)

    batch_elapsed = time.perf_counter() - batch_started
    if mode.startswith("process"):
        stop_forkserver()
    child_cpu_after, child_maxrss_after = rusage_children()
    measured_wall = sum(item["wall_seconds"] for item in measurements)
    measured_cpu = sum(item["cpu_seconds"] for item in measurements)
    payload = {
        "mode": mode,
        "case_id": workload.case_id,
        "family": workload.family,
        "target": workload.target,
        "description": workload.description,
        "repetition": args.repetition,
        "startup_wall_seconds": startup_wall_seconds,
        "iterations": measurements,
        "measured_wall_seconds": measured_wall,
        "measured_self_cpu_seconds": measured_cpu,
        "batch_elapsed_seconds": batch_elapsed,
        "child_cpu_seconds": child_cpu_after - child_cpu_before,
        "child_maxrss_kib": child_maxrss_after,
        "child_maxrss_before_kib": child_maxrss_before,
        "throughput_per_second": len(measurements) / measured_wall if measured_wall else None,
    }
    Path(args.result_json).write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def process_control(args) -> None:
    config.CONVERSION_ISOLATION = "process"
    child_cpu_before, child_maxrss_before = rusage_children()
    started = time.perf_counter()
    runner.warm_up()
    startup_wall = time.perf_counter() - started
    stop_forkserver()
    child_cpu_after, child_maxrss_after = rusage_children()
    payload = {
        "startup_wall_seconds": startup_wall,
        "child_cpu_seconds": child_cpu_after - child_cpu_before,
        "child_maxrss_kib": child_maxrss_after,
        "child_maxrss_before_kib": child_maxrss_before,
    }
    Path(args.result_json).write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def spawn_worker(mode: str, workload: Workload | None, repetition: int, args, paths) -> dict:
    result_json = paths["results"] / f"{mode}-{workload.case_id if workload else 'control'}-{repetition}.json"
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--repetition",
        str(repetition),
        "--warm-repetitions",
        str(args.warm_repetitions),
        "--fixture-dir",
        str(paths["fixtures"]),
        "--artifact-dir",
        str(paths["artifacts"]),
        "--result-json",
        str(result_json),
    ]
    if workload is None:
        command.append("--control")
    else:
        command.extend(["--worker-mode", mode, "--case-id", workload.case_id])
    completed = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
    if completed.returncode != 0:
        raise RuntimeError(
            f"worker failed for {mode}/{workload.case_id if workload else 'control'}: "
            f"{completed.stderr[-4000:]}"
        )
    return json.loads(result_json.read_text(encoding="utf-8"))


def power_counter_status() -> dict:
    powercap = Path("/sys/class/powercap")
    entries = sorted(entry.name for entry in powercap.iterdir()) if powercap.is_dir() else []
    return {
        "available": bool(entries),
        "powercap_entries": entries,
        "note": (
            "No Linux powercap entries were visible; CPU time and RSS are labeled proxies, not energy."
            if not entries
            else "Linux powercap entries exist, but this harness does not read them."
        ),
    }


def validate_artifact(path: Path) -> dict:
    data = path.read_bytes()
    extension = path.suffix.lstrip(".").lower()
    result = {"path": path.name, "bytes": len(data), "ok": True, "detail": "bytes read"}
    try:
        if extension == "pdf":
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
            result["detail"] = f"pdf pages={len(reader.pages)} text_sha256={sha256(text.encode())[:16]}"
        elif extension in {"jpg", "png", "webp", "avif", "heic"}:
            from PIL import Image

            with Image.open(io.BytesIO(data)) as image:
                image.verify()
            with Image.open(io.BytesIO(data)) as image:
                frames = getattr(image, "n_frames", 1)
                result["detail"] = (
                    f"image format={image.format} size={image.size} mode={image.mode} frames={frames}"
                )
        elif extension in {"txt", "csv", "html"}:
            data.decode("utf-8-sig" if extension == "csv" else "utf-8")
            result["detail"] = f"{extension} utf-8 decode ok"
    except Exception as exc:
        result["ok"] = False
        result["detail"] = type(exc).__name__
    return result


def median_stats(values: list[float]) -> dict:
    return {
        "min": min(values),
        "median": statistics.median(values),
        "max": max(values),
        "count": len(values),
    }


def summarize_runs(runs: list[dict], control_cpu_median: float) -> dict:
    grouped = {}
    for run in runs:
        key = (run["case_id"], run["mode"])
        grouped.setdefault(key, []).append(run)
    summary = {}
    for (case_id, mode), group in sorted(grouped.items()):
        iterations = [iteration for run in group for iteration in run["iterations"]]
        walls = [item["wall_seconds"] for item in iterations]
        cpus = [item["cpu_seconds"] for item in iterations]
        exact_hashes = {item["output_sha256"] for item in iterations}
        canonical_hashes = {item["canonical_sha256"] for item in iterations}
        sizes = {item["output_bytes"] for item in iterations}
        measured_wall = sum(run["measured_wall_seconds"] for run in group)
        count = sum(len(run["iterations"]) for run in group)
        child_cpu_total = sum(run["child_cpu_seconds"] for run in group)
        startup_control_total = control_cpu_median * len(group) if mode.startswith("process") else 0.0
        estimated_conversion_cpu_total = max(0.0, child_cpu_total - startup_control_total)
        summary.setdefault(case_id, {})[mode] = {
            "wall_seconds": median_stats(walls),
            "self_cpu_seconds": median_stats(cpus),
            "measured_conversion_count": count,
            "throughput_per_second": count / measured_wall if measured_wall else None,
            "child_cpu_seconds_total": child_cpu_total,
            "child_cpu_seconds_per_conversion_raw": child_cpu_total / count if count else None,
            "estimated_cpu_seconds_per_conversion_after_control": (
                estimated_conversion_cpu_total / count if count else None
            ),
            "child_maxrss_kib_max": max(run["child_maxrss_kib"] for run in group),
            "self_maxrss_kib_max": max(item["self_maxrss_kib"] for item in iterations),
            "self_maxrss_delta_kib_max": max(item["self_maxrss_delta_kib"] for item in iterations),
            "startup_wall_seconds": median_stats([run["startup_wall_seconds"] for run in group]),
            "output_bytes_values": sorted(sizes),
            "exact_hash_count": len(exact_hashes),
            "canonical_hash_count": len(canonical_hashes),
        }
    return summary


def collect_parity(runs: list[dict]) -> dict:
    by_case = {}
    for run in runs:
        entry = by_case.setdefault(run["case_id"], {"exact": set(), "canonical": set(), "sizes": set()})
        for iteration in run["iterations"]:
            entry["exact"].add(iteration["output_sha256"])
            entry["canonical"].add(iteration["canonical_sha256"])
            entry["sizes"].add(iteration["output_bytes"])
    return {
        case_id: {
            "exact_hash_count": len(values["exact"]),
            "canonical_hash_count": len(values["canonical"]),
            "output_byte_counts": sorted(values["sizes"]),
            "canonical_parity": len(values["canonical"]) == 1,
        }
        for case_id, values in sorted(by_case.items())
    }


def package_versions() -> dict:
    names = (
        "Flask",
        "gunicorn",
        "pillow",
        "pillow-heif",
        "pypdfium2",
        "openpyxl",
        "xhtml2pdf",
        "python-docx",
        "pypdf",
        "reportlab",
        "nh3",
        "Markdown",
        "rapidocr",
        "onnxruntime",
    )
    versions = {}
    for name in names:
        try:
            versions[name] = importlib_metadata.version(name)
        except importlib_metadata.PackageNotFoundError:
            versions[name] = "not installed"
    return versions


def runtime_config() -> dict:
    names = (
        "CONVERSION_TIMEOUT",
        "CONVERSION_ISOLATION",
        "CONVERSION_MEMORY_BYTES",
        "MAX_CONCURRENT_CONVERSIONS",
        "MAX_IMAGE_PIXELS",
        "MAX_FRAMES",
        "MAX_ANIMATION_PIXELS",
        "MAX_PDF_PAGES",
        "MAX_PDF_RENDER_PAGES",
        "PDF_RENDER_SCALE",
        "MAX_SPREADSHEET_CELLS",
        "MAX_PDF_TABLE_ROWS",
        "MAX_OUTPUT_BYTES",
    )
    return {name: getattr(config, name) for name in names}


def orchestrate(args) -> int:
    started_utc = datetime.now(UTC).isoformat()
    with tempfile.TemporaryDirectory(prefix="conversion-benchmark-") as temporary:
        base = Path(temporary)
        paths = {
            "fixtures": base / "fixtures",
            "artifacts": base / "artifacts",
            "results": base / "results",
        }
        for path in paths.values():
            path.mkdir()
        fixtures = write_fixtures(paths["fixtures"])

        controls = [
            spawn_worker("process-control", None, index, args, paths)
            for index in range(args.cold_repetitions)
        ]
        runs = []
        for workload in WORKLOADS:
            for repetition in range(args.cold_repetitions):
                runs.append(spawn_worker("inline-cold", workload, repetition, args, paths))
                runs.append(spawn_worker("process-cold", workload, repetition, args, paths))
            runs.append(spawn_worker("inline-warm", workload, 0, args, paths))
            runs.append(spawn_worker("process-warm", workload, 0, args, paths))

        artifact_checks = [validate_artifact(path) for path in sorted(paths["artifacts"].iterdir())]
        parity = collect_parity(runs)
        control_cpu = sorted(item["child_cpu_seconds"] for item in controls)
        control_rss = sorted(item["child_maxrss_kib"] for item in controls)
        control_cpu_median = statistics.median(control_cpu)
        report = {
            "schema": 1,
            "started_utc": started_utc,
            "git_head": subprocess.check_output(  # noqa: S603
                ["/usr/bin/git", "rev-parse", "HEAD"], cwd=ROOT, text=True
            ).strip(),
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "power_counters": power_counter_status(),
            "package_versions": package_versions(),
            "config": runtime_config(),
            "cold_repetitions": args.cold_repetitions,
            "warm_repetitions": args.warm_repetitions,
            "fixtures": fixtures,
            "process_control": {
                "runs": controls,
                "child_cpu_seconds_median": control_cpu_median,
                "child_maxrss_kib_median": statistics.median(control_rss),
            },
            "runs": runs,
            "summary": summarize_runs(runs, control_cpu_median),
            "parity": parity,
            "artifact_checks": artifact_checks,
        }
        output = json.dumps(report, indent=2, sort_keys=True)
        if args.output:
            Path(args.output).write_text(output + "\n", encoding="utf-8")
        else:
            print(output)
        parity_ok = all(item["canonical_parity"] for item in parity.values())
        artifacts_ok = all(item["ok"] for item in artifact_checks)
        if not parity_ok or not artifacts_ok:
            print("parity or artifact validation failed", file=sys.stderr)
            return 1
        return 0


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive integer") from exc
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="write the JSON report to this path instead of stdout")
    parser.add_argument("--cold-repetitions", type=positive_int, default=3)
    parser.add_argument("--warm-repetitions", type=positive_int, default=5)
    parser.add_argument(
        "--worker-mode", choices=["inline-cold", "inline-warm", "process-cold", "process-warm"]
    )
    parser.add_argument("--control", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--case-id")
    parser.add_argument("--repetition", type=int, default=0)
    parser.add_argument("--fixture-dir")
    parser.add_argument("--artifact-dir")
    parser.add_argument("--result-json")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.control:
        process_control(args)
        return 0
    if args.worker_mode:
        worker(args)
        return 0
    return orchestrate(args)


if __name__ == "__main__":
    raise SystemExit(main())

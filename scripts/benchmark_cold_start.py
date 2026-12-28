"""Offline cold-start and conversion-allocation benchmark.

The orchestrator generates small synthetic fixtures, measures interpreter/import,
Flask route, server startup and conversion costs in fresh child processes, and
writes one JSON evidence file. It never uses network services beyond loopback
HTTP servers started by the benchmark itself.
"""

import argparse
import hashlib
import io
import json
import math
import os
import platform
import re
import resource
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve()
KIB = 1024
SCHEMA = "321convert-cold-start-benchmark-v2"
IMAGE_EXTS = {"jpg", "png", "webp", "gif", "bmp", "tiff", "avif", "heic", "ico"}
ZIPY_EXTS = {"zip", "docx", "xlsx"}
TEXT_EXTS = {"txt", "csv", "html"}
CONVERSION_RESOURCE_ENV_VARS = (
    "CONVERSION_ISOLATION",
    "CONVERSION_TIMEOUT",
    "CONVERSION_MEMORY_BYTES",
    "MAX_CONCURRENT_CONVERSIONS",
    "BUSY_WAIT_SECONDS",
    "RATE_LIMIT_REQUESTS",
    "RATE_LIMIT_WINDOW",
    "MAX_UPLOAD_BYTES",
    "MAX_OUTPUT_BYTES",
    "MAX_ARCHIVE_BYTES",
    "MAX_ARCHIVE_FILES",
    "MAX_IMAGE_PIXELS",
    "MAX_FRAMES",
    "MAX_ANIMATION_PIXELS",
    "MAX_PDF_PAGES",
    "MAX_PDF_RENDER_PAGES",
    "PDF_RENDER_SCALE",
    "MAX_SPREADSHEET_CELLS",
    "MAX_PDF_TABLE_ROWS",
    "MAX_HTML_BYTES",
    "MAX_EMBEDDED_IMAGE_BYTES",
    "MAX_EMBEDDED_IMAGES",
    "MAX_CSS_BYTES",
    "OCR_MAX_PAGES",
    "OCR_TIME_BUDGET",
    "OCR_RENDER_SCALE",
    "OCR_THREADS",
    "OCR_MIN_TEXT_CHARS",
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "MALLOC_ARENA_MAX",
    "MALLOC_MMAP_THRESHOLD_",
)

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def install_conversion_instrumentation() -> None:
    """Install a usage-writing converter wrapper when a benchmark child asks for it.

    Multiprocessing re-imports this main module inside forkserver children. Doing
    this at module import time is therefore the reliable injection point; the
    conversion itself and all safety limits are unchanged. The wrapper only adds
    a final getrusage//proc status snapshot beside the generated output.
    """
    spec = os.getenv("BENCHMARK_INSTRUMENT_CONVERSION")
    if not spec:
        return
    family, target = spec.split(",", 1)
    import conversions

    key = (family, target)
    real_converter = conversions.CONVERTERS[key]

    def instrumented_converter(input_path, output_path, options):
        try:
            return real_converter(input_path, output_path, options)
        finally:
            write_child_usage(output_path)

    conversions.CONVERTERS[key] = instrumented_converter


install_conversion_instrumentation()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def route_body_hash(data: bytes) -> str:
    """Hash a rendered route with only the per-request CSP nonce normalized."""
    normalized = re.sub(rb'nonce="[A-Za-z0-9_\-]+"', b'nonce="<csp-nonce>"', data)
    return sha256(normalized)


def ms(start: float) -> float:
    return (time.perf_counter() - start) * 1000


def stats(values: list[float]) -> dict:
    ordered = sorted(values)
    return {
        "n": len(values),
        "min_ms": round(ordered[0], 3),
        "median_ms": round(statistics.median(ordered), 3),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(statistics.fmean(ordered), 3),
    }


def number_stats(values: list[float], unit: str) -> dict:
    ordered = sorted(values)
    return {
        "n": len(values),
        "min": round(ordered[0], 3),
        "median": round(statistics.median(ordered), 3),
        "max": round(ordered[-1], 3),
        "mean": round(statistics.fmean(ordered), 3),
        "unit": unit,
    }


def last_json(stdout: str) -> dict:
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    raise RuntimeError(f"child did not print a JSON result: {stdout[-1000:]}")


def parse_time_verbose(path: Path) -> dict:
    values = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        if "Maximum resident set size (kbytes):" in line:
            values["maxrss_kib"] = int(line.rsplit(":", 1)[1])
        elif "User time (seconds):" in line:
            values["user_cpu_s"] = float(line.rsplit(":", 1)[1])
        elif "System time (seconds):" in line:
            values["system_cpu_s"] = float(line.rsplit(":", 1)[1])
        elif "Elapsed (wall clock) time" in line:
            values["time_wall_text"] = line.rsplit(": ", 1)[-1]
        elif "Exit status:" in line:
            values["time_exit_status"] = int(line.rsplit(":", 1)[1])
    return values


def base_env(extra: dict | None = None) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update({key: str(value) for key, value in extra.items()})
    return env


def _as_text(value: str | bytes | None) -> str:
    """Child output as str; TimeoutExpired can carry bytes even with text=True."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _kill_process_group(process: subprocess.Popen) -> None:
    """Stop the child and every descendant in its process group."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:  # pragma: no cover - non-POSIX fallback
        process.kill()


def run_timed(
    command: list[str],
    *,
    env: dict | None = None,
    timeout: float = 180,
    cwd: Path = ROOT,
) -> dict:
    """Run one child under GNU time and return wall plus child metadata."""
    with tempfile.NamedTemporaryFile(prefix="timev-", delete=False) as handle:
        time_path = Path(handle.name)
    try:
        if shutil.which("/usr/bin/time") or Path("/usr/bin/time").exists():
            timed_command = ["/usr/bin/time", "-v", "-o", str(time_path), *command]
        else:  # pragma: no cover - the benchmark host is Linux
            timed_command = command
        started = time.perf_counter()
        # Own process group so a timeout also stops grandchildren started under
        # /usr/bin/time, not just the time wrapper itself.
        process = subprocess.Popen(  # noqa: S603 -- fixed argv built by this harness
            timed_command,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            _kill_process_group(process)
            stdout, stderr = process.communicate()
            timed_out = True
        wall_ms = ms(started)
        data = {
            "returncode": process.returncode,
            "timed_out": timed_out,
            "wall_ms": wall_ms,
            "stdout": _as_text(stdout),
            "stderr": _as_text(stderr),
        }
        data.update(parse_time_verbose(time_path))
        return data
    finally:
        time_path.unlink(missing_ok=True)


def self_status() -> dict:
    return proc_status(os.getpid())


def proc_status(pid: int) -> dict:
    try:
        lines = Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    wanted = {}
    for line in lines:
        if line.startswith(("VmHWM:", "VmRSS:", "VmData:", "VmSize:", "Threads:")):
            parts = line.split()
            key = parts[0].rstrip(":")
            value = int(parts[1])
            wanted[key] = value
    return wanted


def process_tree_statuses(root_pid: int) -> list[dict]:
    """Best-effort /proc snapshot of a root process and descendants."""
    children = {}
    cmdlines = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat = (entry / "stat").read_text(encoding="utf-8")
            after_comm = stat.rsplit(")", 1)[1].split()
            ppid = int(after_comm[1])
            children.setdefault(ppid, []).append(pid)
            raw_cmdline = (entry / "cmdline").read_bytes().replace(b"\0", b" ").strip()
            cmdlines[pid] = raw_cmdline.decode("utf-8", errors="replace")[:240]
        except (OSError, IndexError, ValueError):
            continue
    ordered = []

    def visit(pid: int) -> None:
        status = proc_status(pid)
        if status:
            ordered.append({"pid": pid, "cmdline": cmdlines.get(pid, ""), **status})
        for child in children.get(pid, []):
            visit(child)

    visit(root_pid)
    return ordered


def normalize_pdf(data: bytes) -> bytes:
    """Normalize only known volatile PDF identifiers/timestamps for comparison."""
    zeros = b"0" * 32
    data = re.sub(
        rb"/ID\s*\[\s*<[^>]*>\s*<[^>]*>\s*\]",
        b"/ID [<" + zeros + b"><" + zeros + b">]",
        data,
    )
    data = re.sub(
        rb"/(CreationDate|ModDate)\s*\((?:\\.|[^\\)])*\)",
        rb"/\1 (D:19700101000000+00'00')",
        data,
    )
    return re.sub(
        rb"(xmp:(?:CreateDate|ModifyDate|MetadataDate)>)[^<]*",
        rb"\g<1>1970-01-01T00:00:00Z",
        data,
    )


def normalize_xml_dates(data: bytes) -> bytes:
    data = re.sub(
        rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*(</dcterms:(?:created|modified)>)",
        rb"\g<1>1970-01-01T00:00:00Z\g<2>",
        data,
    )
    return re.sub(
        rb"(xmp:(?:CreateDate|ModifyDate|MetadataDate)>)[^<]*",
        rb"\g<1>1970-01-01T00:00:00Z",
        data,
    )


def canonical_hash(data: bytes, extension: str) -> str:
    """Hash stable content while ignoring container timestamps and PDF IDs."""
    if extension == "pdf":
        return sha256(normalize_pdf(data))
    if extension in ZIPY_EXTS or zipfile.is_zipfile(io.BytesIO(data)):
        try:
            digest = hashlib.sha256()
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for info in sorted(archive.infolist(), key=lambda item: item.filename):
                    payload = archive.read(info.filename)
                    if info.filename.endswith((".xml", ".rels")):
                        payload = normalize_xml_dates(payload)
                    digest.update(info.filename.encode("utf-8"))
                    digest.update(b"\0")
                    digest.update(sha256(payload).encode("ascii"))
                    digest.update(b"\0")
            return digest.hexdigest()
        except zipfile.BadZipFile:
            pass
    return sha256(data)


def validate_artifact(path: Path, extension: str) -> str:
    """Open/decode one benchmark output enough to prove it is a retained artifact."""
    try:
        if extension == "pdf":
            from pypdf import PdfReader

            with path.open("rb") as handle:
                if len(PdfReader(handle).pages) < 1:
                    return "invalid: PDF has no pages"
        elif extension in IMAGE_EXTS:
            import conversions

            image_module = conversions._pillow()
            with path.open("rb") as handle:
                image = image_module.open(
                    handle, formats=["JPEG", "PNG", "WEBP", "GIF", "BMP", "TIFF", "HEIF", "AVIF", "ICO"]
                )
                image.verify()
        elif extension in ZIPY_EXTS or zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                if not archive.namelist() or archive.testzip() is not None:
                    return "invalid: corrupt or empty zip container"
        elif extension in TEXT_EXTS:
            path.read_bytes().decode("utf-8-sig")
        return "ok"
    except Exception as exc:
        return f"invalid: {type(exc).__name__}"


def summarize_external(records: list[dict]) -> dict:
    return {
        "wall": stats([row["wall_ms"] for row in records]),
        "maxrss_kib": number_stats([row["maxrss_kib"] for row in records if "maxrss_kib" in row], "KiB")
        if any("maxrss_kib" in row for row in records)
        else None,
    }


def child_import_probe(args) -> None:
    probe = args.child_import
    output = {"probe": probe}
    started = time.perf_counter()
    if probe == "noop":
        pass
    elif probe == "registry":
        from core import registry

        output["import_ms"] = ms(started)
        inner = time.perf_counter()
        registry.describe()
        output["describe_ms"] = ms(inner)
    elif probe == "conversions":
        import conversions  # noqa: F401

        output["import_ms"] = ms(started)
    elif probe == "preload":
        import conversions

        output["import_conversions_ms"] = ms(started)
        inner = time.perf_counter()
        conversions.preload()
        output["preload_ms"] = ms(inner)
    elif probe == "app":
        import app  # noqa: F401

        output["import_ms"] = ms(started)
    elif probe == "flask":
        import flask  # noqa: F401

        output["import_ms"] = ms(started)
    elif probe == "preload_breakdown":
        import conversions

        output["import_conversions_ms"] = ms(started)
        steps = []

        def step(name, load):
            inner = time.perf_counter()
            load()
            steps.append(
                {
                    "name": name,
                    "step_ms": ms(inner),
                    "cumulative_ms": ms(started),
                    "self_status": self_status(),
                }
            )

        step("pillow_and_heif_registration", lambda: conversions._pillow())
        step("markdown", lambda: __import__("markdown"))
        step("nh3", lambda: __import__("nh3"))
        step("openpyxl", lambda: __import__("openpyxl"))
        step("pypdf", lambda: __import__("pypdf"))
        step("pypdfium2", lambda: __import__("pypdfium2"))
        step("python-docx", lambda: __import__("docx"))
        step("pdf_render_xhtml2pdf", lambda: __import__("conversions.pdf_render"))
        output["steps"] = steps
    elif probe == "ocr_engine":
        import conversions

        conversions.preload()
        from conversions import ocr

        output["preload_and_import_ms"] = ms(started)
        inner = time.perf_counter()
        ocr._get_engine()
        output["engine_ms"] = ms(inner)
    else:
        raise RuntimeError(f"unknown import probe {probe}")
    output["self_status"] = self_status()
    print(json.dumps(output, sort_keys=True))


def child_routes(args) -> None:
    import app as app_module

    app_module.app.config["TESTING"] = True
    client = app_module.app.test_client()
    routes = ["/api/formats", "/health", "/"]
    result = {"mode": os.getenv("CONVERSION_ISOLATION", "process"), "routes": {}}
    for route in routes:
        first_started = time.perf_counter()
        first = client.get(route)
        first_ms = ms(first_started)
        values = []
        status_counts = {}
        body_hashes = set()
        lengths = set()
        for _ in range(args.repeats):
            started = time.perf_counter()
            response = client.get(route)
            values.append(ms(started))
            status_counts[response.status_code] = status_counts.get(response.status_code, 0) + 1
            body_hashes.add(route_body_hash(response.get_data()))
            lengths.add(len(response.get_data()))
        result["routes"][route] = {
            "first_ms": first_ms,
            "first_status": first.status_code,
            "repeated": stats(values),
            "status_counts": status_counts,
            "body_hash_variants": len(body_hashes),
            "body_hashes": sorted(body_hashes),
            "length_variants": sorted(lengths),
        }
    print(json.dumps(result, sort_keys=True))


def write_child_usage(output_path: Path) -> None:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    payload = {
        "user_cpu_ms": usage.ru_utime * 1000,
        "system_cpu_ms": usage.ru_stime * 1000,
        "ru_maxrss_kib": usage.ru_maxrss,
        "self_status": self_status(),
    }
    Path(str(output_path) + ".usage.json").write_text(json.dumps(payload), encoding="utf-8")


def child_conversion(args) -> None:
    process_started = time.perf_counter()
    output = {
        "family": args.family,
        "target": args.target,
        "mode": args.mode,
        "kind": args.kind,
        "input": args.input,
    }
    import_started = time.perf_counter()
    from core import config, runner

    output["runner_import_ms"] = ms(import_started)
    config.CONVERSION_ISOLATION = args.mode

    if args.mode == "process" and args.kind == "warm":
        warm_started = time.perf_counter()
        runner.warm_up()
        output["warm_up_ms"] = ms(warm_started)
        output["forkserver_status_after_warm"] = process_tree_statuses(os.getpid())

    input_path = Path(args.input)
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)

    def one(index: int, measured: bool) -> dict:
        output_path = workdir / f"output-{index}.{args.target}"
        usage_path = Path(str(output_path) + ".usage.json")
        usage_path.unlink(missing_ok=True)
        started = time.perf_counter()
        before = resource.getrusage(resource.RUSAGE_SELF) if args.mode == "inline" else None
        row = {"index": index, "measured": measured}
        try:
            result = runner.run(args.family, args.target, input_path, output_path, {"_stem": "bench"})
            row["wall_ms"] = ms(started)
            result_path = Path(result.path)
            data = result_path.read_bytes()
            row.update(
                {
                    "ok": True,
                    "extension": result.extension,
                    "notes": result.notes,
                    "output_path": str(result_path),
                    "output_bytes": len(data),
                    "raw_sha256": sha256(data),
                    "canonical_sha256": canonical_hash(data, result.extension),
                }
            )
        except Exception as exc:
            row["wall_ms"] = ms(started)
            row.update({"ok": False, "error_type": type(exc).__name__, "error": str(exc)})
        if args.mode == "inline" and before is not None:
            after = resource.getrusage(resource.RUSAGE_SELF)
            row["cpu_ms"] = (after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime) * 1000
            row["self_status"] = self_status()
        elif usage_path.is_file():
            try:
                row["child_usage"] = json.loads(usage_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                row["child_usage_error"] = "unreadable usage artifact"
        return row

    sequence = []
    if args.prime:
        sequence.append(one(0, measured=False))
    for index in range(args.count):
        sequence.append(one(index + 1, measured=True))
    output["sequence"] = sequence
    output["process_wall_ms"] = ms(process_started)
    output["self_status"] = self_status()
    print(json.dumps(output, sort_keys=True))


def child_process_probe(args) -> None:
    from core import config, runner

    config.CONVERSION_ISOLATION = "process"
    result = {}
    started = time.perf_counter()
    runner.warm_up()
    result["warm_up_ms"] = ms(started)
    result["tree_after_warm"] = process_tree_statuses(os.getpid())
    starts = []
    teardowns = []
    for _ in range(args.inner_repeats):
        started = time.perf_counter()
        worker = runner._start_worker()
        starts.append(ms(started))
        started = time.perf_counter()
        runner._close_worker(worker)
        worker.proc.join(5)
        if worker.proc.is_alive():
            worker.proc.kill()
            worker.proc.join(5)
        teardowns.append(ms(started))
    result["worker_start_return"] = stats(starts)
    result["worker_close_join"] = stats(teardowns)
    print(json.dumps(result, sort_keys=True))


def response_record(response) -> dict:
    data = response.get_data()
    record = {
        "status": response.status_code,
        "body_sha256": sha256(data),
        "body_length": len(data),
        "content_type": response.content_type,
    }
    if response.is_json:
        record["json"] = response.get_json()
    else:
        record["body_text_prefix"] = data[:200].decode("utf-8", errors="replace")
    for header in ("X-Conversion-Notes", "Content-Disposition"):
        if header in response.headers:
            record[header] = response.headers[header]
    return record


def child_error_parity(args) -> None:
    import app as app_module
    from tests import samples

    app_module.app.config["TESTING"] = True
    client = app_module.app.test_client()
    cases = []

    def add(name, make_response):
        rows = []
        for _ in range(args.repeats):
            started = time.perf_counter()
            response = make_response()
            record = response_record(response)
            record["wall_ms"] = ms(started)
            rows.append(record)
        cases.append({"name": name, "rows": rows})

    add("valid_png_to_jpg", lambda: samples.convert(client, "sample.png", samples.png(), "jpg"))
    add("missing_file", lambda: client.post("/api/convert", data={"target": "jpg"}))
    add("unsupported_extension", lambda: samples.convert(client, "tool.exe", io.BytesIO(b"MZ"), "jpg"))
    add("wrong_family_target", lambda: samples.convert(client, "book.xlsx", samples.xlsx(), "jpg"))
    add("truncated_image", lambda: samples.convert(client, "bad.png", samples.truncated_jpeg(), "jpg"))
    add("encrypted_pdf", lambda: samples.convert(client, "locked.pdf", samples.pdf_encrypted(), "txt"))
    add("damaged_docx", lambda: samples.convert(client, "bad.docx", samples.damaged_docx(), "txt"))
    add("binary_text", lambda: samples.convert(client, "bad.txt", samples.binary_as_txt(), "html"))
    add(
        "quality_above_range",
        lambda: samples.convert(client, "sample.png", samples.png(), "jpg", quality=101),
    )
    result = {"mode": os.getenv("CONVERSION_ISOLATION", "process"), "cases": cases}
    print(json.dumps(result, sort_keys=True))


def fixture_inputs(directory: Path) -> dict:
    from PIL import Image, ImageDraw, ImageFont

    from tests import samples

    fixtures = directory / "fixtures"
    fixtures.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (360, 140), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(ROOT / "conversions/fonts/DejaVuSans.ttf"), 30)
    draw.text((24, 26), "OCR CHECK 123", fill="black", font=font)
    draw.text((24, 76), "small offline fixture", fill="black", font=font)
    image.save(fixtures / "input.png", "PNG")

    files = {
        "image": ("png", (fixtures / "input.png").read_bytes()),
        "pdf": ("pdf", samples.pdf_text(["Alpha beta gamma delta epsilon text"]).read()),
        "spreadsheet": ("xlsx", samples.xlsx().read()),
        "csv": ("csv", samples.csv_text().read()),
        "docx": ("docx", samples.docx().read()),
        "html": ("html", samples.html().read()),
        "text": ("txt", samples.text().read()),
        "markdown": ("md", samples.markdown().read()),
    }
    result = {}
    for family, (extension, data) in files.items():
        path = fixtures / f"input.{extension}"
        if family != "image":
            path.write_bytes(data)
        result[family] = {"path": str(path), "bytes": len(data), "sha256": sha256(data)}
    return result


def registry_matrix() -> list[tuple[str, str]]:
    from core import registry

    return [(family.id, output) for family in registry.FAMILIES for output in family.outputs]


def selected_matrix(workloads: str | None) -> list[tuple[str, str]]:
    matrix = registry_matrix()
    if not workloads:
        return matrix
    wanted = set()
    malformed = []
    for item in workloads.split(","):
        selector = item.strip()
        parts = [part.strip() for part in selector.split("->")]
        if len(parts) != 2 or not all(parts):
            malformed.append(item)
            continue
        wanted.add((parts[0], parts[1]))
    if malformed:
        raise RuntimeError(f"malformed workload selector(s): {malformed}")
    unknown = wanted - set(matrix)
    if unknown:
        raise RuntimeError(f"unknown workload selector(s): {sorted(unknown)}")
    return [item for item in matrix if item in wanted]


def conversion_child_command(
    *,
    mode: str,
    kind: str,
    family: str,
    target: str,
    input_path: str,
    workdir: Path,
    count: int,
    prime: bool,
) -> list[str]:
    command = [
        sys.executable,
        str(SCRIPT),
        "--child-conversion",
        "--mode",
        mode,
        "--kind",
        kind,
        "--family",
        family,
        "--target",
        target,
        "--input",
        input_path,
        "--workdir",
        str(workdir),
        "--count",
        str(count),
    ]
    if prime:
        command.append("--prime")
    return command


def merge_conversion_record(child: dict, external: dict) -> dict:
    rows = []
    for row in child.get("sequence", []):
        if row.get("measured"):
            copy = dict(row)
            copy["family"] = child["family"]
            copy["target"] = child["target"]
            copy["mode"] = child["mode"]
            copy["kind"] = child["kind"]
            copy["runner_import_ms"] = child.get("runner_import_ms")
            copy["warm_up_ms"] = child.get("warm_up_ms")
            copy["external_wall_ms"] = external.get("wall_ms")
            copy["external_maxrss_kib"] = external.get("maxrss_kib")
            copy["external_returncode"] = external.get("returncode")
            rows.append(copy)
    return rows


def summarize_conversion_rows(rows: list[dict]) -> dict:
    grouped = {}
    for row in rows:
        key = (row["family"], row["target"], row["mode"], row["kind"])
        grouped.setdefault(key, []).append(row)
    summary = {}
    for (family, target, mode, kind), group in sorted(grouped.items()):
        successful = [row for row in group if row.get("ok")]
        errors = [row for row in group if not row.get("ok")]
        item = {
            "n": len(group),
            "ok": len(successful),
            "errors": [{"type": row.get("error_type"), "message": row.get("error")} for row in errors],
            "raw_hash_variants": len({row.get("raw_sha256") for row in successful}),
            "canonical_hash_variants": len({row.get("canonical_sha256") for row in successful}),
            "raw_hashes": sorted({row.get("raw_sha256") for row in successful}),
            "canonical_hashes": sorted({row.get("canonical_sha256") for row in successful}),
            "notes_variants": len({json.dumps(row.get("notes", []), sort_keys=True) for row in successful}),
            "output_bytes": sorted({row.get("output_bytes") for row in successful}),
            "extensions": sorted({row.get("extension") for row in successful}),
        }
        if successful:
            item["wall"] = stats([row["wall_ms"] for row in successful])
        cpu_values = [row["cpu_ms"] for row in successful if "cpu_ms" in row]
        if cpu_values:
            item["inline_cpu"] = number_stats(cpu_values, "ms")
        child_cpu = [
            row["child_usage"]["user_cpu_ms"] + row["child_usage"]["system_cpu_ms"]
            for row in successful
            if row.get("child_usage")
        ]
        if child_cpu:
            item["child_cpu"] = number_stats(child_cpu, "ms")
        child_hwm = [
            row["child_usage"]["self_status"].get("VmHWM")
            for row in successful
            if row.get("child_usage", {}).get("self_status", {}).get("VmHWM")
        ]
        if child_hwm:
            item["child_vmhwm"] = number_stats(child_hwm, "KiB")
        child_data = [
            row["child_usage"]["self_status"].get("VmData")
            for row in successful
            if row.get("child_usage", {}).get("self_status", {}).get("VmData")
        ]
        if child_data:
            item["child_vmdata"] = number_stats(child_data, "KiB")
        inline_rss = [
            row["self_status"].get("VmHWM") for row in successful if row.get("self_status", {}).get("VmHWM")
        ]
        if inline_rss:
            item["inline_vmhwm"] = number_stats(inline_rss, "KiB")
        external_rss = [row["external_maxrss_kib"] for row in successful if row.get("external_maxrss_kib")]
        if external_rss:
            item["external_maxrss"] = number_stats(external_rss, "KiB")
        summary[f"{family}->{target}/{mode}/{kind}"] = item
    return summary


def conversion_parity(rows: list[dict]) -> dict:
    by_workload = {}
    for row in rows:
        if not row.get("ok"):
            continue
        key = (row["family"], row["target"])
        by_workload.setdefault(key, {}).setdefault(row["mode"], set()).add(row["canonical_sha256"])
    result = {}
    for (family, target), modes in sorted(by_workload.items()):
        inline = modes.get("inline", set())
        process = modes.get("process", set())
        result[f"{family}->{target}"] = {
            "inline_canonical_variants": len(inline),
            "process_canonical_variants": len(process),
            "shared_canonical_hashes": len(inline & process),
            "canonical_parity": bool(inline and process and inline == process),
        }
    return result


def measure_imports(args) -> dict:
    probes = [
        "noop",
        "registry",
        "flask",
        "conversions",
        "preload",
        "preload_breakdown",
        "app",
        "ocr_engine",
    ]
    result = {}
    for probe in probes:
        rows = []
        for _ in range(args.import_repeats):
            external = run_timed(
                [sys.executable, str(SCRIPT), "--child-import", probe],
                env=base_env({"CONVERSION_ISOLATION": "process"}),
                timeout=60,
            )
            row = {"wall_ms": external["wall_ms"], "maxrss_kib": external.get("maxrss_kib")}
            try:
                row["internal"] = last_json(external["stdout"])
            except Exception as exc:
                row["error"] = str(exc)
                row["stderr"] = external["stderr"][-500:]
            rows.append(row)
        internal_keys = sorted(
            {key for row in rows for key in row.get("internal", {}) if key.endswith("_ms")}
        )
        result[probe] = {
            "external": summarize_external(rows),
            "internal": {
                key: stats([row["internal"][key] for row in rows if key in row.get("internal", {})])
                for key in internal_keys
            },
            "raw": rows,
        }
    return result


def measure_python_launch(args) -> dict:
    rows = []
    for _ in range(args.import_repeats):
        rows.append(run_timed([sys.executable, "-c", "pass"], env=base_env(), timeout=10))
    return summarize_external(rows) | {"raw_wall_ms": [row["wall_ms"] for row in rows]}


def measure_process_probe(args) -> dict:
    rows = []
    for _ in range(args.process_probe_repeats):
        external = run_timed(
            [
                sys.executable,
                str(SCRIPT),
                "--child-process-probe",
                "--inner-repeats",
                str(args.inner_process_repeats),
            ],
            env=base_env({"CONVERSION_ISOLATION": "process"}),
            timeout=90,
        )
        row = {"external_wall_ms": external["wall_ms"], "external_maxrss_kib": external.get("maxrss_kib")}
        try:
            row["internal"] = last_json(external["stdout"])
        except Exception as exc:
            row["error"] = str(exc)
            row["stderr"] = external["stderr"][-500:]
        rows.append(row)
    internals = [row["internal"] for row in rows if "internal" in row]
    external_maxrss = [row["external_maxrss_kib"] for row in rows if row.get("external_maxrss_kib")]
    warm_up_values = [row["warm_up_ms"] for row in internals]
    return {
        "external_wall": number_stats([row["external_wall_ms"] for row in rows], "ms"),
        "external_maxrss": number_stats(external_maxrss, "KiB") if external_maxrss else None,
        "warm_up": number_stats(warm_up_values, "ms") if warm_up_values else None,
        "worker_start_return_medians": [row["worker_start_return"] for row in internals],
        "worker_close_join_medians": [row["worker_close_join"] for row in internals],
        "tree_after_warm_first": internals[0].get("tree_after_warm") if internals else None,
        "raw": rows,
    }


def measure_route_probe(args) -> dict:
    result = {}
    for mode in ("inline", "process"):
        external = run_timed(
            [sys.executable, str(SCRIPT), "--child-routes", "--repeats", str(args.route_repeats)],
            env=base_env({"CONVERSION_ISOLATION": mode}),
            timeout=120,
        )
        try:
            result[mode] = last_json(external["stdout"])
            result[mode]["external"] = {
                "wall_ms": external["wall_ms"],
                "maxrss_kib": external.get("maxrss_kib"),
            }
        except Exception as exc:
            result[mode] = {"error": str(exc), "stderr": external["stderr"][-1000:]}
    return result


def free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def http_get(url: str, timeout: float = 3.0) -> tuple[int, bytes]:
    request = urllib.request.Request(url)  # noqa: S310 -- loopback URL built by this harness
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 -- loopback only
        return response.status, response.read()


def wait_for_health(proc: subprocess.Popen, base: str, timeout: float = 30.0) -> float:
    started = time.perf_counter()
    deadline = started + timeout
    while time.perf_counter() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"server exited with {proc.returncode} before health became ready")
        try:
            status, body = http_get(base + "/health", timeout=0.4)
            if status == 200 and json.loads(body).get("status") == "ok":
                return ms(started)
        except (OSError, urllib.error.URLError, json.JSONDecodeError):
            pass
        time.sleep(0.01)
    raise TimeoutError("server did not become healthy within 30 seconds")


def measure_url(url: str, repeats: int) -> dict:
    first_started = time.perf_counter()
    status, body = http_get(url)
    first = {
        "status": status,
        "wall_ms": ms(first_started),
        "bytes": len(body),
        "sha256": route_body_hash(body),
    }
    values = []
    hashes = {first["sha256"]}
    statuses = {status: 1}
    lengths = {len(body)}
    for _ in range(repeats):
        started = time.perf_counter()
        status, body = http_get(url)
        values.append(ms(started))
        hashes.add(route_body_hash(body))
        statuses[status] = statuses.get(status, 0) + 1
        lengths.add(len(body))
    return {
        "first": first,
        "repeated": stats(values) if values else None,
        "status_counts": statuses,
        "hash_variants": len(hashes),
        "length_variants": sorted(lengths),
    }


def process_group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover - same-user benchmark processes normally avoid this
        return True
    return True


def terminate_process_group(proc: subprocess.Popen, term_timeout: float = 8.0) -> tuple[str, str]:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + term_timeout
    while time.monotonic() < deadline:
        proc.poll()
        if proc.returncode is not None and not process_group_exists(proc.pid):
            break
        time.sleep(0.05)
    if process_group_exists(proc.pid):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    stdout, stderr = proc.communicate()
    return stdout.decode(errors="replace"), stderr.decode(errors="replace")


def measure_one_server(kind: str, route_repeats: int) -> dict:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    if kind == "flask-dev":
        command = [sys.executable, "app.py"]
        env = base_env({"PORT": port, "CONVERSION_ISOLATION": "process"})
    else:
        gunicorn = Path(sys.executable).with_name("gunicorn")
        command = [
            str(gunicorn),
            "--workers",
            "1",
            "--threads",
            "4",
            "--timeout",
            "150",
            "--graceful-timeout",
            "30",
            "--max-requests",
            "1000",
            "--max-requests-jitter",
            "100",
            "--limit-request-line",
            "4094",
            "--limit-request-fields",
            "50",
            "--access-logfile",
            "-",
            "--access-logformat",
            '%(h)s "%(r)s" %(s)s %(b)s %(M)sms',
            "--bind",
            f"127.0.0.1:{port}",
            "app:app",
        ]
        env = base_env({"CONVERSION_ISOLATION": "process"})
    proc = subprocess.Popen(  # noqa: S603 -- fixed server argv
        command,
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        startup_ms = wait_for_health(proc, base)
        first_formats = measure_url(base + "/api/formats", 0)
        # The health probe already triggered background forkserver warm-up through
        # the before-request hook. Let it finish before warm route measurements.
        time.sleep(1.25)
        routes = {
            route: measure_url(base + route, route_repeats) for route in ("/api/formats", "/health", "/")
        }
        tree = process_tree_statuses(proc.pid)
        return {
            "port": port,
            "startup_to_health_ms": startup_ms,
            "first_formats": first_formats,
            "routes": routes,
            "process_tree_after_warm": tree,
            "tree_rss_sum_kib": sum(row.get("VmRSS", 0) for row in tree),
            "tree_hwm_sum_kib": sum(row.get("VmHWM", 0) for row in tree),
        }
    finally:
        stdout, stderr = terminate_process_group(proc)
        # Logs can be large only when startup fails; retain bounded tails in the evidence.
        measure_one_server.last_stdout = stdout[-2000:]
        measure_one_server.last_stderr = stderr[-2000:]


def measure_servers(args) -> dict:
    result = {}
    for kind in ("flask-dev", "gunicorn"):
        rows = []
        for _ in range(args.server_repeats):
            row = measure_one_server(kind, args.route_repeats)
            row["stdout_tail"] = getattr(measure_one_server, "last_stdout", "")
            row["stderr_tail"] = getattr(measure_one_server, "last_stderr", "")
            rows.append(row)
        result[kind] = {
            "startup_to_health": stats([row["startup_to_health_ms"] for row in rows]),
            "tree_hwm_sum": number_stats([row["tree_hwm_sum_kib"] for row in rows], "KiB"),
            "tree_rss_sum": number_stats([row["tree_rss_sum_kib"] for row in rows], "KiB"),
            "routes": {
                route: {
                    "first_ms": [row["routes"][route]["first"]["wall_ms"] for row in rows],
                    "repeated_medians_ms": [row["routes"][route]["repeated"]["median_ms"] for row in rows],
                    "hash_variants": [row["routes"][route]["hash_variants"] for row in rows],
                    "status_counts": [row["routes"][route]["status_counts"] for row in rows],
                }
                for route in ("/api/formats", "/health", "/")
            },
            "raw": rows,
        }
    return result


def measure_error_parity(args) -> dict:
    modes = {}
    for mode in ("inline", "process"):
        external = run_timed(
            [sys.executable, str(SCRIPT), "--child-error-parity", "--repeats", str(args.error_repeats)],
            env=base_env({"CONVERSION_ISOLATION": mode}),
            timeout=180,
        )
        try:
            modes[mode] = last_json(external["stdout"])
            modes[mode]["external"] = {
                "wall_ms": external["wall_ms"],
                "maxrss_kib": external.get("maxrss_kib"),
            }
        except Exception as exc:
            modes[mode] = {"error": str(exc), "stderr": external["stderr"][-1000:]}
    comparison = {}
    inline_cases = {case["name"]: case for case in modes.get("inline", {}).get("cases", [])}
    process_cases = {case["name"]: case for case in modes.get("process", {}).get("cases", [])}
    for name in sorted(set(inline_cases) & set(process_cases)):
        left = inline_cases[name]["rows"]
        right = process_cases[name]["rows"]
        comparable_left = [
            {key: value for key, value in row.items() if key not in {"wall_ms"}} for row in left
        ]
        comparable_right = [
            {key: value for key, value in row.items() if key not in {"wall_ms"}} for row in right
        ]
        comparison[name] = {
            "exact_status_body_header_parity": comparable_left == comparable_right,
            "inline": comparable_left,
            "process": comparable_right,
        }
    return {"modes": modes, "comparison": comparison}


def measure_conversions(args, tempdir: Path) -> dict:
    fixtures = fixture_inputs(tempdir)
    rows = []
    failures = []
    matrix = selected_matrix(args.workloads)
    for family, target in matrix:
        input_path = fixtures[family]["path"]
        for mode in ("inline", "process"):
            for cold_index in range(args.cold_repeats):
                workdir = tempdir / "conversions" / f"{family}-{target}" / mode / f"cold-{cold_index}"
                external = run_timed(
                    conversion_child_command(
                        mode=mode,
                        kind="cold",
                        family=family,
                        target=target,
                        input_path=input_path,
                        workdir=workdir,
                        count=1,
                        prime=False,
                    ),
                    env=base_env(
                        {
                            "CONVERSION_ISOLATION": mode,
                            "BENCHMARK_INSTRUMENT_CONVERSION": f"{family},{target}"
                            if mode == "process"
                            else "",
                        }
                    ),
                    timeout=args.child_timeout,
                )
                try:
                    child = last_json(external["stdout"])
                    rows.extend(merge_conversion_record(child, external))
                except Exception as exc:
                    failures.append(
                        {
                            "family": family,
                            "target": target,
                            "mode": mode,
                            "kind": "cold",
                            "error": str(exc),
                            "stderr": external["stderr"][-1000:],
                            "returncode": external.get("returncode"),
                        }
                    )
            workdir = tempdir / "conversions" / f"{family}-{target}" / mode / "warm"
            external = run_timed(
                conversion_child_command(
                    mode=mode,
                    kind="warm",
                    family=family,
                    target=target,
                    input_path=input_path,
                    workdir=workdir,
                    count=args.warm_repeats,
                    prime=True,
                ),
                env=base_env(
                    {
                        "CONVERSION_ISOLATION": mode,
                        "BENCHMARK_INSTRUMENT_CONVERSION": f"{family},{target}" if mode == "process" else "",
                    }
                ),
                timeout=args.child_timeout + args.warm_repeats * 30,
            )
            try:
                child = last_json(external["stdout"])
                rows.extend(merge_conversion_record(child, external))
            except Exception as exc:
                failures.append(
                    {
                        "family": family,
                        "target": target,
                        "mode": mode,
                        "kind": "warm",
                        "error": str(exc),
                        "stderr": external["stderr"][-1000:],
                        "returncode": external.get("returncode"),
                    }
                )
    for row in rows:
        if row.get("ok") and row.get("output_path"):
            row["artifact_validation"] = validate_artifact(Path(row["output_path"]), row["extension"])
    return {
        "fixtures": fixtures,
        "matrix_size": len(matrix),
        "cold_repeats": args.cold_repeats,
        "warm_repeats": args.warm_repeats,
        "rows": rows,
        "summary": summarize_conversion_rows(rows),
        "canonical_parity": conversion_parity(rows),
        "artifact_validation_counts": {
            value: sum(1 for row in rows if row.get("artifact_validation") == value)
            for value in sorted({row.get("artifact_validation", "missing") for row in rows})
        },
        "failures": failures,
    }


def meminfo_totals(path: Path | None = None) -> dict:
    """Read total RAM and swap from Linux meminfo without failing off Linux."""
    path = path or Path("/proc/meminfo")
    totals = {"total_ram_bytes": None, "total_swap_bytes": None}
    fields = {"MemTotal": "total_ram_bytes", "SwapTotal": "total_swap_bytes"}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return totals
    for line in lines:
        key, _, rest = line.partition(":")
        if key not in fields:
            continue
        parts = rest.split()
        if len(parts) < 2 or parts[1].lower() != "kb":
            continue
        try:
            totals[fields[key]] = int(parts[0]) * KIB
        except ValueError:
            continue
    return totals


def _cgroup_directory(root: Path, cgroup_path: str) -> Path:
    parts = [part for part in cgroup_path.split("/") if part not in {"", ".", ".."}]
    return root.joinpath(*parts) if parts else root


def _cgroup_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _cgroup_bytes_value(path: Path) -> dict:
    raw = _cgroup_text(path)
    if raw is None or raw == "max":
        return {"raw": raw, "bytes": None}
    try:
        return {"raw": raw, "bytes": int(raw)}
    except ValueError:
        return {"raw": raw, "bytes": None}


def _cgroup_key_values(path: Path) -> dict:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    values = {}
    for line in lines:
        parts = line.split()
        if len(parts) != 2:
            continue
        try:
            values[parts[0]] = int(parts[1])
        except ValueError:
            continue
    return values


def _cgroup_int(path: Path) -> int | None:
    raw = _cgroup_text(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _record_cgroup_bytes(info: dict, directory: Path, pairs: tuple[tuple[str, str], ...]) -> None:
    for key, filename in pairs:
        value = _cgroup_bytes_value(directory / filename)
        info[f"{key}_raw"] = value["raw"]
        info[f"{key}_bytes"] = value["bytes"]


def cgroup_memory_info(cgroup_root: Path | None = None, proc_cgroup_path: Path | None = None) -> dict:
    """Capture the process memory cgroup state for v2 or v1 when Linux exposes it."""
    cgroup_root = cgroup_root or Path("/sys/fs/cgroup")
    proc_cgroup_path = proc_cgroup_path or Path("/proc/self/cgroup")
    try:
        lines = proc_cgroup_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {
            "version": None,
            "path": None,
            "available": False,
            "error": "cgroup membership unreadable",
        }

    v2_path = None
    v1_path = None
    for line in lines:
        fields = line.strip().split(":", 2)
        if len(fields) != 3:
            continue
        hierarchy, controllers, path = fields
        if hierarchy == "0" and controllers == "":
            v2_path = path
        elif "memory" in controllers.split(","):
            v1_path = path

    # A unified hierarchy can coexist with a v1 memory controller. In
    # that case the explicit memory membership, not the generic v2 entry,
    # identifies the hierarchy that actually supplies the memory evidence.
    if v2_path is not None and v1_path is None:
        directory = _cgroup_directory(cgroup_root, v2_path)
        info = {"version": 2, "path": v2_path, "available": directory.is_dir()}
        if not info["available"]:
            return info
        _record_cgroup_bytes(
            info,
            directory,
            (
                ("memory_max", "memory.max"),
                ("memory_current", "memory.current"),
                ("memory_peak", "memory.peak"),
                ("memory_swap_max", "memory.swap.max"),
                ("memory_swap_current", "memory.swap.current"),
            ),
        )
        info["events"] = _cgroup_key_values(directory / "memory.events")
        info["stat"] = _cgroup_key_values(directory / "memory.stat")
        info["available"] = (
            info["memory_max_raw"] == "max"
            or any(value is not None for key, value in info.items() if key.endswith("_bytes"))
            or bool(info["events"] or info["stat"])
        )
        return info

    if v1_path is not None:
        directory = _cgroup_directory(cgroup_root / "memory", v1_path)
        info = {"version": 1, "path": v1_path, "available": directory.is_dir()}
        if not info["available"]:
            return info
        _record_cgroup_bytes(
            info,
            directory,
            (
                ("memory_limit", "memory.limit_in_bytes"),
                ("memory_usage", "memory.usage_in_bytes"),
                ("memory_max_usage", "memory.max_usage_in_bytes"),
                ("memory_memsw_limit", "memory.memsw.limit_in_bytes"),
                ("memory_memsw_usage", "memory.memsw.usage_in_bytes"),
            ),
        )
        info["failcnt"] = _cgroup_int(directory / "memory.failcnt")
        info["oom_control"] = _cgroup_key_values(directory / "memory.oom_control")
        info["stat"] = _cgroup_key_values(directory / "memory.stat")
        info["available"] = (
            any(value is not None for key, value in info.items() if key.endswith("_bytes"))
            or info["failcnt"] is not None
            or bool(info["oom_control"] or info["stat"])
        )
        return info

    return {"version": None, "path": None, "available": False, "error": "no memory cgroup entry"}


def package_versions() -> dict:
    from importlib import metadata

    names = [
        "Flask",
        "gunicorn",
        "pillow",
        "pillow-heif",
        "pypdfium2",
        "openpyxl",
        "xhtml2pdf",
        "python-docx",
        "pypdf",
        "nh3",
        "Markdown",
        "rapidocr",
        "onnxruntime",
        "numpy",
        "pytest",
    ]
    result = {}
    for name in names:
        try:
            result[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            result[name] = None
    return result


def environment_info() -> dict:
    cpu_model = ""
    try:
        for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
            if line.lower().startswith(("model name", "cpu part")):
                cpu_model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    memory = meminfo_totals()
    memory["cgroup"] = cgroup_memory_info()
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python_version": sys.version.replace("\n", " "),
        "python_executable": sys.executable,
        "cpu_count": os.cpu_count(),
        "cpu_model_or_part": cpu_model,
        "memory": memory,
        "conversion_resource_environment": {
            name: os.environ.get(name) for name in CONVERSION_RESOURCE_ENV_VARS
        },
        "package_versions": package_versions(),
        "environment_controls": {
            "PYTHONDONTWRITEBYTECODE": "1 in benchmark children",
            "CONVERSION_ISOLATION": "explicitly inline or process per measurement",
        },
    }


def git_head() -> str:
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()  # noqa: S603,S607


def orchestrate(args) -> dict:
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="321convert-coldbench-") as temp:
        tempdir = Path(temp)
        evidence = {
            "schema": SCHEMA,
            "created_unix": time.time(),
            "git_head_at_start": git_head(),
            "environment": environment_info(),
            "python_launch": measure_python_launch(args),
            "imports": measure_imports(args),
            "process_probe": measure_process_probe(args),
            "route_probe_in_process": measure_route_probe(args),
            "servers": measure_servers(args),
            "conversions": measure_conversions(args, tempdir),
            "error_parity": measure_error_parity(args),
        }
        evidence["benchmark_wall_s"] = round(time.perf_counter() - started, 3)
    return evidence


def positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid positive integer: {value!r}") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("value must be a positive integer")
    return parsed


def positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid positive number: {value!r}") from exc
    if parsed <= 0 or not math.isfinite(parsed):
        raise argparse.ArgumentTypeError("value must be a finite positive number")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        default=str(Path(tempfile.gettempdir()) / "321convert-cold-start-benchmark.json"),
    )
    parser.add_argument("--import-repeats", type=positive_int, default=7)
    parser.add_argument("--process-probe-repeats", type=positive_int, default=5)
    parser.add_argument("--inner-process-repeats", type=positive_int, default=10)
    parser.add_argument("--server-repeats", type=positive_int, default=5)
    parser.add_argument("--route-repeats", type=positive_int, default=25)
    parser.add_argument("--cold-repeats", type=positive_int, default=3)
    parser.add_argument("--warm-repeats", type=positive_int, default=5)
    parser.add_argument("--error-repeats", type=positive_int, default=2)
    parser.add_argument("--child-timeout", type=positive_float, default=150)
    parser.add_argument(
        "--workloads",
        default=None,
        help="comma-separated family->target selectors; default is the complete advertised matrix",
    )
    parser.add_argument("--quick", action="store_true", help="small smoke run for harness development")

    child = parser.add_argument_group("internal child modes")
    child.add_argument(
        "--child-import",
        choices=[
            "noop",
            "registry",
            "flask",
            "conversions",
            "preload",
            "preload_breakdown",
            "app",
            "ocr_engine",
        ],
    )
    child.add_argument("--child-routes", action="store_true")
    child.add_argument("--child-conversion", action="store_true")
    child.add_argument("--child-process-probe", action="store_true")
    child.add_argument("--child-error-parity", action="store_true")
    child.add_argument("--mode", choices=["inline", "process"], default="process")
    child.add_argument("--kind", choices=["cold", "warm"], default="cold")
    child.add_argument("--family")
    child.add_argument("--target")
    child.add_argument("--input")
    child.add_argument("--workdir")
    child.add_argument("--count", type=positive_int, default=1)
    child.add_argument("--prime", action="store_true")
    child.add_argument("--repeats", type=positive_int, default=25)
    child.add_argument("--inner-repeats", type=positive_int, default=10)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.quick:
        args.import_repeats = 2
        args.process_probe_repeats = 1
        args.inner_process_repeats = 2
        args.server_repeats = 1
        args.route_repeats = 2
        args.cold_repeats = 1
        args.warm_repeats = 1
        args.error_repeats = 1
        if args.workloads is None:
            args.workloads = "image->jpg,pdf->txt,text->html"
    if args.child_import:
        child_import_probe(args)
        return 0
    if args.child_routes:
        child_routes(args)
        return 0
    if args.child_process_probe:
        child_process_probe(args)
        return 0
    if args.child_error_parity:
        child_error_parity(args)
        return 0
    if args.child_conversion:
        missing = [name for name in ("family", "target", "input", "workdir") if not getattr(args, name)]
        if missing:
            parser.error(f"missing conversion child arguments: {', '.join(missing)}")
        child_conversion(args)
        return 0

    selected_matrix(args.workloads)
    evidence = orchestrate(args)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(evidence, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps({"output": str(output), "benchmark_wall_s": evidence["benchmark_wall_s"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# Scoped report: synthetic-conversion throughput and resource proxies

Date: 2026-12-10 (independent-review rerun; initial measurement draft: 2026-12-02)
Scope: offline, generated image/document/spreadsheet inputs; sequential conversions through
`core.runner`; unchanged conversion options and safety limits. This is not a power measurement
and not a whole-system performance guarantee.

## Baseline, related work, and boundary

- Original default-branch starting commit: `431ec61b0e43d6fe06f2e65cff994ea0734608f9`.
- Current default-branch commit used for the independent-review rebase:
  `9c5435055aa92877531bcbf3d48d44ddc23b0d77` (merged PR #62). That merge changed exception
  reporting in `conversions/documents.py` and `conversions/pdf.py` and added regression tests;
  it did not change conversion limits, output options, or the synthetic fixtures' measured happy-path behavior.
- Measurement harness head for the reproduced run below: `a028a1053d83066357a5bab53556a5bbd6dde57c`.
  Later commits in this pull request update this report only.
- `git diff --name-only origin/master...HEAD` contains the benchmark, its unit tests, and this
  report; production conversion code, shared test plumbing, CI and `.github` are unchanged.
- Merged fixes read: #22 (`c78a4b1ff5e88b5e9038b9b3a1bbc8520887eb6d`), #23
  (`7bfa441387eccae680e83da540406f73088e3485`), #24
  (`55d7c43a659a76049749a2cd9f46d7a1c4fc557b`), readiness audit #28
  (`431ec61b0e43d6fe06f2e65cff994ea0734608f9`), and exception-reporting PR #62
  (`9c5435055aa92877531bcbf3d48d44ddc23b0d77`). Those changes establish the current memory,
  allocator, isolation, OCR, exception-reporting and suite baseline but do not contain a synthetic
  warm-workload CPU/throughput/output-size tradeoff report.
- Open pull requests were checked again on 2026-12-10. None of the open branches touches
  `scripts/benchmark_conversion_energy.py`, `tests/test_benchmark_conversion_energy.py` or this
  report. The closest overlaps are:
  - #57 / issue #31, cold-start/allocation cost, including Flask startup, lazy imports, process
    launch, RSS, hashes, error parity, and startup feasibility.
  - #56 / issue #34, package footprint, startup imports, and optional-dependency impact.
  - #55 / issue #32, worker interruption and temporary-output cleanup.
  Those boundaries remain distinct but partly overlapping. In particular, #57 measures broad
  small-fixture warm latency, process-child CPU/RSS, output bytes, and canonical parity across the
  registry. It does not focus on sequential throughput per second or the high-frequency synthetic
  image codec size/CPU tradeoff. This report therefore does not duplicate the broad startup matrix:
  it records runner startup only enough to separate cold startup from steady-state work, then
  focuses on the narrower sequential warm-throughput and codec/document workload comparison below.

## Environment and power-counter check

Host: Linux 7.0.0-1018-aws, aarch64, 4 logical CPUs, Python 3.12.3. Package versions in the
reproduced run: Flask 3.1.3, gunicorn 27.0.1, pillow 13.0.0, pillow-heif 1.9.0, pypdfium2 5.15.2,
openpyxl 3.1.5, xhtml2pdf 0.2.29, python-docx 1.2.0, pypdf 7.3.1, reportlab 5.1.3, nh3 0.3.8,
Markdown 3.11.4, rapidocr 3.10.0, onnxruntime 1.32.0. ReportLab is included because the harness
uses it directly to generate the PDF fixtures.

No real power counter was locally available:

```sh
ls /sys/class/powercap | wc -l   # 0
perf stat -e power/energy-cores/ -- true
# Bad event or PMU; unable to find PMU or event on a PMU of 'power'
```

Therefore CPU time and resident-set high-water marks below are explicitly labeled proxies for
resource use. They are not energy, power, cost, or carbon measurements.

## Method

The repeatable harness is `scripts/benchmark_conversion_energy.py`. It generates all inputs in
a temporary directory, invokes `core.runner.run`, and does not use network services, accounts,
secrets, live marketplaces, or user data. It compares:

- `inline-cold` / `inline-warm`: debug in-process execution in fresh worker interpreters. The
  warm case performs one unmeasured priming conversion first. CPU deltas are exact
  `resource.getrusage(RUSAGE_SELF)` deltas for the measured conversion process.
- `process-cold` / `process-warm`: production-style isolated child-process execution using the
  Linux forkserver. The warm case calls `runner.warm_up()` before measured conversions. Child CPU
  and child max RSS are collected after reaping the forkserver. The per-conversion child CPU
  column subtracts a separately measured warm-up control and is therefore an approximation, not
  an exact per-child attribution.

Unchanged limits recorded in the benchmark JSON include `CONVERSION_TIMEOUT=90.0`,
`CONVERSION_MEMORY_BYTES=268435456`, `MAX_CONCURRENT_CONVERSIONS=2`,
`MAX_IMAGE_PIXELS=40000000`, `MAX_FRAMES=300`, `MAX_ANIMATION_PIXELS=120000000`,
`MAX_PDF_PAGES=300`, `MAX_PDF_RENDER_PAGES=50`, `PDF_RENDER_SCALE=2.0`,
`MAX_SPREADSHEET_CELLS=500000`, `MAX_PDF_TABLE_ROWS=2000`, and `MAX_OUTPUT_BYTES=78643200`.
Image quality remained the registry default 82. No resize, timeout, memory, concurrency, or
feature flag was changed.

The harness rejects zero and negative repetition counts before starting workers. The fleet VM's
injected `TMPDIR` was too long for multiprocessing's AF_UNIX forkserver socket, so the exact
reproduction command below sets `TMPDIR=/tmp/321convert-tmp`. That is an environment workaround,
not a conversion-code change.

Fixture bytes and SHA-256 values (all generated deterministically):

| Fixture | Bytes | SHA-256 |
|---|---:|---|
| `animated.gif` | 3508 | `c1d47181090c8c3a6f2a0fe375d495bd848be95d516b2ff1aef4e3a3d21745a4` |
| `mixed.txt` | 12720 | `e9875d833a339827b501d8f3b5a84eac19f154cc9340a81ba5104f9f6603a350` |
| `noise.png` | 739272 | `2f0cd37ca09074533bda30265a03c23af5d89a35cf89bb5a4e7c4db7e689f36e` |
| `one-page.pdf` | 1369 | `d5fd4c0b66a14746360050ab34c89ea14313b826f4600687ff0dfdbd5beaa8b3` |
| `sample.docx` | 83941 | `c5cb04243c484b128ed963dfa11c8297439f7c00cf591670994ab6b4f44d5e29` |
| `table.xlsx` | 11669 | `690db0709fec78a10739414a88c47f7c6658e0175eeefa34bb1a7d1b8f121228` |
| `two-page.pdf` | 1828 | `79656c0c3af276f2b5f76472b35e2644be624c495cbc0e81f12686f6a30a22fe` |

The final run used the default repetitions: 3 independent cold measurements per mode plus 5 warm
measurements per mode for each of 9 workloads. That is 72 worker runs and 144 measured conversions
(plus unmeasured priming/control work). The harness exit status was 0; all 72 retained output
artifacts validated.

## Startup separated from warm work

Median wall latency, with min–max ranges. `inline-cold` includes lazy library loading in a fresh
interpreter. `process-cold` includes forkserver startup for the first conversion. These cold
numbers are included only to separate startup from warm workload; issue #31 owns the broader
startup-layer question.

| Workload | Inline cold ms, n=3 | Process cold first ms, n=3 | Inline warm ms, n=5 | Process warm ms, n=5 |
|---|---:|---:|---:|---:|
| `animation-webp` | 82.42 (82.22–83.51) | 776.82 (773.89–807.27) | 19.56 (19.37–19.77) | 85.38 (84.62–87.46) |
| `docx-pdf` | 954.08 (920.06–967.72) | 1349.84 (1329.63–1358.86) | 234.01 (227.01–242.32) | 652.03 (630.07–687.93) |
| `image-avif` | 418.52 (418.15–532.70) | 1165.31 (1122.91–1189.84) | 379.11 (337.99–478.68) | 433.28 (430.88–445.73) |
| `image-jpg` | 88.80 (85.71–94.15) | 798.58 (795.95–807.64) | 23.04 (22.84–23.06) | 93.03 (90.23–99.64) |
| `image-webp` | 165.90 (157.98–169.56) | 893.46 (857.63–897.70) | 97.12 (96.98–97.22) | 162.91 (161.89–164.59) |
| `pdf-png` | 119.53 (117.18–120.00) | 802.33 (801.24–802.48) | 69.32 (69.09–69.77) | 115.12 (114.56–118.20) |
| `pdf-txt` | 105.44 (104.79–106.75) | 748.28 (727.79–755.18) | 2.28 (2.17–2.46) | 38.64 (37.85–39.75) |
| `text-pdf` | 990.15 (980.25–1049.56) | 1400.43 (1379.65–1451.85) | 288.98 (281.61–329.75) | 709.15 (662.65–755.67) |
| `xlsx-csv` | 208.28 (208.11–212.36) | 785.44 (766.70–808.68) | 32.11 (31.52–51.34) | 71.31 (70.31–72.89) |

The process warm-up control was measured three times: wall 739.0, 719.7 and 722.4 ms; child CPU
934.4, 907.8 and 906.9 ms; child max RSS 92896–93488 KiB (about 90.7–91.3 MiB). This is the one-time
forkserver preload cost in this harness, not a per-conversion steady-state cost.

## Warm throughput, latency, CPU proxy, and output size

All values are sequential single-client measurements. `inline` is the test/debug mode and is not
a proposed production configuration; it is shown to separate conversion work from process-isolation
cost. Estimated process child CPU subtracts the median control above and should be read as an
approximate CPU-time proxy.

| Workload | Output bytes | Inline warm ms | Inline CPU ms | Inline conv/s | Process warm ms | Process conv/s | Process/inline latency | Est. process child CPU ms/conv |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `animation-webp` | 6132 | 19.56 | 19.56 | 51.05 | 85.38 | 11.68 | 4.37x | 92.01 |
| `docx-pdf` | 130413 | 234.01 | 234.01 | 4.27 | 652.03 | 1.53 | 2.79x | 653.71 |
| `image-avif` | 196704 | 379.11 | 883.08 | 2.57 | 433.28 | 2.29 | 1.14x | 984.35 |
| `image-jpg` | 175930 | 23.04 | 22.91 | 43.49 | 93.03 | 10.57 | 4.04x | 104.51 |
| `image-webp` | 179680 | 97.12 | 97.12 | 10.30 | 162.91 | 6.13 | 1.68x | 169.88 |
| `pdf-png` | 16967 | 69.32 | 69.33 | 14.42 | 115.12 | 8.65 | 1.66x | 117.74 |
| `pdf-txt` | 51 | 2.28 | 2.28 | 433.00 | 38.64 | 25.83 | 16.94x | 37.11 |
| `text-pdf` | 36957 | 288.98 | 288.16 | 3.38 | 709.15 | 1.43 | 2.45x | 729.28 |
| `xlsx-csv` | 8617 | 32.11 | 32.09 | 27.87 | 71.31 | 14.00 | 2.22x | 81.36 |

Observations limited to this host and these fixtures:

1. Process isolation has a mostly fixed latency/throughput cost. It is largest for very small work
   (`pdf-txt`: 38.64 ms versus 2.28 ms inline, 16.94x) and small image jobs (`image-jpg`: 4.04x,
   `animation-webp`: 4.37x). For the multithreaded AVIF job the ratio is 1.14x because conversion
   work dominates. This supports keeping the reliability/throughput tradeoff explicit; it does not
   support weakening isolation.
2. For the high-frequency 640x480 synthetic image at unchanged quality 82, JPEG produced 175930
   bytes in 22.91 ms warm CPU time, WebP produced 179680 bytes in 97.12 ms CPU time, and AVIF
   produced 196704 bytes in 883.08 ms CPU time. AVIF CPU time exceeded wall time (about 2.33 CPU
   seconds per wall second), showing multithreaded native work. WebP and AVIF were both larger and
   more CPU-costly for this particular input; no general compression or energy conclusion follows
   for photographs or flatter images.
3. PDF generation is the largest measured single-threaded warm workload: `text-pdf` used 288.16 ms
   CPU and `docx-pdf` 234.01 ms CPU inline, with process-mode medians of 709.15 ms and 652.03 ms.
4. Very small conversions are dominated by isolation overhead rather than conversion work. This is
   expected from the design and is the cost of the documented process-isolation boundary.

## Memory proxy

Linux `ru_maxrss` is a process high-water mark, not a precise allocation measurement. In process
mode it also includes the preloaded forkserver/worker memory and shared pages as accounted per
process. Values below are per-process high-water marks for this harness, not total concurrent
process-tree memory, not additive memory use and not energy.

| Workload | Inline warm maxRSS MiB | Process warm max child RSS MiB |
|---|---:|---:|
| `animation-webp` | 58.6 | 90.5 |
| `docx-pdf` | 155.1 | 133.6 |
| `image-avif` | 58.6 | 90.2 |
| `image-jpg` | 58.6 | 90.2 |
| `image-webp` | 58.6 | 90.3 |
| `pdf-png` | 58.6 | 89.6 |
| `pdf-txt` | 58.6 | 91.3 |
| `text-pdf` | 128.4 | 132.7 |
| `xlsx-csv` | 58.6 | 89.6 |

Simple codec/text-extraction cases stayed near the interpreter/library footprint. PDF generation
raised the high-water mark substantially. No memory-limit failure occurred for these fixtures, but
these RSS values cannot be compared directly with the unchanged 256 MiB `CONVERSION_MEMORY_BYTES`
control: that control bounds additional private writable memory, while `ru_maxrss` is total resident
high-water memory including interpreter/library state. This finite sample does not prove that all
inputs stay within their resource controls.

## Output parity at unchanged limits

`canonical` means exact bytes for non-PDF outputs. For PDFs it means exact bytes after normalizing
only the volatile document `/ID` and creation/modification timestamp fields; font data, page
content, object structure and output length were otherwise unchanged. The normalization is a
benchmark comparison step only, not a code change.

| Workload | Output bytes | Exact hash variants | Canonical hash variants | Canonical SHA-256 |
|---|---:|---:|---:|---|
| `animation-webp` | 6132 | 1 | 1 | `c9211b4e367b414fa12f50ddd37d3615a01937f40d2fdec17e21698fe004bf0a` |
| `docx-pdf` | 130413 | 16 | 1 | `81aa36d491440caa1c1f7403f91941cebb231d571b5d3a3e9a7cc8e48a13d7c3` |
| `image-avif` | 196704 | 1 | 1 | `7e885b322574df419acfee9046c0e8075fed9a55e4539d61f9156d797d01d362` |
| `image-jpg` | 175930 | 1 | 1 | `53d3992374fb508fda060d1b281ca88d29c578ea67d7f046f69a558d4d94f594` |
| `image-webp` | 179680 | 1 | 1 | `8b7e86d8857173d2596b20e2cda47707be6c097aaa5f478ecc312f1808881d18` |
| `pdf-png` | 16967 | 1 | 1 | `693f36d6114232edccf1eca9600cbc06247d76db4eab1b1e8be0a6409fdd25d2` |
| `pdf-txt` | 51 | 1 | 1 | `ce4633bbdcb930841b8cbc4d62ca2e7ca1ac2d4376b2a07e8c17fe740abefaf1` |
| `text-pdf` | 36957 | 16 | 1 | `fddb20241115e8419252b33a8e8512659b4da21439d96f5a665adcd14093ba31` |
| `xlsx-csv` | 8617 | 1 | 1 | `aa9c81251ebb8e53d8800618e2a71a18f8843d78c9574f934c741e6315779aa7` |

Every workload had exactly one canonical output form across inline/process and cold/warm execution.
The 16 exact PDF hash variants are explained by one unique random `/ID` per measured PDF plus time
variation; after normalizing those volatile fields the bytes were identical. Artifact validation
additionally opened PDFs with pypdf, opened images with Pillow, and decoded text/CSV outputs; 72/72
checks passed.

## Evidence-backed next experiment

Do not claim an energy saving from this run: no power counter existed, and the codec results are
specific to one high-frequency synthetic image. The useful next experiment is a controlled codec
frontier study, not an immediate production change:

1. Generate a small offline corpus with distinct image classes: flat color, gradients, low-frequency
   photo-like texture, high-frequency noise, transparency, and animation.
2. At unchanged upload/pixel/frame/memory/timeout limits, sweep JPEG/WebP/AVIF/HEIC at the current
   quality 82 plus explicitly experimental quality settings, recording CPU-time, wall time, output
   bytes, canonical parity across inline/process, and a visual-quality metric against the source.
3. Repeat at least seven warm iterations per cell on this aarch64 host and in a Render-shaped
   512 MiB/one-CPU offline container. Measure whether native codec thread behavior changes CPU-time
   per accepted output byte without unacceptable latency.
4. Only after that evidence exists should the owner decide whether any user-visible default,
   threading policy, or resource policy should change. Changing codec defaults, quality, isolation,
   concurrency, memory caps, deployment, or pricing/limits is owner-gated.

## Verification evidence

Commands run on the baseline/setup path:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m conversions.ocr_models
```

Current default branch `9c5435055aa92877531bcbf3d48d44ddc23b0d77` before the review changes,
with `TMPDIR=/tmp/321convert-tmp` for the process-isolation tests:

```sh
.venv/bin/ruff check .
# All checks passed!
.venv/bin/ruff format --check .
# 44 files already formatted
.venv/bin/pytest -q
# 337 passed, 2 skipped, 16 deselected in 20.89s
.venv/bin/pytest -m e2e -q
# 16 passed, 339 deselected, 1 warning in 8.16s
```

Benchmark reproduction command and result on the rebased, hardened harness:

```sh
/usr/bin/time -v env TMPDIR=/tmp/321convert-tmp \
  .venv/bin/python scripts/benchmark_conversion_energy.py \
  --output /tmp/pr44-review/conversion-benchmark-final.json
# exit status 0; elapsed 1:29.20; harness max RSS 158848 KiB
# 72 worker runs, 144 measured conversions, 72/72 artifact checks passed
```

Representative edge cases independently verified outside the full-suite count:

```sh
.venv/bin/pytest -q \
  tests/test_images.py::test_bomb_png_rejected \
  tests/test_images.py::test_truncated_jpeg_rejected \
  tests/test_images.py::test_psd_rejected \
  tests/test_images.py::test_jpeg_named_png_still_converts \
  tests/test_images.py::test_location_and_device_metadata_never_survive \
  tests/test_images.py::test_animation_too_large_keeps_first_frame \
  tests/test_images.py::test_max_dimension_below_minimum_rejected \
  tests/test_pdf.py::test_user_password_pdf_rejected \
  tests/test_pdf.py::test_blank_pdf_notes_no_text \
  tests/test_pdf.py::test_pdf_render_page_cap \
  tests/test_pdf.py::test_pdf_page_limit \
  tests/test_spreadsheets.py::test_formula_strings_neutralized \
  tests/test_spreadsheets.py::test_default_csv_sheet_is_first_not_active \
  tests/test_spreadsheets.py::test_chart_sheet_first_still_converts_to_csv \
  tests/test_spreadsheets.py::test_chart_sheet_by_name_is_a_clear_422 \
  tests/test_spreadsheets.py::test_csv_to_xlsx_keeps_codes_and_long_numbers_exact \
  tests/test_spreadsheets.py::test_binary_csv_rejected \
  tests/test_documents.py::test_damaged_docx_rejected \
  tests/test_documents.py::test_html_to_pdf_no_network_no_scripts \
  tests/test_documents.py::test_binary_text_rejected \
  tests/test_security.py::test_zip_slip_xlsx_rejected \
  tests/test_security.py::test_archive_bomb_rejected \
  tests/test_security.py::test_damaged_pdf_no_parser_leak \
  tests/test_security.py::test_no_temp_dirs_left \
  tests/test_api.py::test_output_size_cap
# 33 passed in 2.26s
```

Review-added harness edge-case tests:

```sh
.venv/bin/pytest -q tests/test_benchmark_conversion_energy.py
# 5 passed in 0.05s
```

Those tests cover zero and negative `--cold-repetitions` / `--warm-repetitions` inputs and the
presence of the ReportLab version in the measurement evidence. Both cases failed before the
review fix (`DID NOT RAISE SystemExit` four times and `KeyError: 'reportlab'`).

Normal offline production-shaped entry point, using the Procfile arguments with the venv's
`gunicorn` executable:

```sh
.venv/bin/gunicorn --workers 1 --threads 4 --timeout 150 --graceful-timeout 30 \
  --max-requests 1000 --max-requests-jitter 100 --limit-request-line 4094 \
  --limit-request-fields 50 --access-logfile - \
  --access-logformat '%(h)s "%(r)s" %(s)s %(b)s %(M)sms' app:app
.venv/bin/python scripts/smoke_service.py --base-url http://127.0.0.1:8000
# image, HEIC roundtrip, text/DOCX/HTML/Markdown/spreadsheet PDFs, CSV/XLSX roundtrip,
# bad-extension 400, image OCR, two-page scanned-PDF TXT/DOCX OCR, three concurrent requests,
# and a final ordinary image conversion all passed
# All service probes passed; health stayed stable.
```

Final-tree verification:

```sh
.venv/bin/ruff check .
# All checks passed!
.venv/bin/ruff format --check .
# 47 files already formatted
.venv/bin/pytest -q
# 342 passed, 2 skipped, 16 deselected in 21.45s
.venv/bin/pytest -m e2e -q
# first final-tree run: 16 passed, 344 deselected, 1 warning in 6.85s
```

A repeat browser run on the rebased head exposed the intermittent pre-existing failure
`tests/e2e/test_ui.py::test_keyboard_reaches_drop_zone[chromium]` (15 passed, 1 failed,
344 deselected). The same test also failed in a clean `origin/master` archive without this
pull request's files (15 passed, 1 failed, 339 deselected), after an earlier default-branch
run had passed. It is therefore an intermittent baseline browser-test failure, not a new
failure introduced by this diff; this report does not change frontend or browser-test code.

The two skipped tests are spawn-platform tests that do not run on this Linux forkserver host.
Browser end-to-end tests ran locally against the loopback test server. Docker/Render cgroup
verification and live deployment are outside this isolated copy.

## Remaining uncertainty

- Results are for one virtualized aarch64 host and one run. CPU frequency, noisy neighbors, kernel,
  library versions, and architecture can change absolute values.
- Sequential throughput was measured; concurrent throughput at the unchanged local cap of 2 was not
  part of this finite scope. The smoke test did verify that concurrent ordinary/OCR requests complete.
- Process child CPU per conversion is approximate because the forkserver cannot be reaped for a
  baseline without destroying its warm state; the report subtracts a matched warm-up control.
- RSS high-water marks include interpreter/library state and shared pages as accounted by Linux;
  they are not exact conversion allocations or total concurrent process-tree memory.
- OCR energy/throughput was not part of the benchmark matrix. OCR correctness was exercised by the
  offline smoke entry point, but no OCR performance conclusion is made.
- These generated fixtures do not represent all user images or documents. In particular, the image
  codec byte/CPU ordering may reverse for natural or flatter images.

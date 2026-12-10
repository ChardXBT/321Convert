# Dependency load and package-size budget by converter family

Scoped reverification for issue #34, measured on `master` at
`431ec61b0e43d6fe06f2e65cff994ea0734608f9` (merge of PR #28) plus the two
small fixes described below. Environment: Linux x86_64, Python 3.12.3,
`pip install -r requirements.txt` resolving to Flask 3.1.3, gunicorn 27.0.1,
Pillow 13.0.0, pillow-heif 1.9.0, pypdfium2 5.15.2, openpyxl 3.1.5,
xhtml2pdf 0.2.29, python-docx 1.2.0, pypdf 7.2.0, nh3 0.3.8, Markdown 3.11.4,
rapidocr 3.10.0, onnxruntime 1.32.0 (50 distributions). Reproduce the
footprint table with `python scripts/check_dependency_budget.py` inside that
environment; the import probes are pinned as tests in
`tests/test_dependency_load.py` (driver: `tests/dependency_probe.py`).

Adjacent open issues checked: #31 (cold-start/allocation *timing* — this
report covers dependency *footprint* and import *surface*, not latency),
#35 (test-suite feedback loop), #29/#40 (format/option parity). None cover
the package-size or absent-backend boundary measured here.

## Tracked package footprint

`git ls-files` totals 76 files / ~13.6 MB; `conversions/fonts/` is ~13.0 MB
of that (six TTF faces plus three licence files). The rest of the repo is
code, templates and docs — under 1 MB.

Installed Python footprint, per `requirements.txt` root (closure = the root
plus every dependency pip would install for it, shared deps counted in each
root's closure but once in the union):

| root | family | dists | closure MiB |
| --- | --- | ---: | ---: |
| rapidocr==3.10.0 | ocr | 16 | 224.0 |
| onnxruntime<2,>=1.20 | ocr | 5 | 125.3 |
| xhtml2pdf<1,>=0.2.26 | documents | 13 | 51.5 |
| pillow-heif<2,>=1.1.0 | image | 2 | 37.3 |
| pypdf[crypto]<8,>=7.0.0 | pdf | 4 | 19.9 |
| python-docx<2,>=1.1.2 | documents | 3 | 14.6 |
| pypdfium2<6,>=5.0.0 | pdf | 1 | 8.9 |
| Flask<4,>=3.1.1 | web | 7 | 4.7 |
| nh3<1,>=0.2.18 | documents | 1 | 2.6 |
| gunicorn<28,>=27.0.1 | web | 1 | 2.0 |
| openpyxl<4,>=3.1.5 | spreadsheet | 2 | 2.0 |
| pillow<14,>=12.2.0 | image | 1 | 21.9 |
| Markdown<4,>=3.7 | documents | 1 | 0.7 |
| **union (all roots)** | | **49** | **372.2** |

The OCR stack dominates: removing just the `rapidocr`/`onnxruntime` roots
shrinks the union from 49 dists / 372.2 MiB to 32 dists / 106.4 MiB — the OCR
closure adds ~266 MiB (~71% of the production footprint), mostly
`onnxruntime` (64 MiB), `opencv-python-headless` (93 MB on disk), `numpy`
(63 MB) and `rapidocr` itself (33 MB), net of dependencies shared with the
non-OCR union. This is why
`conversions.preload()` deliberately never imports the OCR engine stack
(`rapidocr`, `onnxruntime` or `cv2`; see below) and why the pinned ONNX
models (~10 MB, verified by `python -m conversions.ocr_models`) live outside
site-packages. `numpy` can still be preloaded: installed `openpyxl` imports
it opportunistically even though spreadsheets do not require it.

## Startup imports

Fresh-interpreter probe (`python -m tests.dependency_probe imports`),
cumulative `sys.modules`/`VmRSS` snapshots:

| step | modules | Δ RSS | third-party roots loaded |
| --- | ---: | ---: | --- |
| interpreter | 80 | — | none |
| + `core.registry` | 106 | +2.3 MB | none |
| + `conversions` | 151 | +5.5 MB | none |
| + `app` (Flask) | 311 | +18.7 MB | flask, jinja2, markupsafe, werkzeug only |
| + `conversions.preload()` | 939 | +78.8 MB | PIL, cryptography, docx, lxml, markdown, nh3, numpy, openpyxl, pillow_heif, pypdf, pypdfium2, reportlab, xhtml2pdf — **not** rapidocr/onnxruntime/cv2 |

`import conversions` pulls zero third-party code: every converter module is
import-light and heavy libraries load inside functions
(`conversions/__init__.py` docstring contract, pinned by
`test_startup_import_surface_stays_light`). `preload()` warms everything
except the OCR engine, matching the documented guarantee in
`docs/ARCHITECTURE.md` ("never in `conversions.preload()` or at module
import") — `rapidocr`, `onnxruntime` and `cv2` stay out of every forkserver
child until an OCR request actually needs them. `numpy` is already warm on
this install through `openpyxl`, so it is not part of that engine-only
lazy-load boundary.

## Lazy load per converter family

The checked-in generator materializes pinned fixtures from `tests/samples.py`,
runs every registered converter pair in a fresh local Python process, and adds
scanned-PDF variants for the two OCR-fallback paths. It uses no network or
accounts. The pinned OCR models must already be present from the ordinary
development setup (`python -m conversions.ocr_models`); the measurement command
verifies their hashes but never downloads them.

Regenerate this marked section, including its runtime and environment line,
from the repository root with:

```sh
python scripts/measure_lazy_load.py --update-doc docs/dependency-budget.md
```

Use `python scripts/measure_lazy_load.py --json` for the complete
machine-readable report (including every added module name, full fixture
hashes, RSS in bytes and dependency versions). The Markdown table's backend
column uses the curated converter/backend root set in
`tests/dependency_probe.py`; the JSON retains every third-party root.

<!-- lazy-load-measurements:start -->
Regenerate this section offline from the repository root with `python scripts/measure_lazy_load.py --update-doc docs/dependency-budget.md`.

Reference run: 19.0 s, CPython 3.12.3 on Linux aarch64 (pillow 13.0.0, rapidocr 3.10.0, onnxruntime 1.32.0).

Fresh Python process per row: import `conversions`; snapshot `sys.modules` and Linux `VmRSS`; run one pinned fixture through `core.runner._run_inline` with production-default options; snapshot again. Converter milliseconds exclude process startup and fixture generation and include first-use lazy imports. Values are single-run measurements, not budgets. Reference runtime includes fixture generation and child measurements, but not script interpreter startup or OCR model verification. The Markdown table shows curated backend roots; the JSON report retains every third-party root.

| conversion | fixture | eager third-party roots before | modules before → after (added) | watched backend roots added | Δ RSS MiB | converter ms |
| --- | --- | --- | ---: | --- | ---: | ---: |
| image → jpg | tiny.png | none | 154 → 245 (+91) | PIL, pillow_heif | +11.1 | 71 |
| image → png | tiny.png | none | 154 → 245 (+91) | PIL, pillow_heif | +10.8 | 64 |
| image → webp | tiny.png | none | 154 → 245 (+91) | PIL, pillow_heif | +11.2 | 63 |
| image → gif | tiny.png | none | 154 → 245 (+91) | PIL, pillow_heif | +10.8 | 69 |
| image → bmp | tiny.png | none | 154 → 245 (+91) | PIL, pillow_heif | +10.7 | 60 |
| image → tiff | tiny.png | none | 154 → 245 (+91) | PIL, pillow_heif | +11.0 | 62 |
| image → avif | tiny.png | none | 154 → 245 (+91) | PIL, pillow_heif | +13.5 | 63 |
| image → heic | tiny.png | none | 154 → 245 (+91) | PIL, pillow_heif | +15.4 | 78 |
| image → ico | tiny.png | none | 154 → 245 (+91) | PIL, pillow_heif | +10.8 | 61 |
| image → pdf | tiny.png | none | 154 → 297 (+143) | PIL, pillow_heif, reportlab | +16.5 | 92 |
| image → txt | scan.png | none | 154 → 734 (+580) | PIL, cv2, numpy, onnxruntime, pillow_heif, rapidocr | +135.3 | 2488 |
| pdf → docx | simple.pdf | none | 154 → 394 (+240) | PIL, cryptography, docx, lxml, pillow_heif, pypdf | +37.7 | 193 |
| pdf → docx (scanned input) | scan.pdf | none | 154 → 917 (+763) | PIL, cryptography, cv2, docx, lxml, numpy, onnxruntime, pillow_heif, pypdf, pypdfium2, rapidocr | +163.6 | 2638 |
| pdf → txt | simple.pdf | none | 154 → 281 (+127) | PIL, cryptography, pypdf | +20.3 | 104 |
| pdf → txt (scanned input) | scan.pdf | none | 154 → 797 (+643) | PIL, cryptography, cv2, numpy, onnxruntime, pypdf, pypdfium2, rapidocr | +147.2 | 2553 |
| pdf → png | simple.pdf | none | 154 → 223 (+69) | PIL, pypdfium2 | +9.4 | 118 |
| pdf → jpg | simple.pdf | none | 154 → 223 (+69) | PIL, pypdfium2 | +9.8 | 73 |
| spreadsheet → csv | simple.xlsx | none | 154 → 460 (+306) | PIL, lxml, numpy, openpyxl | +28.4 | 180 |
| spreadsheet → pdf | simple.xlsx | none | 154 → 799 (+645) | PIL, cryptography, lxml, nh3, numpy, openpyxl, pypdf, reportlab, xhtml2pdf | +110.4 | 897 |
| csv → xlsx | simple.csv | none | 154 → 460 (+306) | PIL, lxml, numpy, openpyxl | +28.8 | 175 |
| docx → pdf | simple.docx | none | 154 → 653 (+499) | PIL, cryptography, docx, lxml, nh3, pillow_heif, pypdf, reportlab, xhtml2pdf | +106.1 | 829 |
| docx → txt | simple.docx | none | 154 → 302 (+148) | PIL, docx, lxml, pillow_heif | +24.6 | 105 |
| docx → html | simple.docx | none | 154 → 302 (+148) | PIL, docx, lxml, pillow_heif | +24.6 | 110 |
| html → pdf | simple.html | none | 154 → 534 (+380) | PIL, cryptography, lxml, nh3, pypdf, reportlab, xhtml2pdf | +92.7 | 732 |
| text → pdf | simple.txt | none | 154 → 534 (+380) | PIL, cryptography, lxml, nh3, pypdf, reportlab, xhtml2pdf | +92.2 | 736 |
| text → html | simple.txt | none | 154 → 155 (+1) | none | +0.1 | 1 |
| markdown → html | simple.md | none | 154 → 560 (+406) | PIL, cryptography, lxml, markdown, nh3, pypdf, reportlab, xhtml2pdf | +44.7 | 408 |
| markdown → pdf | simple.md | none | 154 → 561 (+407) | PIL, cryptography, lxml, markdown, nh3, pypdf, reportlab, xhtml2pdf | +94.0 | 756 |

Fixture identities (full hashes are in the JSON output):

| fixture key | file | builder | bytes | SHA-256 (first 16 hex) |
| --- | --- | --- | ---: | --- |
| image | tiny.png | tests.samples.png() | 80 | `c47ebc718e96b25f` |
| scan-image | scan.png | tests.samples.scanned_png() | 32867 | `e0e8fd8ff7a4dde6` |
| pdf | simple.pdf | tests.samples.pdf_text(["first page text"]) | 1356 | `94a01e3f9e53cf61` |
| scan-pdf | scan.pdf | tests.samples.scanned_pdf() | 57168 | `0710f92427b9c40c` |
| spreadsheet | simple.xlsx | tests.samples.xlsx() | 4985 | `c01f1080b9d724ee` |
| csv | simple.csv | tests.samples.csv_text() | 23 | `c5be87666c1247a6` |
| docx | simple.docx | tests.samples.docx() | 37310 | `ccc617514a8b6384` |
| html | simple.html | tests.samples.html() | 99 | `2edfb246cc5c3c6f` |
| text | simple.txt | tests.samples.text() | 30 | `1caf69b7dc77ada0` |
| markdown | simple.md | tests.samples.markdown() | 59 | `9bd1e5f503c69c36` |
<!-- lazy-load-measurements:end -->

`text→html` is the only conversion with zero third-party imports; every
`→pdf` output funnels through `conversions/pdf_render.py` (nh3 + xhtml2pdf +
reportlab), which is itself imported lazily inside the converters that need
it.

## Optional-dependency impact (measured, then fixed)

"Optional" here means a capability the code treats as degradable: pillow-heif
(`conversions._pillow()` wraps `register_heif_opener` in try/except) and the
RapidOCR stack (`ocr._get_engine()` maps import/engine failures to
`ConversionError("Text recognition is unavailable right now.")`). All other
backends are hard `requirements.txt` entries: absent → `ModuleNotFoundError`
→ `ConversionCrashed` → generic HTTP 422 ("damaged or unsupported"), which is
the designed contract and is now pinned by
`test_missing_required_backend_is_crash_contract`.

Before the fixes, three absent-backend cases escaped that contract:

| absent backend | conversion | before | after |
| --- | --- | --- | --- |
| pillow_heif | any image input not matched before "HEIF" in `INPUT_FORMATS` (HEIC, AVIF, unidentifiable) | `KeyError` crash | `ConversionError` "could not be read" |
| pillow_heif | image→avif in or out | crash on input / worked on output | works both ways (Pillow 13 has native AVIF via libavif 1.4.2) |
| pillow_heif | image→heic out | `KeyError` crash | `ConversionError` "HEIC output is not available in this installation." |
| onnxruntime (rapidocr present) | image→txt | `ImportError` crash — RapidOCR lazy-loads the engine inside `engine()` | `ConversionError` "unavailable" |
| numpy | image→txt | `ModuleNotFoundError` crash at `recognize()`'s top-level import | `ConversionError` "unavailable" |
| rapidocr / cv2 | image→txt | `ConversionError` "unavailable" (already correct) | unchanged |

Fixes (both ordinary correctness, no behavior change when deps are present):

- `conversions/images.py`: `_registered_formats()` filters `INPUT_FORMATS`
  to formats actually in `Image.OPEN`, used by `convert()` and by
  `ocr.image_to_text`; a `Image.SAVE` guard rejects unregistered raster
  outputs (HEIC without pillow-heif) with a user-safe `ConversionError`
  before decoding starts.
- `conversions/ocr.py`: `ImportError` from the engine call maps to the same
  "Text recognition is unavailable right now." `ConversionError` as the
  existing model-error path, and a missing `numpy` import is mapped the same
  way before recognition starts.

## Licensing, isolation, production guarantees — verified unchanged

- Licensing: `LICENSE` (repo root) plus the three tracked font licences —
  `conversions/fonts/LICENSE-DejaVu.txt`,
  `conversions/fonts/LICENSE-DroidSansFallback.txt` and
  `conversions/fonts/LICENSE-NotoSansKR.txt` — cover the six bundled TTFs.
  No licence file was touched.
- Isolation: `core/runner.py` unchanged — forkserver +
  `set_forkserver_preload(["conversions.warm"])`, one-message pipe protocol,
  `ConversionError`→user message / anything else→`ConversionCrashed`,
  `RLIMIT_CPU` + `resources.limit_memory()` (`RLIMIT_DATA`) in the child,
  `CONVERSION_ISOLATION=inline` only for tests. Verified end-to-end with
  `CONVERSION_ISOLATION=process`: png→jpg 200, png→txt (real OCR) 200,
  xlsx→csv 200 through `/api/convert`.
- Production dependency guarantees: `requirements.txt` pins unchanged
  (`pypdf[crypto]>=7,<8`, `pillow>=12.2,<14`, `rapidocr==3.10.0`, etc.);
  `requirements-dev.txt` still `-r requirements.txt` + dev tools; CI steps
  untouched. `pip install -r requirements.txt` in a clean venv resolves all
  13 roots (50 dists); `check_dependency_budget.py` reports zero
  distributions unreachable from requirements.txt in that env.

## Covered boundary and remaining uncertainty

Covered: import surface at web start and forkserver preload; per-family lazy
backend load on pinned fixtures; absent-backend behavior for pillow-heif
(both directions) and each OCR stack member; required-backend absence →
crash contract; licensing/isolation/requirements integrity.

Not covered / uncertain:

- The installed-size and startup tables are the original Linux/x86_64 Python
  3.12.3 measurements; the generated lazy-load table in this copy is a Linux
  aarch64 reference run. Absolute MiB/RSS/module counts move with pip
  resolution, Python version and platform. The *structure* (the OCR roots add
  most of the union — ≈71% in the x86_64 footprint run — preload excludes the
  OCR engine, and converter backends load lazily) is the durable claim.
- Each lazy-load row starts after `import conversions` in a fresh interpreter.
  It is not a forkserver child after `conversions.preload()`, so the table is a
  cold-backend measurement rather than the incremental cost of one production
  request. RSS is post-conversion `VmRSS` (not peak and allocator-dependent);
  converter milliseconds are noisy single cold runs with the operating-system
  file cache already warm. They are recorded measurements, never hard caps.
- The OCR rows require the pinned local model files to be present and matching
  their SHA-256 hashes; the command verifies that state offline and fails fast
  rather than downloading.
- Other partial-install states (e.g. `pillow` built without WebP, missing
  `pypdfium2` pdfium binary) are not enumerated; each surfaces through the
  same crash→generic-422 contract measured for `pypdf`.
- Timing/latency budgets belong to issue #31; this report records module, RSS
  and rough single-run converter-time measurements but does not assert a
  latency budget.

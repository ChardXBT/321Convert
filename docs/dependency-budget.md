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
non-OCR union (pillow, packaging, protobuf, ...). This is why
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

Each row is a fresh process that imports `conversions` then runs one
converter on a pinned fixture (`/tmp` fixtures: tiny.png, simple.pdf,
simple.xlsx, simple.csv, simple.docx, simple.html, simple.txt, simple.md,
scan.png/scan.pdf for OCR):

| conversion | extra modules loaded | converter ms | notes |
| --- | --- | ---: | --- |
| image→jpg / image→avif | PIL, pillow_heif | ~71–75 | |
| image→txt (OCR) | + rapidocr, onnxruntime, cv2, numpy | ~1612 | +152 MB RSS, once per worker |
| pdf→txt | + pypdf, cryptography (+PIL) | ~109 | |
| pdf→docx | + pypdf, docx, lxml, cryptography | ~204 | |
| pdf→png | + pypdfium2, PIL | ~135 | |
| pdf→txt on scan | + full OCR stack | ~1615 | OCR fallback per page |
| spreadsheet→csv / csv→xlsx | + openpyxl (+lxml, numpy) | ~202–231 | |
| spreadsheet→pdf | + openpyxl + pdf_render stack | ~925 | xhtml2pdf path |
| docx→txt / docx→html | + docx, lxml | ~116–118 | |
| docx→pdf | + docx + pdf_render stack | ~881 | |
| html→pdf, text→pdf | + pdf_render stack (nh3, xhtml2pdf, reportlab, pypdf) | ~712–782 | |
| text→html | **none** | ~1 | pure stdlib |
| markdown→html / →pdf | + markdown + pdf_render stack | ~409–750 | html path sanitises via pdf_render |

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

- Measurements are one Linux/x86_64 Python 3.12.3 run; absolute MiB/RSS
  numbers move with pip resolution and platform, the *structure* (the OCR
  roots add most of the union — ≈71% in this run — and preload excludes the
  OCR engine) is the durable claim.
- Other partial-install states (e.g. `pillow` built without WebP, missing
  `pypdfium2` pdfium binary) are not enumerated; each surfaces through the
  same crash→generic-422 contract measured for `pypdf`.
- Timing/latency belongs to issue #31; this report measured modules, RSS and
  installed bytes, not wall-clock budgets.

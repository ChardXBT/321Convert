# Public API and configuration compatibility inventory

Inventory date: 2026-12-02. Starting default-branch commit:
`431ec61b0e43d6fe06f2e65cff994ea0734608f9` (`master`; `git ls-remote origin refs/heads/master`
returned the same SHA before the baseline was recorded). The repository default branch is `master`.

This is an offline inventory of observable contracts in that commit. It is not a guarantee of parser
fidelity, availability, deployment state, or behavior outside the finite probes listed here.

The baseline did not already satisfy the issue brief: `README.md` and `docs/ARCHITECTURE.md` describe
the primary endpoints, registry, limits, and hardening, but neither maps actual callers across all
routes, enumerates every environment value with its consumer, counts redundant concepts, or presents
migration costs for a smallest contract. This document fills that gap without changing runtime behavior.

## Related-work boundary

Read before the baseline:

- Merged PR #13 (`modernize`, merge commit `a5fdac034110b7c822464299874f2092acd02812`) created
  the unified registry/API/UI and deliberately kept legacy `/convert` and `/document/convert` aliases.
- Merged PR #28 (`431ec61b0e43d6fe06f2e65cff994ea0734608f9`) was the baseline head and contains the
  2026-11-17 readiness fixes; it did not redesign these public contracts.
- PR #41 for issue #29 covered the finite registry/option parity boundary and the specific
  baseline defect that image-to-text OCR accepted but did not honor `max_dimension`. Its report says
  the branch head was `991c0685285a021f25b3c6d8a66478696ffd3325`, baseline `328 passed, 2 skipped,
  16 deselected`, post-fix `335 passed, 2 skipped, 16 deselected`, and post-fix OCR sizes `(16, 8)`.
  That PR was open when this inventory was first written but closed unmerged on 2026-12-04;
  issue #29 remains open. This inventory records the baseline defect and does not duplicate that fix
  or claim that boundary.
- Open issue #39 / draft PR #46 covers a separate one-million-iteration seeded pure-registry property run.
- Open issue #40 / draft PR #54 covers CLI/web/worker parity. That draft also corrects the hardcoded
  HEIC quality help text identified below; until it merges, the drift remains part of this baseline.
  This report is limited to inventory/compatibility evidence and does not claim CLI/web/worker parity.
- Open issue #33 / draft PR #58 covers converter-glue simplification, including single-sourcing the
  private family-option applicability derivation. This report proposes compatibility-oriented
  contract consolidation only; it does not implement or claim a converter-glue reduction.
- Review update on 2026-12-10: the default branch advanced from the inventory baseline to
  `9c5435055aa92877531bcbf3d48d44ddc23b0d77` through merged PR #62. That diff changed internal
  exception reporting in `conversions/documents.py` and `conversions/pdf.py` and added
  `tests/test_exception_reporting.py`; it did not change the route inventory, registry counts,
  environment names, deployment files, or public response contracts inventoried here.

## Snapshot counts

Observed from the baseline with the commands in the evidence appendix:

| Surface | Count |
| --- | ---: |
| HTTP route rules in Flask, including the automatic static route | 8 |
| Explicit application routes other than static | 7 |
| Conversion endpoints, counting aliases | 3 |
| Input families | 8 |
| Accepted input extensions, counting aliases | 21 |
| Distinct advertised target extensions | 15 |
| Output-format metadata entries (15 advertised targets plus internal `zip` result envelope) | 16 |
| Advertised family/output conversion pairs and converter implementations | 26 |
| Public conversion option declarations | 4 |
| Applicable family/output option slots | 20 |
| Application environment values in `core/config.py` | 34 |
| Additional application/platform/runtime environment values (`RENDER_GIT_COMMIT`, `PORT`, `PYTHON_VERSION`, `TMPDIR`, `TEMP`, `TMP`, `GUNICORN_CMD_ARGS`) | 7 |
| Runtime/operational configuration files inventoried | 10 |
| Explicit feature/mode flags (`CONVERSION_ISOLATION`, `TRUST_PROXY`) | 2 |

The 20 option slots are: `quality` on 5 pairs, `max_dimension` on 11, `sheet_name` on 2, and
`title` on 2.

## HTTP routes and callers

The route definitions and legacy mapping are `app.py:182-230` and `app.py:63-69`.
Automatic Flask `HEAD`/`OPTIONS` behavior is part of the observable surface even though only the
semantic methods are listed here. POST requests are passed through the same-origin and rate-limit
hook before endpoint dispatch/error responses, so a cross-origin POST can receive 403 even when the
path or method would otherwise be invalid.

| Route | Methods | Request contract | Success contract | Real callers found in the repository |
| --- | --- | --- | --- | --- |
| `/` | GET | none | HTML UI; embeds `registry.describe()` as JSON in `<script id="registry">`; `Cache-Control: no-store` | browser users are implicit; e2e browser tests; `scripts/capture_screenshots.py` (`templates/index.html` is the response template, not a caller) |
| `/static/<path:filename>` | GET | path; optional cache-busting query `v` | static asset. With any non-empty `v`: `Cache-Control: public, max-age=31536000, immutable`; without it, or with an empty `v=`: `public, max-age=3600` | template links/scripts at `templates/index.html`; browser tests |
| `/robots.txt` | GET | none | `text/plain`, body `User-agent: *\nAllow: /\n` | e2e browser test; external crawlers are implicit |
| `/health` | GET | none | `200 {"status":"ok","version":"<7 chars or dev>"}`; `503 {"status":"degraded"}` if a temporary file cannot be created | Render `healthCheckPath` in `render.yaml`; `scripts/smoke_service.py`; e2e server startup; direct probe |
| `/api/formats` | GET | none | JSON object `{"max_upload_mb","accept","families","options"}` | tests are the only executable first-party callers found. `README.md` documents the endpoint but is not a caller; the first-party UI uses the embedded copy in `/`, not this endpoint |
| `/api/convert` | POST | multipart `file`, `target`; conditional option fields below | converted bytes as attachment; see success headers below | first-party UI `static/app.js`; `scripts/smoke_service.py`; tests |
| `/convert` | POST | multipart field literally named `image`, `output_format`; same conversion options. Despite the route/field names, any supported input family is accepted if the target is valid | same as `/api/convert` | legacy compatibility tests are the only executable first-party callers found; external legacy callers are unknown. No first-party production UI/smoke caller |
| `/document/convert` | POST | multipart `file`, `conversion_type` | same as `/api/convert`; `conversion_type` selects an implied target | legacy compatibility tests are the only executable first-party callers found; external legacy callers are unknown. No first-party production UI/smoke caller |

Legacy `conversion_type` aliases are exactly:

- `html_to_pdf` -> target `pdf`
- `excel_to_pdf` -> target `pdf`
- `pdf_to_docx` -> target `docx`
- `create_csv_from_excel` -> target `csv`
- `text_to_html` -> target `html`

They do not bypass family validation: the upload family still has to support the implied target.
They also do **not** prove that the upload is the family named by the legacy conversion. In the
finite edge probe, a plain-text upload with `conversion_type=excel_to_pdf` returned HTTP 200
`application/pdf` because `text -> pdf` is valid. The current observable meaning of
`conversion_type` is therefore only a target selector with legacy names; tightening it to enforce
the named input family would be a breaking owner decision.

Request normalization and fixed request configuration:

- `target`/`output_format` are lowercased and all leading dots are stripped before family validation
  (`app.py:240`). The finite probe accepted `JPG`, `.jpg`, and `..JpG` for a PNG-to-JPEG conversion;
  each returned HTTP 200 `image/jpeg` with `Content-Disposition: attachment; filename=x.jpg`.
- Flask is configured with `MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES`,
  `MAX_FORM_MEMORY_SIZE=MAX_UPLOAD_BYTES`, and fixed `MAX_FORM_PARTS=20` (`app.py:35-38`).
  `MAX_FORM_PARTS` is not environment-configurable in the current contract.
- The same-origin check rejects `Sec-Fetch-Site: cross-site`; when `Origin` is present its scheme
  must be HTTP/HTTPS and its netloc must exactly match the request host (`app.py:99-106`).
- After passing the same-origin check, each not-already-limited POST appends/consumes one hit
  before validation/method handling, including invalid posts. Cross-origin posts return 403 before
  the limiter, and an already-limited client does not append another hit. In the forced probes the
  first missing-file post returned 400 and consumed the only configured slot; the second missing-file
  post returned 429. With the limit set to one, POSTing to `/health` returned 405 first and 429
  second; a cross-origin POST to `/health` returned 403 rather than 405.

## Response headers and bodies

The header writer is `app.py:133-156`; conversion success assembly is `app.py:263-282`;
exception-to-status mapping is `app.py:283-312`.
Every response passing through `app.after_request` receives these headers, including errors and
binary conversion results:

- `Content-Security-Policy: default-src 'self'; img-src 'self' blob:; style-src 'self'; script-src 'self' 'nonce-<per-request>'; connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'`
- `Referrer-Policy: no-referrer`
- `X-Content-Type-Options: nosniff`
- `X-Frame-Options: DENY`
- `Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=()`
- `Cross-Origin-Resource-Policy: same-origin`
- `Cross-Origin-Opener-Policy: same-origin`
- `Cache-Control: no-store` outside `/static/`; static caching as table above
- `Strict-Transport-Security: max-age=31536000; includeSubDomains` only when the request is secure

Successful conversion responses also carry:

- `Content-Type` for the actual result extension, not blindly for the requested target. In the
  finite probe, PNG input converted to JPG returned `image/jpeg`; a two-page PDF requested as
  `target=png` returned `application/zip` because multi-page raster output is zipped.
- `Content-Disposition: attachment` with a sanitized filename, RFC 5987 encoding when needed, and
  a `-converted` suffix when input and output extensions are the same.
- `X-Conversion-Notes` containing a JSON array; `[]` when there are no notes.
- `Content-Length` with the exact byte length of the buffered result.
- `Expires` from Flask's `max_age=0`, while `Cache-Control: no-store` is the controlling cache
  directive.

Errors are JSON `{"success": false, "error": "..."}` and also `Cache-Control: no-store`:

| Status | Meaning / observed trigger | Additional contract |
| ---: | --- | --- |
| 400 | validation: missing/empty/unsupported file, unsupported target, invalid option, unknown legacy conversion | no `Retry-After` |
| 403 | cross-origin POST (`Sec-Fetch-Site: cross-site` or mismatched `Origin`) | no `Retry-After` |
| 404 | unknown route | JSON, not HTML |
| 405 | wrong method | JSON, not HTML |
| 413 | request over `MAX_CONTENT_LENGTH` | finite probe body: `Files must be smaller than 25 MB.` |
| 422 | user-safe conversion failure, crash mapped to generic failure, or output too large | no `Retry-After` |
| 429 | per-client POST rate limit | dynamic integer `Retry-After`; finite forced probe returned `599` for a fresh 600-second window |
| 503 | no conversion slot became free | `Retry-After: 15`; `/health` can also return degraded 503 without this meaning "busy" |
| 504 | conversion timeout | no `Retry-After` |
| 500 | uncaught application error | generic JSON |

## Registry, formats, and options

`core/registry.py` is the canonical server-side format registry (`core/registry.py:67-146`);
validation and descriptor serialization are `core/registry.py:179-249`. The finite advertised matrix is:

| Family | Input extensions | Outputs | Family-level option union |
| --- | --- | --- | --- |
| image | avif, bmp, gif, heic, heif, ico, jpeg, jpg, png, tif, tiff, webp | jpg, png, webp, gif, bmp, tiff, avif, heic, ico, pdf, txt | quality, max_dimension |
| pdf | pdf | docx, txt, png, jpg | quality |
| spreadsheet | xlsx | csv, pdf | sheet_name |
| csv | csv | xlsx | none |
| docx | docx | pdf, txt, html | none |
| html | htm, html | pdf | none |
| text | txt | pdf, html | title |
| markdown | markdown, md | html, pdf | title |

Option declarations and validation contract:

| Option | Type and constraint | Default | Applicable pairs | Validation edge evidence |
| --- | --- | --- | --- | --- |
| `quality` | int 1..100 | 82 | `image->jpg`, `image->webp`, `image->avif`, `image->heic`, `pdf->jpg` | `1` and `100` accepted; `0`, `101`, and nonnumeric values rejected with 400 validation; omitted/blank becomes 82 |
| `max_dimension` | int 16..10000 | none/omitted | every `image` output, including `txt` | `16` accepted; `10001` rejected. Baseline `image->txt` accepts but ignores it; PR #41 covered that defect before closing unmerged, and issue #29 remains open |
| `sheet_name` | string, ASCII controls U+0000-U+001F and U+007F stripped, max 100 | none/omitted | `spreadsheet->csv`, `spreadsheet->pdf` | over-length strings truncate to 100; those ASCII controls are stripped |
| `title` | string, ASCII controls U+0000-U+001F and U+007F stripped, max 120 | text: source stem; markdown: first level-one ATX heading when present, otherwise source stem | `text->html`, `markdown->html` | those ASCII controls are stripped; blank is omitted |

Unknown form fields are ignored, including a client-supplied `_stem`; the route injects the
sanitized filename stem itself. Options submitted for a non-applicable pair are dropped rather than
rejected.

The descriptor is exposed twice: as `GET /api/formats` and embedded in `/` for the first-party UI.
The actual first-party caller is `static/app.js` (`static/app.js:4-5`, `static/app.js:16-28`,
`static/app.js:445-454`, `static/app.js:469-486`): it reads the embedded JSON at startup, uses
`max_upload_mb` for pre-upload rejection, uses families/extensions/outputs to construct rows, uses
`options` plus family/target applicability to show and submit options, posts to `/api/convert`, and
parses `Content-Disposition` and `X-Conversion-Notes` from the response.

## Environment and configuration inventory

`core/config.py` reads values once at import (`core/config.py:37-83`). Invalid integers/floats silently fall back to their
defaults; booleans are true only for `1`, `true`, `yes`, or `on` after trimming/lowercasing. The
four `os.environ.setdefault` values are operator-overridable process environment defaults inherited
by children. None of these values is a secret.

Scope: the table inventories first-party settings plus named deployment/platform/runtime variables
with a direct consumer in the documented development or production entry points. It is not an
exhaustive list of every generic CPython, Flask, or Gunicorn environment variable. Harness-only
smoke/CI variables are identified as such and are not counted as public application options.

| Environment value | Default | Render value | Consumer / observable effect |
| --- | ---: | ---: | --- |
| `MAX_UPLOAD_BYTES` | 26214400 | 26214400 | Flask request/memory caps; public integer-MiB descriptor; 413 message |
| `MAX_OUTPUT_BYTES` | 78643200 | 78643200 | output stat/read caps; oversized output returns 422 |
| `MAX_ARCHIVE_BYTES` | 104857600 | unset | Office ZIP expanded-size gate |
| `MAX_ARCHIVE_FILES` | 500 | unset | Office ZIP member-count gate |
| `RATE_LIMIT_REQUESTS` | 60 | 60 | POSTs per client window |
| `RATE_LIMIT_WINDOW` | 600 | unset | rate-limit window seconds and `Retry-After` basis |
| `CONVERSION_TIMEOUT` | 90.0 | 90 | parent poll timeout, child CPU rlimit, PDF render time policy |
| `CONVERSION_ISOLATION` | process | unset | exact `inline` selects in-process conversion; other strings use child conversion, but non-`process` spellings skip eager warm-up |
| `CONVERSION_MEMORY_BYTES` | 268435456 | 268435456 | writable-memory budget per child and cgroup concurrency clamp |
| `OPENBLAS_NUM_THREADS` | 1 | unset | process environment default before numerical libraries load |
| `OMP_NUM_THREADS` | 1 | unset | process environment default before numerical libraries load |
| `MALLOC_ARENA_MAX` | 1 | unset | glibc arena default inherited by forkserver/spawn children |
| `MALLOC_MMAP_THRESHOLD_` | 131072 | unset | fixed glibc large-allocation mmap threshold |
| `MAX_CONCURRENT_CONVERSIONS` | 2 | 1 | requested conversion slots, clamped down by cgroup memory |
| `BUSY_WAIT_SECONDS` | 20.0 | unset | wait for a conversion slot before 503 |
| `MAX_IMAGE_PIXELS` | 40000000 | unset | Pillow decompression-bomb ceiling and PDF raster scale bound |
| `MAX_FRAMES` | 300 | unset | animation frame cap |
| `MAX_ANIMATION_PIXELS` | 120000000 | unset | animation total-pixel cap |
| `MAX_PDF_PAGES` | 300 | unset | text/DOCX extraction page limit |
| `MAX_PDF_RENDER_PAGES` | 50 | unset | rasterized PDF page limit |
| `PDF_RENDER_SCALE` | 2.0 | unset | PDF raster scale, about 144 DPI |
| `MAX_SPREADSHEET_CELLS` | 500000 | unset | spreadsheet input cell cap |
| `MAX_PDF_TABLE_ROWS` | 2000 | unset | rows per sheet in spreadsheet-to-PDF, with note when truncated |
| `MAX_HTML_BYTES` | 3145728 | unset | HTML input markup cap |
| `MAX_EMBEDDED_IMAGE_BYTES` | 8388608 | unset | per-image byte cap in DOCX embedded-image extraction and PDF-to-DOCX image extraction |
| `MAX_EMBEDDED_IMAGES` | 60 | unset | embedded image count budget |
| `MAX_CSS_BYTES` | 200000 | unset | author CSS byte cap for HTML-to-PDF |
| `OCR_MAX_PAGES` | 10 | unset | scanned-PDF OCR page cap |
| `OCR_TIME_BUDGET` | 60.0 | unset | scanned-PDF OCR wall-clock budget |
| `OCR_RENDER_SCALE` | 1.4 | unset | OCR page render scale, about 100 DPI |
| `OCR_THREADS` | 1 | unset | ONNX intra/inter-op thread caps |
| `OCR_MIN_TEXT_CHARS` | 12 | unset | selectable-text threshold below which a page is treated as scanned |
| `TRUST_PROXY` | false | true | enables one-hop `ProxyFix` for client IP/protocol/host |
| `LOG_LEVEL` | INFO | unset | root logging level |
| `RENDER_GIT_COMMIT` | unset -> `dev` | platform-provided | truncated to 7 chars as `APP_VERSION`; returned by `/health` and shown in footer |
| `PORT` | 5000 for `python app.py` | platform-provided | direct dev server port; Gunicorn 27 also uses `PORT` for its default bind |
| `PYTHON_VERSION` | none in app | 3.12.16 | Render runtime selection only |
| `TMPDIR` | platform temp dir, usually `/tmp` | unset | First Python `tempfile` candidate; selects upload/conversion directories and the `/health` writability probe location. Multiprocessing's forkserver also places its Unix socket there. A long value can make process conversion fail with `OSError: AF_UNIX path too long` even though ordinary temporary files still work |
| `TEMP` | platform-dependent | unset | Python `tempfile` fallback candidate when `TMPDIR` is unset; same directory effects when selected |
| `TMP` | platform-dependent | unset | Python `tempfile` fallback candidate when `TMPDIR` and `TEMP` are unset; same directory effects when selected |
| `GUNICORN_CMD_ARGS` | unset | unset | Gunicorn reads this optional environment variable for additional command-line settings in the production process |

Operational configuration files inventoried (key runtime entries: `render.yaml:1-25`, `Procfile:1`,
`gunicorn.conf.py:1-17`): `render.yaml`, `Procfile`, `gunicorn.conf.py`,
`requirements.txt`, `requirements-dev.txt`, `pyproject.toml`, `.dockerignore`,
`.github/Dockerfile.smoke`, `.github/workflows/ci.yml`, and `.github/dependabot.yml`. They were read
only. `.github/` files were not modified.

Important configuration relationships:

- The production command is `gunicorn --workers 1 --threads 4 --timeout 150 --graceful-timeout 30
  --max-requests 1000 --max-requests-jitter 100 --limit-request-line 4094 --limit-request-fields 50
  --access-logfile - --access-logformat '%(h)s "%(r)s" %(s)s %(b)s %(M)sms' app:app`.
- `render.yaml` additionally declares build command `pip install --upgrade pip && pip install -r
  requirements.txt && python -m conversions.ocr_models`, health check `/health`, and
  `maxShutdownDelaySeconds: 120`.
- `gunicorn.conf.py` adds an `on_starting` fixed-argv OCR model prepare/verify subprocess with a
  180-second timeout. When bundled models are missing or corrupt, that preparation can download and
  replace them before checksum verification; it does not alter the command-line worker/thread/network
  settings.
- `Procfile` and `render.yaml` contain byte-for-byte identical Gunicorn start commands.
- Render repeats semantically identical defaults for `MAX_UPLOAD_BYTES`, `MAX_OUTPUT_BYTES`,
  `CONVERSION_TIMEOUT`, `CONVERSION_MEMORY_BYTES`, and `RATE_LIMIT_REQUESTS` (5 values). It
  intentionally overrides `MAX_CONCURRENT_CONVERSIONS=1` and `TRUST_PROXY=true`; `PYTHON_VERSION` is
  platform configuration.
- `render.yaml`'s build command and `gunicorn.conf.py`'s `on_starting` hook both run
  `python -m conversions.ocr_models`. That duplication is documented as an intentional startup
  safety fallback, not an accidental drift defect.
- CI smoke passes different environment values deliberately (for example `MAX_CONCURRENT_CONVERSIONS=2`
  and `PYTHONHASHSEED` matrix entries) to exercise behavior; those are test-harness inputs, not extra
  public application options. `.github/Dockerfile.smoke` also sets `PORT=8000`, `PYTHONUNBUFFERED=1`,
  and `PYTHONDONTWRITEBYTECODE=1` inside the disposable smoke image.

## Redundant-concept count

Counting rule: one redundant representation is an additional supported spelling, control, transport,
or configuration copy beyond one canonical representation of the same concept. Compatibility aliases
count even though they must be preserved. Normalization-generated spellings, such as arbitrary case or
leading-dot target variants, are excluded because they are unbounded input normalizations rather than
named compatibility aliases. Documentation prose and test fixtures are not counted.
Distinct mechanisms that merely share a value (for example Flask `MAX_CONTENT_LENGTH` versus
`MAX_FORM_MEMORY_SIZE`) are not counted as the same concept.

| Redundant representation | Count | Compatibility assessment |
| --- | ---: | --- |
| Conversion route aliases beyond canonical `/api/convert` (`/convert`, `/document/convert`) | 2 | documented supported aliases; removal is breaking |
| Upload field alias `image` beyond canonical `file` | 1 | legacy alias; removal is breaking |
| Target selector aliases `output_format` and `conversion_type` beyond canonical `target` | 2 | legacy aliases; removal is breaking |
| Named target-oriented `conversion_type` aliases | 5 | legacy aliases; removal or stricter family matching is breaking |
| Input spelling aliases beyond canonical spellings (`jpeg`, `tif`, `heif`, `htm`, `markdown`) | 5 | user-facing compatibility aliases; preserve |
| Hardcoded copies of the 4 public option controls in `templates/index.html` | 4 | implementation duplication; consolidation can be non-breaking |
| Hardcoded copies of the same 4 option element mappings in `static/app.js` | 4 | implementation duplication; consolidation can be non-breaking |
| Registry JSON exposed both as `/api/formats` and embedded in `/` | 1 | two transports for different callers; removing either is breaking or costly |
| Descriptor `accept` list copies the extension inventory already exposed per family in the same JSON | 1 | derived transport convenience; removal is breaking |
| Family-level option `options` unions copy pairwise option applicability already exposed in the same JSON | 1 | derived transport convenience; removal is breaking; single-source implementation can be non-breaking |
| Integer-MiB public representation of a byte-precision upload limit | 1 | lossy unit conversion; additive exact-bytes field can be non-breaking |
| Separate `max_upload_mb` derivation passed to the template in addition to registry JSON | 1 | implementation duplication; consolidation can be non-breaking |
| Render values semantically duplicating core defaults | 5 | configuration duplication; removal requires owner deployment verification |
| Duplicate copy of the production Gunicorn command (`render.yaml` copy beyond `Procfile`) | 1 | configuration duplication; single-sourcing requires owner deployment verification |
| Duplicate OCR model preparation in build and startup fallback | 1 | intentional safety redundancy; preserve unless owner changes deploy readiness policy |
| **Total** | **35** | count of representations, not count of defects |

Thus "35" is not a claim that 35 behaviors should be removed. Under the task requirement to preserve
all external behavior, the compatibility aliases and intentional safety fallback remain part of the
supported contract. The count covers public spellings, controls, transports, and configuration copies.
It does not count implementation-only adapters such as `conversions.CONVERTERS` keys or
`_applies_to_family`; issue #33 / draft PR #58 addresses one such private derivation separately.

## Three highest-value findings

### 1. Public option schema is machine-readable, but the first-party UI keeps parallel hardcoded copies

Real callers and observable contract:

- The canonical schema is `OPTIONS` in `core/registry.py:109-146` and is exposed by `GET /api/formats`
  (`app.py:209-211`) and embedded in `/` (`templates/index.html:47`).
- The browser caller reads that schema in `static/app.js:4`, but the input controls are hardcoded in
  `templates/index.html:157-183` and the element mapping is hardcoded in `static/app.js:16-28`.
- Finite probe: `/api/formats` returned HTTP 200 JSON with exactly `quality`, `max_dimension`,
  `sheet_name`, and `title`; `/` embedded the same registry JSON; option edge probes accepted
  quality `1`/`100` and max-dimension `16`, rejected quality `0`/nonnumeric and max-dimension
  `10001`, and dropped unknown fields. The browser submits only applicable non-empty values to
  `/api/convert` (`static/app.js:445-454`).
- Drift is already observable in text: the registry says `quality` applies to HEIC output, while the
  template help says only "JPG, WebP and AVIF". This is a UI copy inconsistency, not a server-side
  validation failure. Open draft PR #54 corrects that specific copy as part of issue #40; it is
  unmerged at review time. More importantly, the quality control's hardcoded `value="82"` is never
  empty, so the browser always submits it when applicable; changing only the registry default would
  not change the first-party UI's effective default.
- Count: 8 redundant implementation representations (4 template controls + 4 JavaScript mappings).

Smallest-contract proposal: keep the public option wire format unchanged and make the registry the
single source for labels, defaults, ranges, help, and applicability. Generate or template the four
controls from that schema. If control-kind fidelity matters (for example the quality slider), add an
additive optional UI hint such as `control: "range"` rather than changing existing fields.

Migration cost: no external caller migration if the wire schema stays additive. Repository cost is
moderate: `templates/index.html`, `static/app.js`, Node DOM harness/tests, visual/e2e expectations,
and documentation must move together. The main regression risk is accessibility/visual behavior, not
the conversion API. Breaking removal or renaming of option IDs remains an owner-only option.

### 2. Upload size is configured in bytes but publicly transported as floored integer MiB

Real callers and observable contract:

- `MAX_UPLOAD_BYTES` is byte-precision server configuration (`core/config.py:37`) and is copied
  exactly into Flask's request and form-memory caps at import time (`app.py:35-38`).
- `registry.describe()` exposes only `max_upload_mb = MAX_UPLOAD_BYTES // (1024*1024)`
  (`core/registry.py:220-224`).
- `MAX_CONTENT_LENGTH` caps the entire multipart request entity, while the browser compares only
  `file.size`; multipart fields and boundaries add overhead, so a file exactly at the byte cap can
  still receive 413. The maximum accepted file payload is therefore slightly smaller than the
  configured whole-request byte cap.
- The browser caller multiplies that integer MiB value by one MiB (`static/app.js:5`) and pre-rejects
  larger files before upload (`static/app.js:350-354`). The template separately receives the same
  floored value for display (`app.py:182-190`, `templates/index.html:143`).
- Finite independent edge probe, each in a fresh Python process:

  | `MAX_UPLOAD_BYTES` | Flask cap | advertised `max_upload_mb` | browser-derived byte limit |
  | ---: | ---: | ---: | ---: |
  | unset/default | 26214400 | 25 | 26214400 |
  | 26214400 | 26214400 | 25 | 26214400 |
  | 26214401 | 26214401 | 25 | 26214400 |
  | 524288 | 524288 | 0 | 0 |
  | `abc` | 26214400 | 25 | 26214400 |

  The 0.5 MiB case is valid input to the integer parser but makes the first-party UI treat every
  non-empty file as oversized even though the server cap is 524288 bytes. Non-multiple values above
  1 MiB lose up to almost one MiB of precision in the public descriptor. Invalid input silently
  reverts to default.

Smallest-contract proposal: keep `MAX_UPLOAD_BYTES` and `max_upload_mb` unchanged for compatibility;
add `max_upload_bytes` to the descriptor and make the browser use the exact byte value. Also use the
registry value in the template instead of passing a second derivation.

Migration cost: low and non-breaking when additive: small changes in `core/registry.py`,
`static/app.js`, `templates/index.html`/`app.py`, tests, and README/API documentation. External
callers can ignore the new field. Enforcing MiB multiples or removing/renaming either existing field
would be a breaking configuration/API decision for the owner.

### 3. Deployment configuration duplicates defaults and the production command across two supported files

Real callers and observable contract:

- `render.yaml:1-25` is the Render Blueprint: it supplies build/start commands, health check, and
  environment values to the owner-controlled deployment platform.
- `Procfile:1` is the canonical command copied into the smoke image; `.github/Dockerfile.smoke:12`
  builds its CMD from the Procfile, and `.github/workflows/ci.yml` exercises that path. The exact
  production command was also run locally offline for this inventory and returned healthy plus a 200
  JPEG conversion.
- Finite static probe: the `Procfile` and `render.yaml` start commands are byte-for-byte identical;
  five Render environment values semantically duplicate application defaults; two values are real
  environment-specific overrides.
- Count: 6 redundant deployment representations (5 duplicate default values + 1 duplicate command),
  excluding the intentional OCR startup fallback.

Smallest-contract proposal: make one deployment specification the source of truth. A low-risk first
step is a test that fails when the two commands drift. A deeper owner-approved cleanup can either
remove the five exact default repetitions from `render.yaml` or move Gunicorn settings into
`gunicorn.conf.py` and leave both entry files with the same minimal `gunicorn app:app` command.

Migration cost: repository edits are small (`render.yaml`, `Procfile` or `gunicorn.conf.py`, tests,
docs), but verification is owner-gated because Render behavior and deployment rollout are live
platform decisions. The smoke Dockerfile and CI workflow are evidence paths but not proof of the
owner's live Render configuration. Removing `Procfile` or `render.yaml` itself is not part of the
proposal; both are supported configuration files.

## Compatibility-preserving smallest contract

The legacy conversion dialect is heavily represented in the redundancy count but is not ranked in the
top three simplifications: the implementation cost of keeping two thin wrappers is small, while the
external caller set is unknown and removal is certainly breaking. That makes its value/risk tradeoff
worse than the three findings above unless owner-controlled traffic evidence shows the aliases are
unused.

Because the task requires preserving every supported external behavior, feature flag, and
configuration file, the smallest externally visible contract that satisfies it is still the current
external contract. The realistic contract reduction is therefore internal single-sourcing plus
additive precision:

1. Canonical conversion operation: `POST /api/convert` with `file`, `target`, and registry-validated
   option fields. Legacy routes remain compatibility adapters unless the owner chooses deprecation.
2. Canonical capability schema: `registry.describe()`, used by both `/api/formats` and the UI. Add
   exact byte fields where integer-MiB fields are lossy; do not remove existing fields.
3. Canonical response contract: binary attachment with actual-result `Content-Type`,
   `Content-Disposition`, `X-Conversion-Notes`, and JSON errors for the documented status set.
4. Canonical configuration schema: byte/second/count values in `core/config.py`; deployment files
   contain only platform-specific overrides, with command drift checked automatically.
5. Canonical implementation: conversion option controls generated or templated from registry
   metadata rather than manually duplicated.

Owner-only breaking options, explicitly not recommended or implemented here:

- remove or change `/convert`, `/document/convert`, `image`, `output_format`, or `conversion_type`
  (including tightening legacy names so they require their named input family);
- remove input spelling aliases such as `jpeg` or `markdown`;
- remove or rename `max_upload_mb`, the descriptor `accept` list, per-family option unions, or any
  environment value, or replace silent numeric/mode fallback with startup validation errors;
- remove one of the deployment configuration files or the intentional OCR startup fallback;
- change the success response from a direct binary attachment to a JSON envelope or signed URL.

## Evidence appendix

Environment: Python 3.12.3, pytest 9.2.0, ruff 0.17.6, Node v18.19.1, Linux
`7.0.0-1018-aws` aarch64. Dependencies were installed in `/tmp/321convert-i38-venv` with
`pip install -r requirements-dev.txt` (exit 0).

Baseline commands and results before any repository edit:

```sh
git ls-remote origin refs/heads/master
# 431ec61b0e43d6fe06f2e65cff994ea0734608f9 refs/heads/master

/tmp/321convert-i38-venv/bin/pytest -q
# 328 passed, 2 skipped, 16 deselected in 22.66s

/tmp/321convert-i38-venv/bin/ruff check .
# All checks passed! (exit 0)

/tmp/321convert-i38-venv/bin/ruff format --check .
# 43 files already formatted (exit 0)

/tmp/321convert-i38-venv/bin/python /tmp/probe_public_api_i38.py
# exit 0; 8 routes; 8 families; 21 input extensions; 16 output-format entries;
# 26 family/output pairs; 26 converters; 4 public options

/tmp/321convert-i38-venv/bin/python /tmp/probe_error_edges_i38.py
# exit 0; forced ordinary branches observed: 413, 429 with Retry-After, 503 with Retry-After: 15, 504

PORT=8123 /tmp/321convert-i38-venv/bin/python app.py
# local normal dev entry point; /health 200, /api/formats 200, POST /api/convert png->jpg 200,
# 290 bytes, image/jpeg, SHA-256 97425c5919040a626a91eaf340e48318b3da07aea2b3a80ac636b7b730a397f5

PORT=8124 /tmp/321convert-i38-venv/bin/gunicorn --workers 1 --threads 4 --timeout 150 \
  --graceful-timeout 30 --max-requests 1000 --max-requests-jitter 100 \
  --limit-request-line 4094 --limit-request-fields 50 --access-logfile - \
  --access-logformat '%(h)s "%(r)s" %(s)s %(b)s %(M)sms' app:app
# exact Procfile/Gunicorn command locally; /health 200 and POST /api/convert 200 with same JPEG bytes/hash
```

Final verification after adding this inventory and its regression fixtures:

```sh
/tmp/321convert-i38-venv/bin/ruff check .
# All checks passed! (exit 0)

/tmp/321convert-i38-venv/bin/ruff format --check .
# 45 files already formatted (exit 0)

/tmp/321convert-i38-venv/bin/pytest -q
# 337 passed, 2 skipped, 16 deselected in 20.51s

/tmp/321convert-i38-venv/bin/pytest -q tests/test_public_api_inventory.py
# 9 passed in 0.49s

PORT=8124 /tmp/321convert-i38-venv/bin/python app.py
# local normal dev entry point; /health 200, /api/formats 200 at 2578 bytes,
# POST /api/convert png->jpg 200, 290 bytes, image/jpeg,
# SHA-256 97425c5919040a626a91eaf340e48318b3da07aea2b3a80ac636b7b730a397f5
```

The 2 baseline skips are platform-specific spawn idle-worker tests on this forkserver Linux host;
the 16 deselected tests are opt-in browser e2e tests. No live deployment, external account, secret,
or paid endpoint was accessed.

Independent review supplement, 2026-12-10, after rebasing the inventory onto default-branch commit
`9c5435055aa92877531bcbf3d48d44ddc23b0d77` and expanding the regression fixtures to cover the
descriptor copies, exact legacy target-selector mismatch behavior, response `Content-Length`, and
empty cache-buster semantics, multipart request overhead, and rate-limit ordering. The review environment used `/tmp/321convert-i67-venv`; `TMPDIR=/tmp`
was required because the fleet-default temporary path is long enough to make multiprocessing's
forkserver socket exceed the Linux `AF_UNIX` path limit:

```sh
git ls-remote origin refs/heads/master
# 9c5435055aa92877531bcbf3d48d44ddc23b0d77 refs/heads/master

TMPDIR=/tmp /tmp/321convert-i67-venv/bin/pytest -q  # on master baseline
# 337 passed, 2 skipped, 16 deselected

TMPDIR=/tmp /tmp/321convert-i67-venv/bin/pytest -q  # on this rebased inventory branch
# 352 passed, 2 skipped, 16 deselected in 20.35s

TMPDIR=/tmp /tmp/321convert-i67-venv/bin/pytest -q tests/test_public_api_inventory.py
# 15 passed in 0.91s

/tmp/321convert-i67-venv/bin/ruff check .
# All checks passed! (exit 0)

/tmp/321convert-i67-venv/bin/ruff format --check .
# 46 files already formatted (exit 0)

PORT=8171 TMPDIR=/tmp /tmp/321convert-i67-venv/bin/python app.py
# local normal dev entry point; /health 200, /api/formats 200 at 2578 bytes,
# POST /api/convert png->jpg 200, 287 bytes, image/jpeg, Content-Length: 287,
# SHA-256 eefef265a0b428e2ad38f4639468c972bddf399a748e8bc5a22035d47e01cd50

PORT=8172 TMPDIR=/tmp /tmp/321convert-i67-venv/bin/gunicorn --workers 1 --threads 4 --timeout 150 \
  --graceful-timeout 30 --max-requests 1000 --max-requests-jitter 100 \
  --limit-request-line 4094 --limit-request-fields 50 --access-logfile - \
  --access-logformat '%(h)s "%(r)s" %(s)s %(b)s %(M)sms' app:app
# exact Procfile/Gunicorn command locally; /health 200 and POST /api/convert 200
# with the same 287 JPEG bytes/hash; clean TERM shutdown

TMPDIR=/tmp /tmp/321convert-i67-venv/bin/pytest -m e2e -q
# 15 passed, 1 failed, 351 deselected in 37.64s; the only failure was the pre-existing
# chromium flake tests/e2e/test_ui.py::test_keyboard_reaches_drop_zone waiting for
# Page.expect_file_chooser. The same failure is tracked in open issue #79 and is not
# caused by this documentation/test-inventory diff.
```

## Unverified / owner-gated

- Real traffic use of legacy aliases and `/api/formats` outside this repository cannot be measured
  without owner-controlled deployment logs. Deprecation or removal is therefore owner-gated.
- Live Render interpretation of `render.yaml`, runtime `PORT`, and current deployed environment is
  owner-gated. The local exact-command probe is evidence, not live deployment proof.
- Browser e2e tests are opt-in and were not part of the default baseline count. They require a
  browser install but no live service; if run, they still cover only finite examples.
- The inventory does not prove conversion parser fidelity for every format or input; it maps routes,
  configuration, and representative observable contracts only.

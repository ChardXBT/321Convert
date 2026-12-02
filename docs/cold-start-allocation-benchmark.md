# Cold-start and allocation-cost benchmark

This report records the offline reverification requested in issue #31. It is a finite measurement of generated fixtures on one Linux VM, not a whole-system or hosting-platform guarantee.

## Baseline and scope

- Starting default-branch commit: `431ec61b0e43d6fe06f2e65cff994ea0734608f9` (`master`, also the initial branch head).
- Benchmark JSON head field: `431ec61b0e43d6fe06f2e65cff994ea0734608f9` because the full run was started before the additive benchmark harness was committed.
- Benchmark harness: `scripts/benchmark_cold_start.py` (schema `321convert-cold-start-benchmark-v1`), committed in `eed4c14`.
- Exact full benchmark command:

  ```sh
  /usr/bin/time -v .venv/bin/python scripts/benchmark_cold_start.py --output /tmp/coldbench-full.json
  ```

- Full benchmark result: exit 0, wall 287.248 s, harness peak RSS 179,672 KiB, 416/416 artifacts validated, 0 conversion failures.
- Raw repeated measurements are preserved in `docs/cold-start-allocation-benchmark.json` (793,567 bytes); the Markdown tables below are medians/aggregates from that artifact.
- Repetitions: bare-Python launch n=7; import probes n=7; server starts n=5; in-process route repeats n=25 per route/mode; conversion cold medians n=3 and warm medians n=5 for every one of the 26 registry destinations.
- Controls: generated fixture files only; loopback-only servers; `CONVERSION_ISOLATION` was set explicitly to `inline` or `process` for each measurement. Benchmark children used `PYTHONDONTWRITEBYTECODE=1`, a controlled local difference noted in the JSON; the normal-entry-point smoke run below did not use that override.
- Related-work boundary: open PR #44/issue #37 measures throughput/energy and explicitly leaves startup-layer analysis to this issue. Open PR #56/issue #34 now covers dependency footprint, import surface, absent-backend behavior, and optional-dependency questions (including the fact that preload excludes OCR); this report therefore records only the allocation facts needed for startup cost and does not propose dependency removal. Open PR #55/issue #32 covers worker interruption protocol tests, and open PR #43/issue #35 covers test ordering; neither is application cold-start work.

## Environment

- OS/platform: `Linux-7.0.0-1018-aws-aarch64-with-glibc2.39`, machine `aarch64`, kernel `7.0.0-1018-aws`.
- CPU: 4 vCPUs, ARM Neoverse-N1 (`CPU part 0xd0c`); about 15 GiB RAM and 4 GiB swap were visible.
- Python: `3.12.3 (main, Aug 31 2026, 10:18:26) [GCC 13.3.0]`.
- Relevant package versions: Flask 3.1.3, gunicorn 27.0.1, Pillow 13.0.0, pillow-heif 1.9.0, pypdfium2 5.15.2, openpyxl 3.1.5, xhtml2pdf 0.2.29, python-docx 1.2.0, pypdf 7.2.0, nh3 0.3.8, Markdown 3.11.4, rapidocr 3.10.0, onnxruntime 1.32.0, pytest 9.2.0.
- OCR model preparation command was run before benchmarking: `.venv/bin/python -m conversions.ocr_models`; it printed `OCR_MODELS_READY`. Therefore OCR timings are model-verification/engine-start costs, not first-download costs.
- No cgroup memory ceiling was visible on the VM (`memory_limit=None`); the runner used `CONVERSION_MEMORY_BYTES=268435456` and `concurrency=2` in this environment. Docker was unavailable, so no 512 MiB container gate was run.

## Measurement definitions

- **Bare process launch**: `.venv/bin/python -c pass` under `/usr/bin/time`.
- **Internal import time**: `perf_counter` around the import/preload call inside the probe child.
- **External probe wall/RSS**: wall and peak RSS of the benchmark probe executable. That executable itself imports benchmark harness modules, so these are conservative host-process costs and are *not* subtracted layer costs.
- **Inline cold/warm**: a fresh subprocess using `CONVERSION_ISOLATION=inline`; cold is the first conversion, warm is the median of five after a prime in the same subprocess.
- **Process cold/warm**: a fresh subprocess using `CONVERSION_ISOLATION=process`; cold includes Linux forkserver creation and `conversions.preload()`, while warm primes that forkserver once and reports the median of five conversions. Conversion wall excludes outer Python process launch, but includes worker creation, input serialization, conversion, result serialization, teardown and join.
- **Child CPU/VmHWM/VmData**: recorded from the conversion child's `wait4` usage and `/proc/self/status`. CPU includes conversion-child interpreter initialization; `VmHWM` is peak resident memory, while `VmData` is virtual data allocation at exit and is not resident memory.

## Process and import layer costs

Bare `.venv/bin/python -c pass` launch: median **17.736 ms**, min 16.866 ms, max 19.456 ms, peak RSS 8516 KiB, n=7.

| Layer | internal median ms | external probe wall median ms | external peak RSS median MiB | note |
|---|---:|---:|---:|---|
| `core.registry` | 20.716 | 141.139 | 24.7 | `describe()` median 0.065 ms |
| `flask` | 110.591 | 263.475 | 32.7 |  |
| `conversions` package | 36.292 | 163.459 | 26.1 |  |
| `conversions.preload()` | 573.604 | 897.610 | 90.1 | plus conversions import median 35.961 ms |
| `app` module | 124.042 | 280.644 | 33.1 |  |
| RapidOCR engine after preload | 693.610 | 1661.969 | 127.4 | preload+imports median 607.434 ms |

Heavy-preload step medians (memory columns are the probe process after that step):

| preload step | step median ms | VmHWM MiB | VmData MiB |
|---|---:|---:|---:|
| `pillow_and_heif_registration` | 19.628 | 32.9 | 19.2 |
| `markdown` | 14.839 | 34.0 | 20.5 |
| `nh3` | 0.948 | 35.4 | 20.5 |
| `openpyxl` | 143.330 | 55.5 | 252.9 |
| `pypdf` | 74.226 | 68.7 | 261.1 |
| `pypdfium2` | 16.534 | 71.7 | 262.6 |
| `python-docx` | 66.329 | 75.0 | 266.3 |
| `pdf_render_xhtml2pdf` | 227.782 | 90.2 | 281.0 |

The openpyxl preload step is the largest virtual-allocation jump: median VmData rose from about 20.5 MiB before that step to 252.9 MiB after it, while resident peak rose only to about 55.5 MiB. An environment check showed `numpy` absent before `import openpyxl` and present afterward (numpy 2.5.5), consistent with openpyxl's optional NumPy integration importing NumPy in this dependency set. The later final preload state was about 90.2 MiB resident versus 281.0 MiB virtual data. Thus large `VmData` values are virtual allocations that are not proportional resident memory in this environment. The final harness did not isolate their exact native-library source, and a supplementary preload probe showed the same roughly 285.5 MiB `VmData` with `Threads: 1` both with default thread environment and with `OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1`; thread count alone does not explain the reservation here. This is measurement evidence only; changing preload, memory-limit, or dependency policy is outside this issue and partly belongs to issue #34.

Forkserver/process control plane:

- First `warm_up()` / preload: median **716.355 ms**, min 710.680, max 724.725, n=5.
- Later `_start_worker()` return medians across five rounds: 3.208, 3.152, 3.251, 3.046, 3.140 ms. This is only the asynchronous process-start return.
- No-op worker `close()+join()` medians across the same rounds: 37.535, 35.484, 36.528, 35.682, 35.709 ms. Combined asynchronous start plus teardown is already roughly 38-39 ms before conversion work in this environment.

## Flask startup and registry routes

| server shape | startup to first health median ms | first `/api/formats` median ms | repeated `/api/formats` median ms | process-tree VmHWM sum median MiB |
|---|---:|---:|---:|---:|
| `flask-dev` | 1019.341 | 1.814 | 1.433 | 131.5 |
| `gunicorn` | 606.178 | 3.076 | 1.076 | 155.0 |

In-process Flask test-client timings after import:

| isolation mode | route | first ms | repeated median ms |
|---|---|---:|---:|
| inline | `/` | 14.181 | 0.877 |
| inline | `/api/formats` | 2.410 | 0.412 |
| inline | `/health` | 0.668 | 0.452 |
| process | `/` | 14.397 | 0.871 |
| process | `/api/formats` | 3.013 | 0.428 |
| process | `/health` | 1.169 | 0.501 |

The first `/` response costs about 14 ms because index rendering prepares family/destination presentation data. Registry-only `/api/formats` is much cheaper. Once the process is already running, repeated loopback HTTP `/api/formats` measurements are around 1 ms and in-process calls are around 0.4 ms.

## Generated conversion workloads

Fixture sizes and SHA-256 inputs:

| fixture | bytes | SHA-256 |
|---|---:|---|
| `csv` | 23 | `c5be87666c1247a6a7fbcb8edc020281eb34086a52d6df855cd2233ccebfab7a` |
| `docx` | 37313 | `f6b4f678511915ab421ca97757c0d7db3ff78c8e183b86ff1a2c08e77aa6e4ff` |
| `html` | 99 | `2edfb246cc5c3c6fe00d1abb21bd7844c9d8f633fed1a9a9c6e470b8565cdc85` |
| `image` | 6901 | `c90c46ae74b8a4cd7bd2edbbc2d1b8966d82e3c59c32e7bbc2b1c89bcbf29b56` |
| `markdown` | 59 | `9bd1e5f503c69c360eb9ca61f87d46d00f4d6a3de0082747f9249d7819dd9b40` |
| `pdf` | 1381 | `990cfd37b0926700b3c58cdf5640a3db1c4781dbcc3b04f53241171a4af77c1a` |
| `spreadsheet` | 4988 | `c4fcdb9b4488a13fa06e46a4f89861097277dec90605c7a22466cb4953624e05` |
| `text` | 30 | `1caf69b7dc77ada097c18cc0a227f9d6e3ec26cf9303df928152837de5ba11be` |


Conversion medians. `CPU` is process-child user+system CPU for warm process rows. RSS is child `VmHWM`; `VmData` is virtual data allocation, not resident memory.

| workload | inline cold ms | inline warm ms | process cold ms | process warm ms | process child CPU ms | process child RSS MiB | process child VmData MiB | output bytes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `csv->xlsx` | 187.341 | 6.964 | 760.462 | 56.988 | 47.664 | 69.0 | 281.5 | 4875 |
| `docx->html` | 114.175 | 22.821 | 780.124 | 81.362 | 72.636 | 72.4 | 284.4 | 1144 |
| `docx->pdf` | 811.650 | 109.814 | 1203.072 | 520.243 | 504.986 | 123.0 | 333.4 | 44862 |
| `docx->txt` | 109.976 | 22.085 | 778.775 | 78.053 | 69.332 | 72.4 | 284.4 | 107 |
| `html->pdf` | 723.307 | 79.184 | 1166.856 | 461.549 | 444.337 | 116.5 | 327.7 | 43556 |
| `image->avif` | 118.073 | 47.147 | 800.655 | 128.960 | 120.478 | 79.5 | 309.5 | 3145 |
| `image->bmp` | 66.888 | 1.541 | 760.019 | 74.979 | 66.717 | 68.0 | 282.2 | 151254 |
| `image->gif` | 75.659 | 9.198 | 781.230 | 84.523 | 76.098 | 69.1 | 282.2 | 4925 |
| `image->heic` | 130.344 | 63.218 | 834.416 | 161.539 | 170.967 | 86.8 | 318.9 | 7481 |
| `image->ico` | 74.271 | 6.809 | 767.937 | 79.061 | 70.905 | 68.2 | 282.2 | 4117 |
| `image->jpg` | 69.242 | 1.958 | 758.122 | 74.006 | 66.065 | 68.5 | 282.2 | 5839 |
| `image->pdf` | 95.207 | 7.066 | 771.886 | 81.075 | 72.795 | 68.9 | 282.2 | 8313 |
| `image->png` | 68.987 | 4.245 | 760.619 | 76.843 | 68.736 | 68.0 | 282.2 | 6901 |
| `image->tiff` | 69.205 | 2.350 | 761.366 | 77.318 | 68.986 | 68.4 | 282.2 | 7536 |
| `image->txt` | 1354.732 | 308.135 | 2002.373 | 1310.880 | 1291.223 | 193.4 | 365.8 | 36 |
| `image->webp` | 75.481 | 7.624 | 762.367 | 80.845 | 72.483 | 68.6 | 282.2 | 3514 |
| `markdown->html` | 384.451 | 1.512 | 781.645 | 66.102 | 57.845 | 67.6 | 281.6 | 768 |
| `markdown->pdf` | 744.824 | 85.084 | 1178.569 | 485.221 | 470.639 | 117.2 | 328.9 | 43881 |
| `pdf->docx` | 192.587 | 32.786 | 781.706 | 87.996 | 77.852 | 72.7 | 284.2 | 36610 |
| `pdf->jpg` | 80.624 | 24.984 | 772.065 | 77.032 | 68.776 | 90.0 | 281.5 | 37217 |
| `pdf->png` | 121.468 | 69.293 | 801.562 | 121.451 | 112.954 | 90.0 | 281.5 | 18049 |
| `pdf->txt` | 105.523 | 1.561 | 733.397 | 46.275 | 38.477 | 66.7 | 281.5 | 35 |
| `spreadsheet->csv` | 184.681 | 4.542 | 750.977 | 52.192 | 43.418 | 68.7 | 281.5 | 95 |
| `spreadsheet->pdf` | 884.581 | 94.319 | 1339.849 | 491.941 | 477.588 | 117.8 | 329.0 | 44299 |
| `text->html` | 13.527 | 0.154 | 795.094 | 40.621 | 32.190 | 66.6 | 281.5 | 636 |
| `text->pdf` | 699.484 | 89.599 | 1187.967 | 463.631 | 441.236 | 115.4 | 327.6 | 22653 |

Interpretation of the matrix:

- `text->html` is the lightest conversion: inline cold median 13.527 ms, inline warm median 0.154 ms, process warm median 40.621 ms. The warm process floor matches the measured process lifecycle cost rather than conversion-library work.
- Ordinary image/PDF/text conversions that reuse the forkserver preload have warm isolated costs around 40-162 ms; PDF rendering/generation has warm isolated costs around 462-520 ms in these small fixtures.
- `image->txt` is qualitatively different because OCR is intentionally lazy and is not part of `conversions.preload()`: inline warm median 308.135 ms reuses the same in-process OCR engine, while process warm median 1,310.880 ms constructs the OCR engine in each fresh isolated child. Any OCR preloading or caching change is a behavior/resource-policy decision, not a measurement-only optimization.
- Inline cold medians include lazy converter-library imports, so they cannot be compared directly with process cold medians as pure conversion work. Process cold additionally includes forkserver startup/preload.
- Direct-runner conversion measurements use the benchmark executable as the multiprocessing main module. That is a controlled runner-boundary measurement, not a claim about production HTTP end-to-end latency; the normal-entry-point smoke run below checks the production-shaped path.

### Output hashes

Canonical hashes normalize only documented volatile container metadata (ZIP timestamps, DOCX core properties, XLSX calc chain, selected PDF IDs/dates). Raw variants show that several PDF/ZIP-family outputs are not byte-for-byte deterministic even when canonical content matched.

| workload | raw hash variants | canonical hash variants | canonical SHA-256 |
|---|---:|---:|---|
| `csv->xlsx` | 3 | 1 | `30832c69b0084a23771147cb4cc931cbad7a69c5ebe3cc66af7451f5f7e9e0e6` |
| `docx->html` | 1 | 1 | `676bb8ba9f27ff44339729db37fbfcfcd11aea43c2cad087e74c501216d6639e` |
| `docx->pdf` | 5 | 1 | `5b95639a4a7c12953ea4c08cb33949b03c4a4a2427a4fab560bf5b83ab979d5c` |
| `docx->txt` | 1 | 1 | `ef799a321d5a826ba56b0c9eb249150ebcb3d17fa66c21053ff801e87d8b7cc1` |
| `html->pdf` | 5 | 1 | `1842f48c85b5b2b94148fcc22585120f75c35e144b5b17af3990c0122b1fa7be` |
| `image->avif` | 1 | 1 | `6c61c765f1d92801daed05502d80cc2c917b28ad3f96fa76f94abf25fed3558a` |
| `image->bmp` | 1 | 1 | `c20f755eee84d903c0c4c69a0a5ad18cda7006a06fce3d76c4722fb438510794` |
| `image->gif` | 1 | 1 | `0dca0987d66edda4b928edef7c362cd715fa9c343a341097d5cd4d5476599950` |
| `image->heic` | 1 | 1 | `2cf6ca31f7e28d974a361bb844145cddfa3fb590e4fb195cf70df8dbcd86d7a4` |
| `image->ico` | 1 | 1 | `c20408125e3fa715693de850c55182e786bc4a209dea19faac0956071b159b60` |
| `image->jpg` | 1 | 1 | `aed89be08eef7155e820119c577baf1770860c89532b89919d589c19bda0dbfa` |
| `image->pdf` | 5 | 1 | `62cae1b0680d3adc869c0450378371b55af56f283a20b4bfb12bd3fb90567388` |
| `image->png` | 1 | 1 | `c90c46ae74b8a4cd7bd2edbbc2d1b8966d82e3c59c32e7bbc2b1c89bcbf29b56` |
| `image->tiff` | 1 | 1 | `c6aa33ddfa41b5ef8767e39ecf5daf8fbd748af75742d8dd55ef012191383629` |
| `image->txt` | 1 | 1 | `ede0c4afd985600b6b6676b1b206a0832cce6dc2aadbecafb9066c570873a21a` |
| `image->webp` | 1 | 1 | `22cfe60062ee775fb1896c5dc470450c70c8c3146cdf284c230c8b181cf304cd` |
| `markdown->html` | 1 | 1 | `00c0180a4746fc14dbf99c39fa719a7c94e9efe9a91a8529f6f00f6861a97023` |
| `markdown->pdf` | 5 | 1 | `9689bf37efcf19058cf63165779c0a5863c62dd13b396fea5fe382ab9492b947` |
| `pdf->docx` | 2 | 1 | `7e56d9e0298ab20fd2e5e57db2828120b5f0eb02cb19196e2697278e02f17464` |
| `pdf->jpg` | 1 | 1 | `80cc9a362fd0c0890cdfc3b73a4f19461680cf92f5b51b2bdc4dede66077c53e` |
| `pdf->png` | 1 | 1 | `54208f1e929a7537ca7f00af6337e379a1ac157f1e032fd014daa086059114ee` |
| `pdf->txt` | 1 | 1 | `b44c4fbf27817424583778a2ae766ef11498e36fc89c360cb41b69d1c92a5c1b` |
| `spreadsheet->csv` | 1 | 1 | `e4590fd7b6b423abc057364ba5ad01a48047a330e6180b78b655722fd414e9eb` |
| `spreadsheet->pdf` | 5 | 1 | `e96b520b6e950e9eab21b4df8a37ee9da44e1e85408166c21b52aa352eecca36` |
| `text->html` | 1 | 1 | `3e19391fc6c9785a3471647a24fadd4bed5232977d4135fc8819661c038020c5` |
| `text->pdf` | 5 | 1 | `d0c34265e407f8861020f370b29cfb723138fc609aba24fd0a2e243e9da3dc54` |

All 26 workloads had canonical output parity between inline and process modes. Artifact validation passed for all 416 conversion outputs. No conversion row failed.

## User-visible error parity

The Flask test-client matrix compared status, exact JSON/body bytes, and content type/length/disposition headers for inline and process modes in two repetitions each. Exact parity was true for **9/9** cases: `binary_text`, `damaged_docx`, `encrypted_pdf`, `missing_file`, `quality_above_range`, `truncated_image`, `unsupported_extension`, `valid_png_to_jpg`, `wrong_family_target`. This included one successful PNG-to-JPEG control and eight failure cases covering unsupported input type, wrong-family target, quality validation, truncated image, encrypted PDF, damaged DOCX, binary text, and missing file.

## Sub-5 ms feasibility by layer

A sub-5 ms startup is **infeasible on this host** for every meaning of startup that involves launching Python, importing the web application, starting a server, warming process isolation, or completing an isolated conversion:

1. Bare Python `-c pass` alone has a median launch cost of 17.736 ms, already more than triple a 5 ms budget before Flask or repository code is imported.
2. Importing the registry alone costs about 20.716 ms internally; Flask about 110.591 ms; the application module about 124.042 ms; heavy conversion preload about 573.604 ms after importing `conversions`; OCR engine construction about 693.610 ms after that preload.
3. Measured server startup to first health is about 606.178 ms for the production-shaped Gunicorn command and 1019.341 ms for Flask development startup. That ordering is not a causal claim; the Gunicorn measurement includes the configured OCR model-preparation hook, while Flask development startup does not. Neither shape is close to 5 ms.
4. Forkserver warm-up costs about 716.355 ms. Even after that, the no-op worker lifecycle costs roughly 38-39 ms end-to-end, so process-isolated conversions cannot meet 5 ms on this host.
5. Sub-5 ms is possible only for already-running warm operations: repeated registry-only route handling (`/api/formats`, about 0.4 ms in-process or about 1 ms loopback HTTP) and very small warm inline conversions such as `text->html` (0.154 ms median). Those are not cold-start numbers and do not establish a whole-system guarantee.

No optimization is proposed here because the issue requested measurement/reverification. Any claimed speedup must prove exact output/error parity on comparable hardware. In particular, removing process isolation or preloading OCR would trade safety/resource behavior for speed and is unsupported by this finite benchmark.

## Independent verification

Commands and exact results on the final harness commit before this report file was added:

```sh
.venv/bin/ruff check .
# All checks passed!

.venv/bin/ruff format --check .
# 44 files already formatted

.venv/bin/pytest -q tests/test_runner.py::test_process_png_to_jpg tests/test_runner.py::test_timeout_kills_child tests/test_runner.py::test_child_conversion_error_surfaces tests/test_runner.py::test_child_crash_maps_to_crashed tests/test_runner.py::test_limit_memory_bounds_allocation tests/test_runner.py::test_run_process_send_retry_failure_cleans_both_workers tests/test_runner.py::test_run_process_poll_error_cleans_worker tests/test_images.py::test_bomb_png_rejected tests/test_images.py::test_truncated_jpeg_rejected tests/test_images.py::test_psd_rejected tests/test_images.py::test_jpeg_named_png_still_converts tests/test_images.py::test_animation_too_large_keeps_first_frame tests/test_images.py::test_max_dimension_below_minimum_rejected tests/test_images.py::test_quality_validation tests/test_pdf.py::test_user_password_pdf_rejected tests/test_pdf.py::test_blank_pdf_notes_no_text tests/test_pdf.py::test_pdf_render_bitmap_capped tests/test_pdf.py::test_pdf_render_page_cap tests/test_pdf.py::test_pdf_page_limit tests/test_spreadsheets.py::test_formula_strings_neutralized tests/test_spreadsheets.py::test_chart_sheet_by_name_is_a_clear_422 tests/test_spreadsheets.py::test_empty_sheet_422 tests/test_spreadsheets.py::test_cell_cap tests/test_spreadsheets.py::test_csv_to_xlsx_keeps_codes_and_long_numbers_exact tests/test_spreadsheets.py::test_binary_csv_rejected tests/test_documents.py::test_damaged_docx_rejected tests/test_documents.py::test_html_to_pdf_no_network_no_scripts tests/test_documents.py::test_html_size_limit tests/test_documents.py::test_binary_text_rejected tests/test_security.py::test_zip_slip_xlsx_rejected tests/test_security.py::test_not_office_zip_rejected tests/test_security.py::test_archive_bomb_rejected tests/test_security.py::test_damaged_pdf_no_parser_leak tests/test_security.py::test_oversized_request_413 tests/test_api.py::test_output_size_rejected_before_read
# 35 passed in 3.81s

/usr/bin/time -v .venv/bin/pytest -q
# 328 passed, 2 skipped, 16 deselected in 20.47s
# outer elapsed 21.70 s; maximum resident set size 536,228 KiB; exit 0
```

The 2 skips are spawn-platform-only idle-worker tests and the 16 deselected tests are opt-in browser end-to-end tests.

Normal offline entry-point verification used the exact Procfile-shaped command:

```sh
.venv/bin/gunicorn --workers 1 --threads 4 --timeout 150 --graceful-timeout 30 \
  --max-requests 1000 --max-requests-jitter 100 --limit-request-line 4094 \
  --limit-request-fields 50 --access-logfile - \
  --access-logformat '%(h)s "%(r)s" %(s)s %(b)s %(M)sms' app:app
/usr/bin/time -v .venv/bin/python scripts/smoke_service.py --base-url http://127.0.0.1:8000
```

Result: exit 0, `All service probes passed; health stayed stable.` The smoke run covered image/HEIC roundtrip, text/DOCX/HTML/Markdown/XLSX/CSV/PDF conversions, unsupported-input HTTP 400, OCR image/PDF probes, parallel OCR/PDF work, and a post-work image conversion. Its measured examples included `sample.png -> jpg` 0.34 s, `sample.txt -> pdf` 0.47 s, `scan.png -> txt` 2.47 s, `scan.pdf -> txt` 3.83 s, and final `after.png -> jpg` 0.07 s. Total smoke wall time was 18.42 s. The server was stopped afterward and port 8000 was verified closed.

## Unverified and owner-gated items

- No Docker 512 MiB container or deliberate OOM kill test was run because Docker is unavailable on this VM.
- No deployed host, live service, account, secret, paid endpoint, or marketplace was accessed.
- The VM has no cgroup memory ceiling; host/container memory enforcement under the owner's production cgroup shape remains unverified here.
- Package-footprint reduction, optional OCR dependency packaging, preload policy, thread-count policy, memory-limit values, and whether to trade process isolation for latency are owner/product/security decisions and are not made in this measurement task.
- These finite generated fixtures do not prove worst-case behavior for large, malicious, or heterogeneous real-world inputs, nor a whole-system startup guarantee on other hardware or deployment platforms.

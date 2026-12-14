# Worker interruption: outcome and temporary-output evidence

What `tests/test_worker_interruption.py` (with `tests/worker_fakes.py`)
establishes about `core/runner.py` and the request path in `app.py`, and —
equally important — what it does not establish. Issue #36's finite slot model
is separate work: that model covers slot acquisition, terminal disposition and
release ordering; this file covers the filesystem side of worker interruption.

## The commit point

A conversion has exactly one commit point: the child's single
`result_conn.send(...)` in `core/runner.py` (`_worker_main`). Everything the
child does before that send — decoding the input, writing `output_path` — is
uncommitted and can be interrupted at any byte boundary. First-party
converters are synchronous: they write and close the output before constructing
`ConversionResult`, so a truthful `ok: true` report is made only after that
write. The runner cannot independently prove that the bytes form a valid output
file; the app does reject a reported path that is missing. The parent treats
pipe EOF, timeout, crash and malformed messages as
`ConversionCrashed`/`ConversionTimeout`, never as a result (`_decode_message`,
`tests/test_worker_protocol.py`).

## Cases shown

All cases run real child processes (`forkserver` where available, `spawn`
otherwise) with fake worker mains installed via `runner._worker_main`; inputs
are the generated samples in `tests/samples.py`.

| Case | Interruption | Expected | Test |
|------|--------------|----------|------|
| Pre-commit, timeout | child writes truncated output, hangs; parent `CONVERSION_TIMEOUT` fires, `proc.kill()` | `ConversionTimeout`; truncated file on disk is never returned; next call converts | `test_timeout_never_returns_partial_output`, `test_app_timeout_publishes_nothing_and_recovers` |
| Pre-commit, silent exit | child writes truncated output, `os._exit(1)` without sending | pipe EOF -> `ConversionCrashed`; partial file never returned; next call recovers | `test_crash_before_commit_never_returns_partial_output`, `test_app_crash_before_commit_publishes_nothing` |
| Terminal failure, partial output | child writes truncated output, then reports a user error | `ConversionError`; partial file never returned or published; next call recovers | `test_error_after_partial_write_never_returns_output`, `test_app_error_after_partial_write_publishes_nothing` |
| Post-commit, worker death | child writes complete output, sends result, dies | committed result still returned; file decodes as a complete JPEG; HTTP 200 serves it | `test_committed_result_survives_worker_death`, `test_app_committed_output_survives_worker_death` |
| Post-commit, missing output | child reports success for a path never written | app `is_file()` guard -> `ConversionCrashed("NoOutput")` -> 422 | `test_app_missing_output_after_commit_is_crash` |
| Restart, dead idle slot | pre-spawned idle worker found dead | discarded, closed, joined; fresh worker serves the call | `test_take_idle_discards_dead_worker` (tests/test_runner.py) |
| Restart, after interruption | any of the above | the next `runner.run` / POST succeeds | recovery half of the tests above |
| Parent death | whole process group SIGKILLed mid-request | `321convert-*` temp dir with upload + partial output is still present immediately after parent death; the test removes it | `test_sigkilled_parent_leaves_tempdir_without_app_cleanup` |

Protocol-level decode coverage (mocked pipes) lives in
`tests/test_worker_protocol.py`, including the EOF-after-`poll` branch
(`test_eof_after_poll_is_crashed`).

## What the filesystem and OS evidence establishes

- **Partial output is observable but never published.** The spy in
  `_spy_on_output` reads `output.jpg` inside the request temp dir during
  exception propagation — after `runner.run` raised, before
  `TemporaryDirectory` cleanup — and finds exactly the fake's truncated
  bytes. The response is a JSON error; the partial bytes never appear in it,
  and the directory is gone afterwards. At runner level the same truncated
  bytes sit in `tmp_path` unpublished because `run` raised instead of
  returning a `ConversionResult`.
- **Committed output is complete for the exercised success path.**
  `report_complete_then_exit` writes a real JPEG, sends the result, then dies;
  the parent still returns it and Pillow fully decodes it. This exercises the
  first-party converter contract — file write finishes before `ConversionResult`
  is constructed and sent — for one generated image conversion; it is not a
  proof of every converter or output format.
- **Workers do not survive interruption.** `proc.kill()` + `join` in
  `_run_process`'s `finally`, plus `_assert_workers_reaped`, show no child
  outlives a timeout or crash; the next call gets a fresh worker.
- **The guarantee ends at parent death.** `TemporaryDirectory` cleanup runs
  in the request thread; SIGKILL cannot run it. The subprocess test kills a
  real parent mid-conversion and finds the leftover directory byte-for-byte.
  The dead application cannot reclaim it; any later removal is external to this
  codebase (manual cleanup or an OS/system tmp cleaner, if one is configured).

## What it does not establish

- These are finite tests on one platform (Linux, `forkserver`). The `spawn`
  idle-worker paths are covered only where the suite already exercises them;
  Windows/macOS behaviour is unverified here.
- It does not prove the absence of partial publication under *every*
  interleaving — e.g. a parent killed between `recv` and response build, or a
  child that reports a path outside the request temp dir. The protocol trusts
  the child's reported path and the first-party converter contract; it cannot
  validate output completeness generically, so a hostile child is out of scope.
- Filesystem durability (`fsync`, power loss) is not tested; evidence is
  page-cache level only.
- No whole-system guarantee is inferred: real deployments add gunicorn
  workers, proxies, OS tmp reapers and filesystems this suite does not
  simulate.

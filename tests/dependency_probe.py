"""Fresh-interpreter probe for dependency-load checks (issue #34).

Run as ``python tests/dependency_probe.py <mode> ...`` from the repo root.
Each invocation is a clean interpreter, so import state never leaks between
checks the way it would inside the pytest process.

Modes:

- ``imports`` -- snapshot ``sys.modules`` after importing ``core.registry``,
  ``conversions``, ``app`` and after ``conversions.preload()``. Prints one
  JSON object per step.
- ``absent <block> <family> <target> <input>`` -- install a meta-path blocker
  for the comma-separated top-level modules in ``block`` (``-`` for none),
  then run the converter through ``core.runner._run_inline`` -- the same
  ConversionError/ConversionCrashed mapping the worker uses -- and print one
  JSON object describing the outcome.
- ``measure <family> <target> <input>`` -- snapshot ``sys.modules`` and RSS
  after the import-light converter registry is loaded, run one conversion with
  production-default options, then print one JSON object with the added module
  roots, RSS delta and elapsed converter milliseconds.
"""

import gc
import json
import sys
import tempfile
import time
from pathlib import Path

WATCHED = {
    "PIL",
    "pillow_heif",
    "pypdf",
    "pypdfium2",
    "openpyxl",
    "docx",
    "lxml",
    "nh3",
    "markdown",
    "xhtml2pdf",
    "reportlab",
    "rapidocr",
    "onnxruntime",
    "cv2",
    "numpy",
    "cryptography",
    "flask",
    "werkzeug",
    "jinja2",
    "markupsafe",
}


def _rss_bytes() -> int:
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def _state() -> dict:
    third_party = set()
    for name, module in sys.modules.items():
        path = getattr(module, "__file__", None)
        if path and ("site-packages" in path or "dist-packages" in path):
            third_party.add(name.split(".")[0])
    return {
        "module_count": len(sys.modules),
        "rss_bytes": _rss_bytes(),
        "third_party_roots": sorted(third_party),
        "watched_loaded": sorted(WATCHED & {n.split(".")[0] for n in sys.modules}),
    }


def _snapshot(label: str) -> None:
    print(json.dumps({"label": label, **_state()}, sort_keys=True), flush=True)


def _imports() -> None:
    import core.registry  # noqa: F401

    _snapshot("core.registry")
    import conversions  # noqa: F401

    _snapshot("conversions")
    import app  # noqa: F401

    _snapshot("app")
    conversions.preload()
    _snapshot("preload")


def _absent(block_arg: str, family: str, target: str, input_path: str) -> None:
    block = set() if block_arg == "-" else set(block_arg.split(","))

    class _Blocker:
        def find_spec(self, fullname, path=None, target=None):
            if fullname.split(".")[0] in block:
                raise ModuleNotFoundError(f"No module named {fullname!r} (blocked)", name=fullname)
            return None

    sys.meta_path.insert(0, _Blocker())

    import conversions  # noqa: F401
    from core import runner
    from core.errors import ConversionCrashed, ConversionError

    outcome = {"block": sorted(block), "family": family, "target": target}
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory, f"output.{target}")
        try:
            result = runner._run_inline(family, target, Path(input_path), output, {"_stem": "probe"})
        except ConversionError as exc:
            outcome.update(outcome="user_error", message=str(exc))
        except ConversionCrashed as exc:
            outcome.update(outcome="crashed", error_type=str(exc))
        except BaseException as exc:  # noqa: BLE001 -- the probe reports whatever escapes
            outcome.update(
                outcome="escaped",
                error_type=type(exc).__name__,
                message=str(exc)[:200],
            )
        else:
            outcome.update(
                outcome="success",
                extension=result.extension,
                bytes=Path(result.path).stat().st_size,
            )
    print(json.dumps(outcome, sort_keys=True), flush=True)


def _measure(family: str, target: str, input_path: str) -> None:
    import conversions  # noqa: F401 -- imported before the baseline, matching application startup
    from core import registry, runner
    from core.errors import ConversionCrashed, ConversionError

    options = registry.validate_options(family, target, {})
    options["_stem"] = "dependency-probe"

    gc.collect()
    before_modules = set(sys.modules)
    before = _state()
    outcome = {"family": family, "target": target}
    started = time.perf_counter()
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory, f"output.{target}")
        try:
            result = runner._run_inline(family, target, Path(input_path), output, options)
        except ConversionError as exc:
            outcome.update(outcome="user_error", message=str(exc))
        except ConversionCrashed as exc:
            outcome.update(outcome="crashed", error_type=str(exc))
        except BaseException as exc:  # noqa: BLE001 -- the probe reports whatever escapes
            outcome.update(
                outcome="escaped",
                error_type=type(exc).__name__,
                message=str(exc)[:200],
            )
        else:
            outcome.update(
                outcome="success",
                extension=result.extension,
                bytes=Path(result.path).stat().st_size,
            )
        elapsed_ms = (time.perf_counter() - started) * 1000
        after_modules = set(sys.modules)
        after = _state()

    added_modules = after_modules - before_modules
    outcome.update(
        before=before,
        after=after,
        elapsed_ms=round(elapsed_ms, 3),
        modules_added=len(added_modules),
        module_names_added=sorted(added_modules),
        net_module_count_delta=after["module_count"] - before["module_count"],
        rss_delta_bytes=after["rss_bytes"] - before["rss_bytes"],
        third_party_roots_added=sorted(set(after["third_party_roots"]) - set(before["third_party_roots"])),
        watched_added=sorted(set(after["watched_loaded"]) - set(before["watched_loaded"])),
    )
    print(json.dumps(outcome, sort_keys=True), flush=True)


def main() -> None:
    mode = sys.argv[1]
    if mode == "imports":
        _imports()
    elif mode == "absent":
        _absent(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
    elif mode == "measure":
        _measure(sys.argv[2], sys.argv[3], sys.argv[4])
    else:
        raise SystemExit(f"unknown mode {mode!r}")


if __name__ == "__main__":
    main()

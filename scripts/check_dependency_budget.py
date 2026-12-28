"""Measure the installed dependency footprint of requirements.txt by converter
family. Dev/audit tool: run inside an environment that has the dependencies
installed (``pip install -r requirements-dev.txt``).

For every requirements.txt root it walks the installed dependency metadata
(``importlib.metadata``) the same way pip resolves it -- markers evaluated
against the extras each parent was requested with -- and sums the on-disk
size of every distribution in the closure. Roots are grouped by the converter
family that needs them; ``union`` is what a production install actually pays
for once shared dependencies are counted once.
"""

import argparse
import json
import sys
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "requirements.txt"

# requirements.txt line -> converter family. Shared render deps are listed
# under "documents" because pdf_render.py lives in the document pipeline and
# every ->pdf output funnels through it.
FAMILY_OF = {
    "flask": "web",
    "gunicorn": "web",
    "pillow": "image",
    "pillow-heif": "image",
    "pypdf": "pdf",
    "pypdfium2": "pdf",
    "openpyxl": "spreadsheet",
    "python-docx": "documents",
    "xhtml2pdf": "documents",
    "nh3": "documents",
    "markdown": "documents",
    "rapidocr": "ocr",
    "onnxruntime": "ocr",
}


def installed_distributions() -> dict[str, dict]:
    """canonical name -> {version, bytes, requires} for every installed dist."""
    import importlib.metadata as md

    dists = {}
    for dist in md.distributions():
        name = canonicalize_name(dist.metadata.get("Name") or dist.name)
        size = 0
        for file in dist.files or []:
            path = Path(dist.locate_file(file))
            try:
                if path.is_file() or path.is_symlink():
                    size += path.stat().st_size
            except OSError:
                continue
        dists[name] = {
            "version": dist.version,
            "bytes": size,
            "requires": dist.requires or [],
        }
    return dists


def _deps_for(dist: dict, extras: tuple[str, ...]) -> list[Requirement]:
    """Dependencies of `dist` that apply given the extras it was requested
    with. A marker like ``extra == "x"`` only holds when "x" was requested;
    environment markers (python_version, sys_platform, ...) still apply."""
    out = []
    for dep in dist["requires"]:
        req = Requirement(dep)
        if req.marker is None:
            out.append(req)
            continue
        env = {"extra": ""}
        if any(req.marker.evaluate({**env, "extra": extra}) for extra in extras) or req.marker.evaluate(env):
            out.append(req)
    return out


def closure(root: Requirement, dists: dict[str, dict]) -> set[str]:
    extras_by_name = {}
    stack = [(canonicalize_name(root.name), set(root.extras))]
    while stack:
        key, extras = stack.pop()
        if key not in dists:
            continue
        merged = extras_by_name.get(key, set()) | extras
        if extras_by_name.get(key) == merged:
            continue
        extras_by_name[key] = merged
        for req in _deps_for(dists[key], tuple(sorted(merged))):
            stack.append((canonicalize_name(req.name), set(req.extras)))
    return set(extras_by_name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit machine-readable output")
    parser.add_argument("--requirements", type=Path, default=REQUIREMENTS)
    args = parser.parse_args()

    roots = []
    for line in args.requirements.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            roots.append(Requirement(line))

    dists = installed_distributions()
    missing = [str(root) for root in roots if canonicalize_name(root.name) not in dists]
    if missing:
        print(f"not installed: {', '.join(missing)}", file=sys.stderr)
        return 2

    closures = {str(root): closure(root, dists) for root in roots}
    union = set().union(*closures.values())

    report = {
        "roots": {
            str(root): {
                "family": FAMILY_OF.get(canonicalize_name(root.name), "?"),
                "distributions": len(closures[str(root)]),
                "bytes": sum(dists[key]["bytes"] for key in closures[str(root)]),
            }
            for root in roots
        },
        "union": {
            "distributions": len(union),
            "bytes": sum(dists[key]["bytes"] for key in union),
        },
        "unaccounted_distributions": sorted(set(dists) - union - {"pip"}),
    }

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    mib = 1024 * 1024
    print(f"{'root':<28} {'family':<12} {'dists':>5} {'closure MiB':>12}")
    for root in roots:
        key = str(root)
        row = report["roots"][key]
        print(f"{key:<28} {row['family']:<12} {row['distributions']:>5} {row['bytes'] / mib:>12.1f}")
    union_dist = report["union"]["distributions"]
    union_mib = report["union"]["bytes"] / mib
    print(f"{'UNION (all roots)':<28} {'':<12} {union_dist:>5} {union_mib:>12.1f}")
    if report["unaccounted_distributions"]:
        names = ", ".join(report["unaccounted_distributions"])
        print("installed but not reachable from requirements.txt:", names)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

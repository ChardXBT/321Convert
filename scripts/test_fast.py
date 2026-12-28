"""Run the small deterministic fast-feedback tier."""

import os
import shlex
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHILD_TIMEOUT_SECONDS = 60
PYTEST_FILES = [
    "tests/test_api.py",
    "tests/test_registry.py",
    "tests/test_security.py",
    "tests/test_worker_protocol.py",
]
NODE_FILES = sorted(str(path.relative_to(ROOT)) for path in (ROOT / "tests" / "js").glob("*.test.mjs"))


def _captured_text(output) -> str:
    if output is None:
        return ""
    if isinstance(output, bytes):
        return output.decode("utf-8", errors="replace")
    return str(output)


def run(command, env):
    try:
        return subprocess.run(  # noqa: S603 -- fixed executables and repo-local files
            command,
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=CHILD_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        output = _captured_text(exc.stdout)
        if output and not output.endswith("\n"):
            output += "\n"
        output += f"timed out after {CHILD_TIMEOUT_SECONDS} seconds\n"
        return subprocess.CompletedProcess(command, 124, output)
    except OSError as exc:
        return subprocess.CompletedProcess(
            command,
            127,
            f"could not start {command[0]}: {exc}\n",
        )


def main() -> int:
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_PLUGINS", None)
    env.pop("NODE_OPTIONS", None)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env.update(
        {
            "PYTHONHASHSEED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "CONVERSION_ISOLATION": "inline",
            "APP_REPO_ROOT": str(ROOT),
        }
    )
    commands = [[sys.executable, "-m", "pytest", "-q", "-m", "fast", *PYTEST_FILES]]
    node = shutil.which("node")
    if node is not None:
        commands.append([node, "--test", "--test-concurrency=1", *NODE_FILES])
    for command in commands:
        print("+ " + shlex.join(str(part) for part in command), flush=True)

    def invoke(command):
        return run(command, env)

    with ThreadPoolExecutor(max_workers=len(commands)) as pool:
        results = list(pool.map(invoke, commands))
    for result in results:
        sys.stdout.write(result.stdout)
        if result.stdout and not result.stdout.endswith("\n"):
            sys.stdout.write("\n")
    if node is None:
        print("node is not installed; frontend fast tests skipped", flush=True)
    for result in results:
        if result.returncode:
            return result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

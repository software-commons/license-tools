"""Run integration tests against the two pinned checkouts without editing them."""

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

SUITE = Path(__file__).resolve().parents[1]


def git(repository, *args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(repository), *args], stdin=subprocess.DEVNULL)


def verify_checkout(root, revision):
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("a full commit identity is required")
    if git(root, "rev-parse", "--verify", "HEAD^{commit}").decode().strip() != revision:
        raise ValueError(f"{root.name} is not at {revision}. Check revisions.json.")


def assemble(index, engine, destination, pins):
    """Compose a disposable installation with original observations and Git history."""
    verify_checkout(index, pins["license-index"])
    verify_checkout(engine, pins["commons-engine"])
    git(destination.parent, "clone", "--quiet", "--shared", "--no-checkout", "--no-tags",
        "--template=", "-c", "core.longpaths=true", "-c", "core.autocrlf=false",
        "--", str(index), str(destination))
    git(destination, "checkout", "--quiet", "--detach", pins["license-index"])
    verify_checkout(destination, pins["license-index"])
    code = destination / "tools"
    engine_path = code / "commons_engine"
    engine_path.mkdir()
    ref = pins["commons-engine"]
    for path in git(engine, "ls-tree", "-r", "--name-only", ref, "--", "commons_engine").decode().splitlines():
        if re.fullmatch(r"commons_engine/[a-zA-Z0-9_]+\.py", path):
            (engine_path / Path(path).name).write_bytes(git(engine, "show", f"{ref}:{path}"))
    for name in ("LICENSE", "NOTICE"):
        (engine_path / name).write_bytes(git(engine, "show", f"{ref}:{name}"))
    source = SUITE / "license_tools"
    shutil.copytree(source, code / "license_tools", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(SUITE / "docs", code / "license_tools/manual")
    for name in ("ATTRIBUTION.md", "DATA-LICENSE", "LICENSE", "NOTICE"):
        shutil.copyfile(SUITE / name, code / "license_tools" / name)
    for name in ("license-index", "license-index.cmd", "run_isolated.py"):
        target = code if name.endswith(".py") else destination
        shutil.copyfile(source / "launchers" / name, target / name)
    # Keep the frozen history fixtures and single shared test helper next to the suite.
    tests = destination / "tests"
    for module in tests.glob("test_*.py"):
        module.rename(module.with_suffix(".fixture"))
    for module in (SUITE / "tests").glob("test_*.py"):
        shutil.copyfile(module, tests / module.name)
    shutil.copyfile(SUITE / "docs/ADAPTIVE_LICENSING.md", destination / "docs/ADAPTIVE_LICENSING.md")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--engine", type=Path, required=True)
    args = parser.parse_args()
    pins = json.loads((SUITE / "docs/revisions.json").read_bytes())
    with TemporaryDirectory(prefix="license-tools-") as work:
        installation = Path(work).resolve() / "offline"
        assemble(args.index.resolve(), args.engine.resolve(), installation, pins)
        return subprocess.run(
            [sys.executable, "-I", "-B", "tools/run_isolated.py", "tests"], cwd=installation,
            stdin=subprocess.DEVNULL).returncode


if __name__ == "__main__":
    raise SystemExit(main())

"""Point-import the three reviewed packages from the installed offline suite."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from runpy import run_module
import sys


def _load(name, path):
    spec = spec_from_file_location(name, path / "__init__.py", submodule_search_locations=[str(path)])
    module = module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)


def main():
    if not sys.flags.isolated:
        raise SystemExit("Run License Tools with Python's -I isolation flag.")
    if len(sys.argv) < 2 or sys.argv[1] not in {"tests", "index", "tools"}:
        raise SystemExit("Select index, tools or tests.")
    command = sys.argv.pop(1)
    code = Path(__file__).resolve().parent
    _load("commons_engine", code / "commons_engine")
    _load("license_index", code)
    _load("license_tools", code / "license_tools")
    if command == "tests":
        if len(sys.argv) != 1:
            raise SystemExit("The tests command takes no arguments.")
        import unittest

        suite = unittest.TestLoader().discover(str(code.parent / "tests"))
        return int(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
    target = "license_tools" if command == "tools" else "license_tools.index"
    run_module(target, run_name="__main__", alter_sys=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

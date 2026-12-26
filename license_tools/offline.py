"""Join vetted installed code and a checked data-only edition without executing data."""

from io import BytesIO
from pathlib import Path
import sys
from zipfile import ZipFile

import commons_engine
from commons_engine import Engine, parse
import license_index
from license_index.atomic_file import write_license
from license_index.distribution import (
    BUNDLE_SUPPORT, QUALIFICATION_SCOPE, archive_entry, bundle_members, validate_build_destination,
)
from license_index.product import observation_catalog, open_product
from license_index.records import VERSION, require

HERE = Path(__file__).resolve().parent
LAUNCH = HERE / "launchers"
ENGINE_FILES = ("__init__", "__main__", "algorithms", "definitions", "expressions", "package", "runtime")
APPLICATION_FILES = ("__init__", "__main__", "generation_engine", "index", "li_install",
                     "licensing_cli", "offline", "selection_engine")
LAUNCHERS = ("license-index", "license-index.cmd", "run_isolated.py", "NOTICE")
MANUALS = ("CLI.md", "ADAPTIVE_LICENSING.md", "WORKFLOWS.md")


def _program():
    # No file from a supplied dataset can enter an importable directory.
    program = {}
    adapter = Path(license_index.__file__).resolve().parent
    for name in sorted(BUNDLE_SUPPORT):
        if name.startswith("tools/") and name != "tools/run_isolated.py":
            program[name] = (adapter / Path(name).name).read_bytes()
    for name in ENGINE_FILES:
        program[f"tools/commons_engine/{name}.py"] = Path(commons_engine.__file__).with_name(name + ".py").read_bytes()
    for name in APPLICATION_FILES:
        program[f"tools/license_tools/{name}.py"] = (HERE / (name + ".py")).read_bytes()
    for name in LAUNCHERS:
        program["tools/license_tools/launchers/" + name] = (LAUNCH / name).read_bytes()
    for name in MANUALS:
        program["tools/license_tools/manual/" + name] = (HERE / "manual" / name).read_bytes()
    program["tools/run_isolated.py"] = (LAUNCH / "run_isolated.py").read_bytes()
    program["NOTICE"] = (LAUNCH / "NOTICE").read_bytes()
    for suffix in ("", ".cmd"):
        launcher = (LAUNCH / ("license-index" + suffix)).read_bytes()
        program["license-index" + suffix] = launcher
        require(launcher.count(b" index ") == 1, "unexpected launcher layout")
        program["license-tools" + suffix] = launcher.replace(b" index ", b" tools ")
    return program


def _archive(output, material):
    program = _program()
    require(not set(material).intersection(program), "input collides with the trusted runtime")
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        for name, raw in sorted({**material, **program}.items()):
            archive_entry(archive, name, raw)
    write_license(Path(output), data.getvalue())
    return {"output": str(output), "software_version": VERSION, "status": QUALIFICATION_SCOPE}


def bundle_application(catalog, args):
    """Preserve the original development bundle and source-validation behavior."""
    validate_build_destination(catalog.root, args.output)
    if (catalog.root / "knowledge.json").is_file():
        return assemble(catalog.root, args.output, args.dataset_sha256)
    members, _ = bundle_members(catalog, policy=args.policy)
    material = {key: raw for key, raw in members.items()
                if not key.startswith("tools/") and key not in LAUNCHERS}
    return _archive(args.output, material)


def assemble(path, output, sha256=None):
    """Ship the data and explicit, installer-owned runtime files in a portable distribution."""
    engine, payload, document = open_product(path, sha256=sha256)
    require("LICENSE" in payload and "catalog.json" in payload, "missing rights or discovery records")
    with observation_catalog(payload) as catalog:
        # This full offline check verifies scoped findings and attached claim dependencies.
        from license_index.knowledge import load_knowledge
        load_knowledge(catalog, None)
    result = _archive(output, {**payload, "knowledge.json": document})
    return {**result, "identity": engine.identity}


def interpret(path, args):
    engine = Engine.open(path, sha256=args.dataset_sha256)
    if args.operation is None:
        require(args.input is None, "choose an operation before supplying input")
        return engine.describe()
    raw = (sys.stdin.buffer.read(4_194_305) if args.input == "-"
           else (args.input or "{}").encode("utf-8"))
    require(len(raw) <= 4_194_304, "operation input exceeds four MiB")
    inputs = parse(raw)
    require(type(inputs) is dict, "operation input must be a JSON object")
    return engine.run(args.operation, **inputs)


def dispatch(args, execute):
    from license_index.records import Catalog
    package = args.dataset
    if args.command == "interpret":
        path = package or args.root
        return interpret(path, args), None
    if package is None:
        require(args.root != license_index.records.ROOT or Path(license_index.__file__).parent.name != "license_index",
                "select a local License Index checkout with --root or an offline edition with --dataset")
        packaged = (args.root / "knowledge.json").is_file()
        require(args.dataset_sha256 is None or packaged,
                "a dataset pin requires a knowledge package")
        # Local legacy commands consume their usual verified files. They cannot
        # issue a qualified offline result. A pin always checks the whole view.
        if packaged:
            require(not getattr(args, "policy", None), "an offline package cannot acquire current SCES authority")
            require(args.command != "knowledge", "build a new knowledge edition from a checked Index checkout")
            if args.command == "validate" or (args.dataset_sha256 is not None and args.command != "bundle"):
                open_product(args.root, sha256=args.dataset_sha256)
        return execute(Catalog(args.root), args)
    require(not getattr(args, "policy", None), "an offline package cannot acquire current SCES authority")
    require(args.command != "knowledge", "build a new knowledge edition from a checked Index checkout")
    if args.command == "bundle":
        return assemble(package, args.output, args.dataset_sha256), None
    _, payload, _ = open_product(package, sha256=args.dataset_sha256)
    with observation_catalog(payload) as catalog:
        return execute(catalog, args)

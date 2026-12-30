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
from license_index.product import observation_catalog, open_interpreter, open_product
from license_index.records import VERSION, require

from . import VERSION as APPLICATION_VERSION

HERE = Path(__file__).resolve().parent
LAUNCH = HERE / "launchers"
ENGINE_FILES = ("__init__", "__main__", "adaptive", "algorithms", "definitions", "expressions", "package", "runtime")
APPLICATION_FILES = ("__init__", "__main__", "generation_engine", "index", "li_install",
                     "licensing_cli", "offline", "selection_engine")
LAUNCHERS = ("license-index", "license-index.cmd", "run_isolated.py", "NOTICE")
MANUALS = ("CLI.md", "ADAPTIVE_LICENSING.md", "WORKFLOWS.md", "revisions.json")


def _program():
    # No file from a supplied dataset can enter an importable directory.
    program = {}
    adapter = Path(license_index.__file__).resolve().parent
    for name in sorted(BUNDLE_SUPPORT):
        if name.startswith("tools/") and name != "tools/run_isolated.py":
            program[name] = (adapter / Path(name).name).read_bytes()
    engine = Path(commons_engine.__file__).resolve().parent
    for name in ENGINE_FILES:
        program[f"tools/commons_engine/{name}.py"] = (engine / (name + ".py")).read_bytes()
    for name in APPLICATION_FILES:
        program[f"tools/license_tools/{name}.py"] = (HERE / (name + ".py")).read_bytes()
    # Only use the imported components' own files. The data attachment
    # LICENSE belongs to the Index and stays byte-for-byte at the root.
    if adapter == HERE.parent:  # Isolated source installation or extracted application.
        app_terms, engine_terms = HERE, engine
    else:
        app_terms = HERE.parent / f"software_commons_license_tools-{APPLICATION_VERSION}.dist-info/licenses"
        engine_terms = engine.parent / f"software_commons_engine-{commons_engine.VERSION}.dist-info/licenses"
    for name in ("ATTRIBUTION.md", "DATA-LICENSE", "LICENSE", "NOTICE"):
        program["tools/license_tools/" + name] = (app_terms / name).read_bytes()
    for name in ("LICENSE", "NOTICE"):
        program["tools/commons_engine/" + name] = (engine_terms / name).read_bytes()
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
    result = _archive(output, {**payload, "knowledge.json": document})
    return {**result, "identity": engine.identity}


def interpret(path, args):
    engine = open_interpreter(path, sha256=args.dataset_sha256)
    if args.operation is None:
        require(args.input is None, "choose an operation before supplying input")
        return engine.describe()
    raw = (sys.stdin.buffer.read(4_194_305) if args.input == "-"
           else ("{}" if args.input is None else args.input).encode("utf-8"))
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
        if not packaged:
            return execute(Catalog(args.root), args)
        package = args.root
    require(not getattr(args, "policy", None), "an offline package cannot acquire current SCES authority")
    require(args.command != "knowledge", "build a new knowledge edition from a checked Index checkout")
    if args.command == "bundle":
        if package.is_dir():
            validate_build_destination(package, args.output)
        return assemble(package, args.output, args.dataset_sha256), None
    # The portable application supplies its own launchers. Replay just the
    # verified data attachments, even when the caller omitted a digest.
    engine, payload = Engine.open_product(package, sha256=args.dataset_sha256)
    if args.command == "validate":
        from license_index.index import validate_product
        return validate_product(engine, payload, args)
    with observation_catalog(engine, payload) as (catalog, observations, _):
        return execute(catalog, args, observations=observations)

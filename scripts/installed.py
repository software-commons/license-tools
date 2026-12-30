"""Check two wheel builds and exercise the independently installed commands."""

import argparse
from email.parser import BytesParser
from hashlib import file_digest, sha256
from importlib.metadata import version
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from commons_engine import Engine
from license_tools.offline import _program

SUITE = Path(__file__).resolve().parents[1]
LICENSE_FILES = {
    "engine": ["LICENSE", "NOTICE"],
    "license-index": ["LICENSE"],
    "license-tools": ["ATTRIBUTION.md", "DATA-LICENSE", "LICENSE", "NOTICE"],
}
# Exact NOTICE in the Commons Engine revision recorded in docs/revisions.json.
ENGINE_NOTICE = "46adfffaeb58617c27e0668f779c3533c336a5219d97dbaddb62f07625fd2846"


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def inventory(directory):
    return {p.name: sha256(p.read_bytes()).hexdigest() for p in sorted(directory.glob("*.whl"))}


def verify_text(component, name, raw):
    if component == "engine" and name == "NOTICE":
        check(sha256(raw).hexdigest() == ENGINE_NOTICE, "Commons Engine notice differs from the pinned revision")
    else:
        check(raw.strip() and raw == (SUITE / name).read_bytes(), (component, "unexpected text", name))


def verify_portable_notices(read):
    for component, path in (("license-tools", "tools/license_tools/"), ("engine", "tools/commons_engine/")):
        for name in LICENSE_FILES[component]:
            verify_text(component, name, read(path + name))
    for name in ("NOTICE", "tools/license_tools/launchers/NOTICE"):
        verify_text("license-tools", "NOTICE", read(name))


def verify_notices(directory, component, edition):
    """Explicitly check license files on case-sensitive and case-insensitive builders."""
    prefix = "software_commons_" + component.replace("-", "_") + "-" + edition
    info = prefix + ".dist-info/"
    expected = LICENSE_FILES[component]
    with ZipFile(directory / (prefix + "-py3-none-any.whl")) as wheel:
        metadata = BytesParser().parsebytes(wheel.read(info + "METADATA"))
        files = [name.removeprefix(info + "licenses/") for name in wheel.namelist()
                 if name.startswith(info + "licenses/")]
        check(sorted(files) == sorted(metadata.get_all("License-File", [])) == expected,
              (component, "unexpected license files", files))
        for name in expected:
            verify_text(component, name, wheel.read(info + "licenses/" + name))
        if component == "license-tools":
            check(metadata.get_all("License-Expression") == ["Apache-2.0 AND CC-BY-4.0"],
                  "application license expression differs from component terms")
            verify_text(component, "NOTICE", wheel.read("license_tools/launchers/NOTICE"))


def run(*args, cwd, expected=0):
    result = subprocess.run([str(value) for value in args], stdin=subprocess.DEVNULL,
                            capture_output=True, cwd=cwd, timeout=240)
    check(result.returncode == expected, (args, result.stderr[-500:]))
    if expected:
        check(not result.stdout, "unexpected output on failure")
        return result.stderr
    return result.stdout


def verify_portable(root, package, pin):
    reader = Engine.open(package, sha256=pin)
    check(reader.identity["dataset"] == "license-index", "unexpected data product")
    command = [sys.executable, "-I", "-B", "-m", "license_tools",
               "--dataset", package, "--dataset-sha256", pin]
    status = json.loads(run(*command, "interpret", cwd=root))
    check(status == reader.describe() and status["approval"] is None, "unexpected knowledge description")
    source = run(*command, "interpret", "classify", "--input",
                 '{"id":"MIT","kind":"license","lifecycle":"active"}', cwd=root)
    check(json.loads(source) == reader.run("classify", id="MIT", kind="license", lifecycle="active"),
          "application and interpreter disagree")
    archives = []
    for label in ("first.zip", "second.zip"):
        path = root / label
        response = json.loads(run(*command, "bundle", path, cwd=root))
        check(response["identity"] == reader.identity, "rebundling changed edition")
        with path.open("rb") as stream:
            archives.append(file_digest(stream, "sha256").hexdigest())
    check(archives[0] == archives[1], "portable builds differ")
    unpacked = root / "portable application"
    with ZipFile(root / "first.zip") as archive:
        check(archive.getinfo("license-tools").external_attr >> 16 == 0o100755, "launcher mode")
        check("tools/license_tools/manual/CLI.md" in archive.namelist(), "missing offline guide")
        verify_portable_notices(archive.read)
        verify_text("license-index", "LICENSE", archive.read("LICENSE"))
        references = SUITE / "docs/revisions.json"
        check(archive.read("tools/license_tools/manual/revisions.json") == references.read_bytes(),
              "portable dependency pins differ from source")
        archive.extractall(unpacked)
    # Disable installed packages for all portable processes.
    isolated = [sys.executable, "-I", "-S", "-B", unpacked / "tools/run_isolated.py"]
    check(run(*isolated, "tools", "--version", cwd=root).startswith(b"license-tools "), "new launcher")
    check(run(*isolated, "index", "--version", cwd=root).startswith(b"license-index "), "legacy launcher")
    pair = json.loads(run(*isolated, "tools", "compare", "MIT", "Apache-2.0", "--json", cwd=root))
    check(pair["knowledge_qualification"] == "archive-observation" and len(pair["rows"]) == 33,
          "incomplete comparison or elevated offline evidence")
    contrast = json.loads(run(*isolated, "tools", "compare", "MIT", "Apache-2.0",
                              "--differences-only", "--json", cwd=root))
    omitted = contrast["omitted_classifications"]
    check(contrast["rows"] == [row for row in pair["rows"] if row["classification"] not in omitted]
          and len(contrast["rows"]) + sum(omitted.values()) == len(pair["rows"])
          and omitted.get("unresolved", 0) > 0 and contrast["knowledge_qualification"] == "archive-observation",
          "differences view lost scope, open questions or evidence")
    validation = json.loads(run(*command, "validate", "--json", cwd=root))
    check(validation["valid"] and validation["qualification"] is None, "invalid development archive status")
    for args in (command, [*isolated, "tools", "--dataset-sha256", pin]):
        verified = json.loads(run(*args, "compare", "MIT", "Apache-2.0", "--json", cwd=root))
        check(verified == pair, "pinned and portable comparison differ")
    answers = root / "answers.json"
    answers.write_text('[{"attribute_id":"use_software","state":"permit","strength":"mandatory"}]',
                       encoding="ascii")
    for args, expected in (((), "no_substantive_answers"), (("--answers", answers), "unverified_archive")):
        decision = json.loads(run(*isolated, "index", "choose", *args, "--json", cwd=root))
        check(decision["knowledge_qualification"] == "archive-observation", "unexpected evidence status")
        check(decision["recommended"] is None, "archive issued a recommendation")
        check(decision["status"] == expected, ("unexpected interview status", decision["status"], expected))
    target = root / "unsupported.zip"
    run(*isolated, "tools", "generate", "--write", "--output", target, "--json", cwd=root, expected=1)
    check(not target.exists(), "unsupported draft was written")
    (unpacked / "catalog.json").write_bytes(b"{}")
    error = run(*isolated, "tools", "list", "--json", cwd=root, expected=1)
    check("attachment" in json.loads(error)["error"], "unpinned portable call ignored changed data")
    error = run(*isolated, "tools", "--dataset-sha256", pin, "list", "--json", cwd=root, expected=1)
    check("attachment" in json.loads(error)["error"], "tampered product accepted or wrong error")
    error = run(*isolated, "tools", "validate", "--json", cwd=root, expected=1)
    check("attachment" in json.loads(error)["error"], "validation ignored a changed attachment")
    return {"portable_sha256": archives[0], "identity": reader.identity, "checked_twice": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheels", type=Path, nargs=2, required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--sha256")
    args = parser.parse_args()
    if bool(args.dataset) != bool(args.sha256):
        parser.error("supply both dataset and canonical digest")
    first, second = map(inventory, args.wheels)
    check(first == second and len(first) == 3, "three reproducible wheels required")
    for component, edition in (("engine", "1.2.0"), ("license-index", "1.0.0.dev6"),
                               ("license-tools", "1.0.0.dev6")):
        check(version("software-commons-" + component) == edition, f"wrong installed edition of {component}")
        verify_notices(args.wheels[0], component, edition)
    verify_portable_notices(_program().__getitem__)
    with TemporaryDirectory(prefix="licensed-") as temp:
        root = Path(temp).resolve()
        (root / "license_tools.py").write_text("raise RuntimeError('shadow import')\n", encoding="ascii")
        command = [sys.executable, "-I", "-B", "-m", "license_tools"]
        check(run(*command, "--version", cwd=root).strip() == b"license-tools 1.0.0.dev6", "version")
        result = run(*command, "--root", args.index.resolve(), "show", "MIT", "--json", cwd=root)
        check(json.loads(result)["record"]["origin"]["identifier"] == "MIT", "lookup")
        report = {"wheels": first, "installation": "verified"}
        if args.dataset:
            report.update(verify_portable(root, args.dataset.resolve(), args.sha256))
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()

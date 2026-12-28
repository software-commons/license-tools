"""Exercise an extracted CLI against recorded observations without issuing a selection."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from publication_fixture import withdrawn_report
from license_index.distribution import BUNDLE_SUPPORT, licensing_catalog_bytes, licensing_projection_artifacts
from license_index.qualification import _exact_file, _read_pinned_claims, _report
from license_index.records import Catalog


class OfflineLauncherTests(unittest.TestCase):
    def test_extracted_adaptive_commands(self):
        source = Path(__file__).resolve().parents[1]
        report = withdrawn_report(source)
        withdrawn = report is not None
        if not withdrawn:
            release = json.loads(_exact_file(source / "sces/publication.json"))["release"]
            report = _report(source, release)
        catalog = Catalog(source)
        inputs = licensing_catalog_bytes(catalog, report)
        if inputs is None:
            if not withdrawn:
                self.skipTest("Pre-engine release without adaptive catalogs")
            files = {}
        else:
            # A previously extracted bundle retains historical observations.
            # Build only a temporary reader fixture from the immutable bytes.
            rows = _read_pinned_claims(report, lambda path: _exact_file(source / path))
            files = licensing_projection_artifacts(catalog, report, rows, catalog_bytes=inputs)
            report_path = source / "sces/releases" / report["release"] / "qualification.json"
            files["selection/qualification.json"] = _exact_file(report_path)
            files.update(inputs)
            if report["release"] == "adaptive-license-index-0-2-107-rc2":
                files["knowledge/cases.json"] = _exact_file(source / "knowledge/cases.json")
            # Preserve the discovery ledger used by the real offline reader.
            for key in catalog.candidates:
                name = f"registry/candidates/{key[:2]}/{key}.json"
                files[name] = _exact_file(source / name)
        with TemporaryDirectory() as folder:
            work = Path(folder).resolve()
            extracted = work / "offline copy"
            # The installed suite has its own launchers. Keep its executable
            # files separate from the code-free Index observation fixture.
            data_root = extracted / "observations"
            # No policy, Git history, source checkout or signed status travels.
            with ZipFile(work / "fixture.zip", "x") as z:
                packages = {"tools/" + path.relative_to(source / "tools").as_posix()
                            for package in ("license_tools", "commons_engine")
                            for path in (source / "tools" / package).glob("*.py")}
                for name in sorted(BUNDLE_SUPPORT | packages):
                    if name.startswith(("tools/", "schemas/")) or name in ("license-index", "license-index.cmd"):
                        z.write(source / name, name)
                        if name.startswith("schemas/"):
                            z.write(source / name, "observations/" + name)
                for name, data in files.items():
                    z.writestr("observations/" + name, data)
            with ZipFile(work / "fixture.zip") as z:
                z.extractall(extracted)
            entry = extracted / ("license-index.cmd" if os.name == "nt" else "license-index")
            entry.chmod(0o700)
            env = dict(os.environ, PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
            (work / "tools.py").write_text("raise RuntimeError('unexpected import')\n", encoding="ascii")

            def run(*arguments, stdin=b"", status=0):
                location = [] if "--root" in arguments else ["--root", str(data_root)]
                result = subprocess.run([str(entry), *location, *arguments], input=stdin, capture_output=True,
                                        cwd=work, env=env, timeout=90)
                self.assertEqual(result.returncode, status, (arguments, result.stderr[-800:]))
                if status:
                    self.assertEqual(result.stdout, b"")
                    return json.loads(result.stderr)["error"]
                self.assertTrue(result.stdout)
                return json.loads(result.stdout) if "--json" in arguments else result.stdout.decode("utf-8")

            answers = b'[{"attribute_id":"use_software","state":"permit","strength":"mandatory"}]'
            if withdrawn:
                # Point the installed launcher at the actual withdrawn checkout.
                # It must not reuse its own bundled observations there.
                flags = ("--root", str(source))
                target = work / "draft.zip"
                for args in (("choose", "--answers", "-"),
                             ("generate", "--write", "--output", str(target))):
                    with self.subTest(args=args):
                        error = run(*flags, *args, "--json", stdin=answers, status=1)
                        self.assertIn("offline bundles need a checked qualified snapshot", error)
                        self.assertFalse(target.exists())
                archive = work / "withdrawn.zip"
                error = run(*flags, "bundle", str(archive), "--json", status=1)
                self.assertEqual(error, "cannot bundle a withdrawn licensing catalog")
                self.assertFalse(archive.exists())
                if inputs is None:
                    return
            chosen = run("choose", "--answers", "-", "--json", stdin=answers)
            self.assertEqual(chosen["status"], "unverified_archive")
            self.assertIsNone(chosen["recommended"])
            self.assertGreater(chosen["population_count"], 0)
            self.assertIn("check grant", run("choose", stdin=b"done\n"))
            draft = run("generate", "--json")
            self.assertFalse(draft["package"].get("LICENSE"))
            self.assertIn("preview", run("generate", stdin=b"done\n"))
            pair = ("compare", "MIT", "Apache-2.0")
            parsed = run(*pair, "--json")
            self.assertTrue(parsed["rows"])
            for record in (chosen, draft, parsed):
                self.assertEqual(record["knowledge_qualification"], "archive-observation")
            for flags in ((), ("--legal",), ("--detailed",)):
                display = run(*pair, *flags)
                self.assertIn("MIT", display)
                self.assertIn("Apache", display)
            self.assertIn("unknown", run("compare", "MIT", "unknown-invalid-license-id", "--json", status=1))
            entities = json.loads(files["licensing/qualified-entities-v1.json"])
            key = next(key for entity in entities for key in entity["candidate_ids"])
            discovery = data_root / "registry/candidates" / key[:2] / (key + ".json")
            original = discovery.read_bytes()
            discovery.unlink()
            self.assertIn("archived discovery candidate", run(*pair, "--json", status=1))
            discovery.write_bytes(original)
            qualification = data_root / "selection/qualification.json"
            report_bytes = qualification.read_bytes()
            incomplete = json.loads(report_bytes)
            if incomplete["release"] == "adaptive-license-index-0-2-107-rc2":
                del incomplete["verifications"][-2:]
                self.assertEqual(len(incomplete["verifications"]), 76392)
                qualification.write_bytes((json.dumps(incomplete, sort_keys=True, ensure_ascii=False,
                                                       separators=(",", ":")) + "\n").encode())
                self.assertIn("pinned RC2 report", run(*pair, "--json", status=1))
            del incomplete["verifications"]
            qualification.write_bytes(json.dumps(incomplete).encode())
            self.assertIn("qualification report fields", run(*pair, "--json", status=1))
            qualification.unlink()
            self.assertIn("qualification.json", run(*pair, "--json", status=1))
            qualification.write_bytes(report_bytes)
            claims = data_root / "licensing/selected-claims-v1.json"
            claims.write_bytes(claims.read_bytes() + b" ")
            self.assertIn("integrity", run(*pair, "--json", status=1))

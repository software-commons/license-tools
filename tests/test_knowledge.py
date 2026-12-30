"""Exercise the public CLI with two locally generated, explicitly provisional editions."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from commons_engine import CONTRACT, Engine, encode, package_bytes

ROOT = Path(__file__).resolve().parents[1]


def example(second=False):
    def row(key, state):
        return {"id": key, "label": "Example " + key, "aliases": [], "links": [],
                "facts": {"stage": {"value": state, "evidence": ["fixture"]}}, "evidence": ["fixture"]}

    records = [row("Sample-A", "draft")]
    operations = {"lookup": {"kind": "get", "explanation": "Inspect an example.",
                             "evidence": ["fixture"]}}
    if second:
        records.extend([row("Sample-B", "archived"), row("Sample-C", None)])
        operations["is-draft"] = {
            "kind": "rule", "inputs": {}, "output": "boolean", "evidence": ["fixture"],
            "explanation": "Does the recorded example stage say draft?",
            "expression": {"eq": [{"field": "stage"}, {"const": "draft"}]},
        }
    version = "1.1.0" if second else "1.0.0"
    return {"contract": CONTRACT, "dataset": "license-example", "edition": version,
            "source": ("b" if second else "a") * 40,
            "schema": {"id": "fixture/license", "edition": "1.0.0", "fields": {"stage": "string"}},
            "rules": {"edition": version, "operations": operations},
            "requires": sorted({op["kind"] for op in operations.values()}),
            "records": records,
            "coverage": {"scope": "Synthetic examples", "limitations": ["No legal effect."],
                         "exclusions": {"compatibility": "No governed terms."}},
            "evidence": {"fixture": {"status": "provisional", "revision": "1", "locator": "example"}}}


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.first = self.root / "first.zip"
        self.next = self.root / "second.zip"
        self.first.write_bytes(package_bytes(example()))
        self.next.write_bytes(package_bytes(example(True)))

    def invoke(self, path, *args, status=0, source="--dataset"):
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(ROOT / "tools/run_isolated.py"), "tools",
             "--json", source, str(path), *args], stdin=subprocess.DEVNULL,
            capture_output=True, cwd=self.root, timeout=60)
        self.assertEqual(result.returncode, status, result.stderr[-600:])
        self.assertFalse(result.stdout if status else result.stderr)
        return json.loads(result.stderr if status else result.stdout)

    def test_new_records_rules_and_historical_results_need_no_software_update(self):
        args = ("interpret", "lookup", "--input", '{"id":"Sample-A"}')
        before = self.invoke(self.first, *args)
        self.assertEqual(before, Engine.open(self.first).run("lookup", id="Sample-A"))
        self.assertIn("unsupported operation", self.invoke(
            self.first, "interpret", "is-draft", status=1)["error"])
        self.assertIn("is-draft", self.invoke(self.next, "interpret")["operations"])
        for key, decision, status in (("A", True, "unqualified"), ("B", False, "unqualified"),
                                      ("C", None, "unresolved")):
            answer = self.invoke(self.next, "interpret", "is-draft", "--input",
                                 json.dumps({"id": "Sample-" + key}))
            self.assertIs(answer["value"], decision)
            self.assertEqual(answer["status"], status)
            self.assertEqual(answer["identity"]["edition"], "1.1.0")
            self.assertEqual(answer["trace"][0]["evidence"]["fixture"]["status"], "provisional")
        self.assertEqual(before, self.invoke(self.first, *args))
        self.assertEqual(before["identity"]["sha256"], sha256(encode(example())).hexdigest())

    def test_omitted_input_defaults_to_an_object_but_empty_input_is_invalid_json(self):
        doc = example()
        doc["requires"].append("filter")
        doc["rules"]["operations"]["all"] = {
            "kind": "filter", "inputs": {}, "expression": {"const": True},
            "evidence": ["fixture"], "explanation": "Select every example.",
        }
        self.first.write_bytes(package_bytes(doc))
        expected = Engine.open(self.first).run("all")
        self.assertEqual(self.invoke(self.first, "interpret", "all"), expected)
        self.assertEqual(self.invoke(self.first, "interpret", "all", "--input", "{}"), expected)
        for raw in ("", " "):
            with self.subTest(raw=raw):
                error = self.invoke(self.first, "interpret", "all", "--input", raw, status=1)
                self.assertIn("JSON", error["error"])

    def test_integrity_and_domain_are_checked_before_use(self):
        other = Engine.open(self.next).identity["sha256"]
        self.assertIn("digest", self.invoke(self.first, "--dataset-sha256", other, "interpret", status=1)["error"])
        self.assertIn("incompatible", self.invoke(self.first, "list", status=1)["error"])
        self.assertIn("SCES", self.invoke(self.first, "validate", "--policy", ".", status=1)["error"])
        (self.root / "knowledge.json").write_bytes(encode(example()))
        self.assertIn("digest", self.invoke(
            self.root, "--dataset-sha256", other, "list", source="--root", status=1)["error"])
        self.assertIn("object", self.invoke(
            self.next, "interpret", "lookup", "--input", "false", status=1)["error"])

    def test_data_is_never_imported(self):
        doc = example()
        poison = b"raise SystemExit('untrusted module')\n"
        doc["attachments"] = {"evidence.txt": sha256(poison).hexdigest()}
        self.first.write_bytes(package_bytes(doc, {"evidence.txt": poison}))
        (self.root / "json.py").write_bytes(poison)
        (self.root / "license_index.py").write_bytes(poison)
        self.assertIsNone(self.invoke(self.first, "interpret")["approval"])
        with self.assertRaisesRegex(ValueError, "executable package member"):
            doc["attachments"] = {"tools/code.py": sha256(poison).hexdigest()}
            package_bytes(doc, {"tools/code.py": poison})

    def test_claiming_either_license_identity_requires_the_scoped_reader(self):
        for key in ("dataset", "schema"):
            with self.subTest(key=key):
                doc = example()
                if key == "dataset":
                    doc["dataset"] = "license-index"
                else:
                    doc["schema"]["id"] = "software-commons/license-observations"
                self.first.write_bytes(package_bytes(doc))
                self.assertIsNone(Engine.open(self.first).identity["approval"])
                error = self.invoke(self.first, "interpret", status=1)["error"]
                self.assertIn("incompatible License Index observation schema", error)

    def test_archived_observations_cannot_replace_a_live_check(self):
        from types import SimpleNamespace
        from license_tools.licensing_cli import _knowledge
        from license_index.records import DataError

        archive = (SimpleNamespace(qualification="archive-observation"), {})
        self.assertIs(_knowledge(None, None, archive), archive)
        with self.assertRaisesRegex(DataError, "archive cannot replace"):
            _knowledge(None, Path("policy"), archive)
        with self.assertRaisesRegex(DataError, "archive cannot replace"):
            _knowledge(None, None, (SimpleNamespace(qualification="selected-sces"), {}))

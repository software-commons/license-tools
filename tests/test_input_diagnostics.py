"""Exercise the CLI error channel with synthetic inputs and no catalog data."""

from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from license_index.licensing_framework import AttributeDefinition, KnowledgeSnapshot
from license_index.records import DataError, encode
from license_tools.index import main
from license_tools.licensing_cli import _answer_actions, _generation_context
from license_tools.selection_engine import SelectionSession


class InputDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "input.json"
        question = AttributeDefinition("example", "test", "Example?", 1, ("permit", "no_preference"))
        self.snapshot = KnowledgeSnapshot.from_fixture((question,), [])
        provenance = {
            "claims": [],
            "clauses_bytes": encode({"schema_version": "1.0.0", "knowledge_revision": self.snapshot.revision}),
            "definitions_bytes": encode({"version": "1.2.0", "categories": {"test": "Example?"},
                                         "attributes": [question.to_dict()]}),
        }
        self.load = self.enterContext(patch("license_tools.licensing_cli.load_knowledge",
                                           return_value=(self.snapshot, provenance)))

    def failure(self, *args, raw=b"", human=False):
        stdout, stderr = BytesIO(), BytesIO()
        options = [] if human else ["--json"]
        with (patch("sys.stdin", SimpleNamespace(buffer=BytesIO(raw))),
              patch("sys.stderr", SimpleNamespace(buffer=stderr)),
              patch("sys.stdout", SimpleNamespace(buffer=stdout))):
            code = main(["--root", str(self.root), *options, *map(str, args)])
        self.assertEqual(code, 1)
        self.assertEqual(stdout.getvalue(), b"")
        message = stderr.getvalue().decode("utf-8")
        return message if human else json.loads(message)["error"]

    def test_duplicate_surrogate_key_has_a_readable_error(self):
        raw = br'{"\ud800":1,"\ud800":2}'
        for command in ("choose", "generate"):
            for human in (False, True):
                with self.subTest(command=command, human=human):
                    message = self.failure(command, "--answers", "-", raw=raw, human=human)
                    self.assertIn("duplicate JSON field", message)
                    self.assertIn(r"\ud800", message)

    def test_malformed_json_stops_batch_before_loading_knowledge(self):
        self.path.write_bytes(b"[]")
        for command, label in (("choose", "Choose interview 2"), ("generate", "Generate draft 2")):
            for invalid in (b"NaN", b"Infinity", b"-Infinity", br'"\udfff"', br'{"\ud800":1}'):
                with self.subTest(command=command, invalid=invalid):
                    raw = b'{"answers":[],"extra":[' + invalid + b']}'
                    message = self.failure(command, "--answers", self.path, "--also-answers", "-", raw=raw)
                    self.assertIn(label, message)
                    self.load.assert_not_called()

    def test_saved_files_and_context_also_reject_invalid_json(self):
        state = encode(SelectionSession(self.snapshot).result())
        for token in (b"NaN", br'"\ud800"'):
            raw = b'{"extra":' + token + b',' + state[1:]
            self.path.write_bytes(raw)
            for command in ("choose", "generate"):
                with self.subTest(token=token, command=command):
                    self.assertIn("JSON", self.failure(command, "--resume", self.path))
            with self.subTest(token=token, source="--from-choose"):
                self.assertIn("JSON", self.failure("generate", "--from-choose", "-", raw=raw))
            with self.subTest(token=token, source="--context"):
                with self.assertRaisesRegex(DataError, "--context"):
                    _generation_context('{"scope":' + token.decode("ascii") + '}')

    def test_valid_pairs_and_exact_decimals_survive(self):
        self.path.write_bytes(br'[{"text":"\ud834\udd1e","values":[9007199254740993.0,0.25,1e2]}]')
        entry, = _answer_actions(self.path)
        self.assertEqual(entry["text"], "\U0001d11e")
        self.assertEqual(entry["values"], [9007199254740993, 0.25, 100])
        self.assertIs(type(entry["values"][0]), int)
        for bad in (b"0.10000000000000001", b"1e1000000000"):
            self.path.write_bytes(b"[" + bad + b"]")
            with self.subTest(raw=bad), self.assertRaises(DataError):
                _answer_actions(self.path)

"""Exercise answer file routing against an explicitly synthetic selection."""

from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from license_index.licensing_framework import AttributeDefinition, KnowledgeSnapshot
from license_index.records import DataError, encode
from license_tools.index import parser
from license_tools.licensing_cli import choose_command, generate_command
from license_tools.selection_engine import SelectionSession


class AnswerReplayTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.catalog = SimpleNamespace(root=Path(folder))
        self.path = Path(folder) / "answers.json"
        question = AttributeDefinition("use", "sample", "Use?", 1,
                                       ("permit", "prohibit", "no_preference"))
        snapshot = KnowledgeSnapshot.from_fixture((question,), [
            {"id": "one", "name": "One", "facts": {"use": "permit"}},
            {"id": "two", "name": "Two", "facts": {"use": "prohibit"}}])
        self.snapshot = replace(snapshot, source_commit="a" * 40)
        self.session = SelectionSession(self.snapshot)
        self.session.answer("use", "permit", strength="mandatory")
        self.saved = self.session.checkpoint()
        self.actions = [{"attribute_id": "use", "state": "permit", "strength": "mandatory"}]
        self.generation = [{"question_id": "category:sample", "decision": "specify"},
                           {"attribute_id": "use", "state": "permit"}]
        provenance = {
            "claims": [],
            "clauses_bytes": encode({"schema_version": "1.0.0", "knowledge_revision": snapshot.revision}),
            "definitions_bytes": encode({"version": "1.2.0", "categories": {"sample": "Choose?"},
                                         "attributes": [question.to_dict()]}),
        }
        self.enterContext(patch("license_tools.licensing_cli.load_knowledge",
                                return_value=(self.snapshot, provenance)))

    def invoke(self, command, *args):
        options = parser().parse_args([command, "--json", *map(str, args)])
        handler = choose_command if command == "choose" else generate_command
        return handler(self.catalog, options)[0]

    def test_truncated_checkpoint_never_becomes_actions(self):
        partial = {key: value for key, value in self.saved.items()
                   if key not in {"inactive_answers", "applicability_skips"}}
        for change in ({}, {"selection_session": "2.0.0"}, {"selection_session": None},
                       {"source_commit": "b" * 40}, {"knowledge_revision": "other"}):
            self.path.write_bytes(encode({**partial, **change}))
            for flag in ("--resume", "--answers"):
                with self.subTest(change=change, flag=flag), self.assertRaises(DataError):
                    self.invoke("choose", flag, self.path)
        self.path.write_bytes(encode({**partial, "answers": self.generation}))
        with self.assertRaisesRegex(DataError, "generate --from-choose"):
            self.invoke("generate", "--answers", self.path)

    def test_generate_sessions_never_become_actions(self):
        for kind in ("generation-session-v1", "generation-session-v2"):
            for command, actions in (("choose", self.actions), ("generate", self.generation)):
                self.path.write_bytes(encode({"kind": kind, "answers": actions}))
                with self.subTest(kind=kind, command=command), self.assertRaisesRegex(DataError, "generate --resume"):
                    self.invoke(command, "--answers", self.path)

    def test_generate_sessions_never_become_saved_choose_inputs(self):
        for kind in ("generation-session-v1", "generation-session-v2"):
            for original in (self.session.result(), self.saved):
                state = dict(original, kind=kind)
                with self.subTest(kind=kind, entry="API"), self.assertRaisesRegex(DataError, "Generate session"):
                    SelectionSession.from_saved(self.snapshot, state)
                self.path.write_bytes(encode(state))
                for command, flag in (("choose", "--answers"), ("generate", "--from-choose")):
                    with self.subTest(kind=kind, command=command), self.assertRaisesRegex(DataError, "Generate session"):
                        self.invoke(command, flag, self.path)
                self.path.write_bytes(encode([{"action": "restore_selection", "state": state}]))
                with self.subTest(kind=kind, entry="nested"), self.assertRaisesRegex(DataError, "Generate session"):
                    self.invoke("choose", "--answers", self.path)

    def test_stale_input_stops_stdin_and_batch(self):
        stale = encode({"knowledge_revision": "other", "answers": self.actions})
        first = self.path.with_name("first.json")
        with self.subTest(channel="stdin"), patch("license_tools.licensing_cli.sys.stdin",
                                                  SimpleNamespace(buffer=BytesIO(stale))):
            with self.assertRaisesRegex(DataError, "revision"):
                self.invoke("choose", "--answers", "-")
        for command, label in (("choose", "Choose interview"), ("generate", "Generate draft")):
            actions = self.actions if command == "choose" else self.generation
            first.write_bytes(encode(actions))
            self.path.write_bytes(encode({"knowledge_revision": "other", "answers": actions}))
            with self.subTest(command=command), self.assertRaisesRegex(DataError, label + " 2: .*revision"):
                self.invoke(command, "--answers", first, "--also-answers", self.path)

    def test_explicit_source_on_a_result_must_match(self):
        state = self.session.result()
        for source in ("b" * 40, None):
            changed = dict(state, source_commit=source)
            self.path.write_bytes(encode(changed))
            with self.subTest(source=source), self.assertRaisesRegex(DataError, "source commit"):
                SelectionSession.from_saved(self.snapshot, changed)
            for command, flag in (("choose", "--answers"), ("generate", "--from-choose")):
                with self.subTest(command=command, source=source), self.assertRaisesRegex(DataError, "source commit"):
                    self.invoke(command, flag, self.path)

    def test_compatible_actions_and_saved_inputs(self):
        pins = {"knowledge_revision": self.snapshot.revision, "source_commit": self.snapshot.source_commit}
        for command, actions in (("choose", self.actions), ("generate", self.generation)):
            self.path.write_bytes(encode(actions))
            expected = self.invoke(command, "--answers", self.path)
            for wrapper in ({"answers": actions}, {"answers": actions, **pins}):
                self.path.write_bytes(encode(wrapper))
                self.assertEqual(self.invoke(command, "--answers", self.path), expected)
            self.path.write_bytes(encode({"answers": actions, "source_commit": "b" * 40}))
            with self.subTest(command=command), self.assertRaisesRegex(DataError, "source commit"):
                self.invoke(command, "--answers", self.path)
        self.path.write_bytes(encode(self.saved))
        expected = self.invoke("choose", "--resume", self.path)
        for saved in (self.saved, self.session.result(), self.session.to_dict(),
                      dict(self.session.result(), **pins)):
            self.path.write_bytes(encode(saved))
            self.assertEqual(self.invoke("choose", "--answers", self.path), expected)

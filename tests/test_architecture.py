"""Enforce the public package boundary in the assembled source installation."""

import ast
from pathlib import Path
import unittest

import license_tools
from commons_engine import VERSION
from license_index.assessment import Assessment
from license_index.draft_comparison import DraftAssessment
from license_index.terms import parse_expression, render
from license_tools import li_install
from license_tools.generation_engine import GenerationSession
from license_tools.selection_engine import SelectionSession


class BoundaryTests(unittest.TestCase):
    def test_runtime_imports_are_public(self):
        package = Path(license_tools.__file__).resolve().parent
        sources = sorted(package.glob("*.py"))
        self.assertIn(package / "selection_engine.py", sources)
        for path in sources:
            for item in ast.walk(ast.parse(path.read_bytes())):
                if not isinstance(item, (ast.Import, ast.ImportFrom)):
                    continue
                module = getattr(item, "module", None)
                for part in item.names:
                    identifier = f"{module}.{part.name}" if module else part.name
                    if identifier.split(".")[0] in {"commons_engine", "license_index"}:
                        with self.subTest(file=path.name, line=item.lineno, name=identifier):
                            self.assertFalse(any(segment.startswith("_") or segment == "*"
                                                 for segment in identifier.split(".")))

    def test_domain_operations_are_inherited_or_imported(self):
        self.assertEqual(VERSION, "1.2.0")
        self.assertIs(SelectionSession.compare_profiles, Assessment.compare_profiles)
        self.assertIs(SelectionSession.comparison_standings, Assessment.comparison_standings)
        self.assertIs(GenerationSession.compare_profile, DraftAssessment.compare_profile)
        self.assertIs(GenerationSession.intent_conflicts, DraftAssessment.intent_conflicts)
        self.assertIs(li_install.render, render)
        self.assertIs(li_install.parse_expression, parse_expression)

"""Check the two argument parsers before any catalog dispatch."""
import argparse
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import unittest
from unittest.mock import patch

from license_tools import index


class OptionTests(unittest.TestCase):
    def refused(self, parser, argv):
        errors = StringIO()
        with redirect_stderr(errors), self.assertRaises(SystemExit) as stopped:
            parser.parse_args(argv)
        self.assertEqual(stopped.exception.code, 2)
        return errors.getvalue()

    def test_no_replacement_before_dispatch(self):
        for entry in ("license-index", "license-tools"):
            for argv in (
                ["--root", "first", "--root=other", "list"],
                ["--dataset=a", "--dataset", "a", "interpret"],
                ["--dataset-sha256", "0" * 64, "--dataset-sha256=" + "1" * 64, "interpret"],
                ["choose", "--answers=-", "--answers", "file"],
                ["choose", "--resume=a", "--resume=b"],
                ["add", "example", "--output", "LICENSE", "--output=b", "--force"],
                ["generate", "--context={}", "--context", "{}"],
                ["generate", "--output", "license-index-package.zip", "--output=b"],
                ["generate", "--expect-sha256=a", "--expect-sha256=b", "--write"],
                ["knowledge", "out", "--policy", "a", "--policy=b"],
                ["validate", "--spdx-archive", "a", "--spdx-archive=b"],
            ):
                with self.subTest(entry=entry, command=argv[0]):
                    errors = StringIO()
                    with (patch("license_tools.offline.dispatch") as dispatch, redirect_stderr(errors),
                          self.assertRaises(SystemExit) as stopped):
                        index.main(argv, prog=entry)
                    self.assertEqual(stopped.exception.code, 2)
                    self.assertIn("only once", errors.getvalue())
                    dispatch.assert_not_called()

    def test_groups_and_optional_values(self):
        parser = index.parser()
        for argv in (
            ["choose", "--candidates", "--candidates=other"],
            ["choose", "--compare", "A", "B", "--compare", "B", "A"],
            ["generate", "--find-terms", "A", "B", "--find-terms", "C"],
        ):
            self.assertIn("only once", self.refused(parser, argv))
        self.refused(parser, ["generate", "--archive=a", "--output=b"])
        self.refused(parser, ["choose", "--compare", "A", "B", "--compare-requirement"])
        self.assertEqual(parser.parse_args(["choose", "--candidates"]).candidates, "")

    def test_usage_errors_do_not_echo_values(self):
        marker = "private-example"
        for entry in ("license-index", "license-tools"):
            parser = index.parser(entry)
            for argv in (["--roo", marker, "list"], ["--dataset-sha2=" + marker, "list"],
                         ["choose", "--ans=" + marker], ["generate", "--cont", marker],
                         ["generate", "--unknown=" + marker], ["validate", "--pol", marker],
                         ["choose", "--answers", marker, "--answers", marker]):
                with self.subTest(entry=entry, command=argv[0]):
                    error = self.refused(parser, argv)
                    self.assertIn("usage:", error)
                    self.assertNotIn(marker, error)

    def test_exact_names(self):
        parser = index.parser()
        for argv in (["--roo=a", "list"], ["choose", "--also=A"], ["choose", "--topics"],
                     ["generate", "--out=a"], ["validate", "--pol=a"]):
            self.refused(parser, argv)
        args = parser.parse_args(["compare", "A", "B", "--topics", "--also", "C", "D",
                                  "--also", "E", "F"])
        self.assertTrue(args.topics)
        self.assertEqual(args.also, [["C", "D"], ["E", "F"]])

    def test_collectors_and_switches(self):
        args = index.parser().parse_args(["--json", "choose", "--assess=A", "--assess", "B",
                                          "--also-answers=a", "--also-answers", "b", "--json"])
        self.assertEqual(args.assess, ["A", "B"])
        self.assertEqual(args.also_answers, [Path("a"), Path("b")])
        self.assertTrue(args.json)
        self.assertEqual(index.parser().parse_args(["choose", "--compare-requirement"]).compare,
                         ["requirement"])

    def test_scope_is_one_parse(self):
        parser = index.parser()
        ns = argparse.Namespace()
        self.refused(parser, ["generate", "--archive=a", "--archive=b"])
        for value in ["first", "second"]:
            args = parser.parse_args(["generate", "--archive", value], ns)
            self.assertEqual(args.archive, Path(value))
            self.assertNotIn("_value_options", vars(args))
        ns._value_options = argparse.SUPPRESS
        parser.parse_args(["list"], ns)
        self.assertIs(ns._value_options, argparse.SUPPRESS)
        self.assertEqual(parser.parse_args(["search", "--", "--history"]).query, "--history")
        self.assertEqual(parser.parse_args(["generate"]).output, Path("license-index-package.zip"))

"""Parse SPDX input, render authorized text and verify the companion file."""

import os
from pathlib import Path
import re
import stat
from typing import NamedTuple


from license_index.atomic_file import (
    InstallError as InstallError, _JOINERS, _check_windows_parent, _is_link, _open_posix_parent,
    _unsafe_character, _validate_path, write_license as write_license,
)
from license_index.records import LGPL_V3_IDS as LGPL_V3_IDS, LGPL_V3_SUPPLEMENT as LGPL_V3_SUPPLEMENT


class _Token(NamedTuple):
    value: str
    start: int
    end: int


_TOKEN = re.compile(r"[a-zA-Z0-9.-]+(?::[a-zA-Z0-9.-]+)?|[()+]|[ \t]+")
_LICENSE_REF = re.compile(r"(?:DocumentRef-[a-zA-Z0-9.-]+:)?LicenseRef-[a-zA-Z0-9.-]+")
_ADDITION_REF = re.compile(r"(?:DocumentRef-[a-zA-Z0-9.-]+:)?AdditionRef-[a-zA-Z0-9.-]+")
_MIT_NOTICE = re.compile(br"(?m)^Copyright \(c\) <year> <copyright holders>(?=\r?$)")
_YEAR = re.compile(r"(?!0000)[0-9]{4}")
_HOLDER_PLACEHOLDER = re.compile(
    r"(?:\[|\{)\s*(?:year|holder|copyright holders?|name|fullname|name of copyright owner)"
    r"\s*(?:\]|\})",
    re.IGNORECASE,
)
class _ExpressionParser:
    def __init__(self, expression, licenses, exceptions):
        self.expression = expression
        self.licenses = {identifier.lower(): identifier for identifier in licenses}
        self.exceptions = {identifier.lower(): identifier for identifier in exceptions}
        self.tokens = self._tokenize(expression)
        self.position = 0
        self.license_ids = set()
        self.exception_ids = set()
        self.references = set()

    @staticmethod
    def _tokenize(expression):
        tokens = []
        offset = 0
        while offset < len(expression):
            match = _TOKEN.match(expression, offset)
            if match is None:
                raise InstallError(f"Invalid SPDX expression character at position {offset + 1}")
            if match[0][0] not in (" ", "\t"):
                tokens.append(_Token(match[0], offset, match.end()))
            offset = match.end()
        tokens.append(_Token("", offset, offset))
        return tokens

    def _peek(self):
        return self.tokens[self.position]

    def _take(self):
        token = self._peek()
        if token.value:
            self.position += 1
        return token

    def _operator(self, name, separators):
        token = self._peek()
        if token.value not in (name, name.lower()):
            return False
        before = self.expression[token.start - 1 : token.start] if token.start else ""
        after = self.expression[token.end : token.end + 1]
        if before not in separators or after not in separators:
            raise InstallError(f"Invalid separators around SPDX operator {name}")
        self._take()
        return True

    def _reference(self, value, kind):
        self.references.add(value)
        return {"kind": kind, "id": value, "resolved": False}

    def _simple(self):
        base = self._take()
        identifier = self.licenses.get(base.value.lower())
        if identifier:
            self.license_ids.add(identifier)
            term = {"kind": "license", "id": identifier, "or_later": False}
        elif _LICENSE_REF.fullmatch(base.value):
            term = self._reference(base.value, "license-reference")
        elif base.value.lower() in self.exceptions:
            raise InstallError(f"SPDX exception {base.value!r} must follow WITH")
        else:
            raise InstallError(f"Expected an SPDX license identifier or LicenseRef, got {base.value!r}")

        suffix = self._peek()
        if suffix.value == "+":
            if identifier is None or base.end != suffix.start:
                raise InstallError("SPDX '+' must immediately follow a listed license identifier")
            self._take()
            term["or_later"] = True
            legacy_id = self.licenses.get(f"{identifier.lower()}+")
            if legacy_id:
                term["listed_legacy_id"] = legacy_id
        return term

    def _addition(self):
        token = self._take()
        identifier = self.exceptions.get(token.value.lower())
        if identifier:
            self.exception_ids.add(identifier)
            return {"kind": "exception", "id": identifier}
        if _ADDITION_REF.fullmatch(token.value):
            return self._reference(token.value, "addition-reference")
        raise InstallError(f"Expected an SPDX exception identifier or AdditionRef, got {token.value!r}")

    def _term(self, depth):
        if self._peek().value == "(":
            if depth >= 100:
                raise InstallError("SPDX expression exceeds the supported nesting depth of 100")
            self._take()
            term = self._or(depth + 1)
            if self._take().value != ")":
                raise InstallError("Expected ')' to close SPDX expression group")
            return term
        term = self._simple()
        if self._operator("WITH", (" ", "\t")):
            return {"kind": "with", "license": term, "addition": self._addition()}
        return term

    def _combine(self, name, operand, depth):
        terms = [operand(depth)]
        while self._operator(name, (" ", "\t", "(", ")")):
            terms.append(operand(depth))
        if len(terms) == 1:
            return terms[0]
        return {"kind": name.lower(), "operands": terms}

    def _and(self, depth):
        return self._combine("AND", self._term, depth)

    def _or(self, depth):
        return self._combine("OR", self._and, depth)

    def parse(self):
        tree = self._or(0)
        if self._peek().value:
            raise InstallError(f"Unexpected SPDX expression token {self._peek().value!r}")
        return tree


def parse_expression(expression: str, licenses: set[str], exceptions: set[str]) -> dict:
    """Parse SPDX 3.0.1 Annex B syntax against the pinned list.

    References require their licensing document. Syntax alone does not establish
    that an exception applies to a license or that a combination is permitted.
    """
    parser = _ExpressionParser(expression, licenses, exceptions)
    tree = parser.parse()
    single_license_id = None
    if tree["kind"] == "license" and not tree["or_later"]:
        single_license_id = tree["id"]
    return {
        "specification": "3.0.1",
        "expression": expression,
        "tree": tree,
        "single_license_id": single_license_id,
        "license_ids": sorted(parser.license_ids),
        "exception_ids": sorted(parser.exception_ids),
        "unresolved_references": sorted(parser.references),
    }


def render(
    text: bytes,
    mode: str,
    *,
    holder: str | None,
    year: str | None,
    preview: bool = False,
) -> bytes:
    """Return authorized output bytes from an already verified input text."""
    if mode == "unchanged":
        if holder is not None or year is not None:
            raise InstallError("This license is installed unchanged. Omit --holder and --year.")
        return text
    if mode != "mit-notice":
        raise InstallError("This license has no supported file-generation procedure")

    notices = list(_MIT_NOTICE.finditer(text))
    if len(notices) != 1:
        raise InstallError("The MIT text must contain exactly one supported copyright notice")
    if preview and holder is None and year is None:
        return text
    if holder is None or year is None:
        raise InstallError("MIT requires both --holder and --year")
    if not _YEAR.fullmatch(year):
        raise InstallError("The copyright year must be a four-digit ASCII year from 0001 to 9999")
    if (
        not holder
        or holder != holder.strip()
        or any(character in "<>" or _unsafe_character(character) for character in holder)
        or not any(not character.isspace() and character not in _JOINERS for character in holder)
        or _HOLDER_PLACEHOLDER.search(holder)
    ):
        raise InstallError("Provide an explicit, nonempty, single-line copyright holder")

    notice = notices[0]
    replacement = f"Copyright (c) {year} {holder}".encode("utf-8")
    return text[: notice.start()] + replacement + text[notice.end() :]


def _verify_companion_file(name, expected, *, directory=None, check_parent=None):
    initial = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if _is_link(initial) or not stat.S_ISREG(initial.st_mode):
        raise InstallError("GPLv3 companion must be a regular file without links")
    flags = os.O_RDONLY | (os.O_BINARY if directory is None else os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(opened, initial):
            raise InstallError("The GPLv3 companion changed during verification")
        if check_parent is not None:
            check_parent()
        if opened.st_size != len(expected) or stream.read(len(expected) + 1) != expected:
            raise InstallError("GPLv3 companion must match the exact bundled GPL version 3 text")
        if check_parent is not None:
            check_parent()
        current = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if (_is_link(current) or not os.path.samestat(opened, current)
                or (opened.st_size, opened.st_mtime_ns) != (current.st_size, current.st_mtime_ns)):
            raise InstallError("The GPLv3 companion changed during verification")
    return opened


def verify_gplv3_companion(output: Path, companion: Path, expected: bytes, *, stat_output=None) -> None:
    """Verify the existing GPL text and refuse to use its file as the supplement target."""
    output = _validate_path(output)
    companion = _validate_path(companion)
    if output == companion:
        raise InstallError("The LGPLv3 output must be distinct from the GPLv3 companion")
    try:
        if os.name == "nt":
            parent = _check_windows_parent(companion)

            def check_parent():
                if _check_windows_parent(companion) != parent:
                    raise InstallError("The GPLv3 companion directory changed during verification")

            verified = _verify_companion_file(companion, expected, check_parent=check_parent)
        else:
            directory = _open_posix_parent(companion)
            try:
                verified = _verify_companion_file(companion.name, expected, directory=directory)
            finally:
                os.close(directory)
        try:
            target = (stat_output or output.lstat)()
        except FileNotFoundError:
            return
        if os.path.samestat(verified, target):
            raise InstallError("The LGPLv3 output must be distinct from the GPLv3 companion")
    except OSError as failure:
        raise InstallError(f"Could not verify GPLv3 companion {companion}: {failure.strerror or failure}") from failure

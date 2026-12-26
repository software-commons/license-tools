"""Validate the companion and install an exact rendering at the caller's destination."""

import os
from pathlib import Path
import stat

from license_index.atomic_file import (
    InstallError, check_windows_parent, is_link, open_posix_parent, validate_output_path,
    write_license as write_license,
)
from license_index.records import LGPL_V3_IDS as LGPL_V3_IDS, LGPL_V3_SUPPLEMENT as LGPL_V3_SUPPLEMENT
from license_index.terms import parse_expression as parse_expression, render as render


def _verify_companion_file(name, expected, *, directory=None, check_parent=None):
    initial = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if is_link(initial) or not stat.S_ISREG(initial.st_mode):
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
        if (is_link(current) or not os.path.samestat(opened, current)
                or (opened.st_size, opened.st_mtime_ns) != (current.st_size, current.st_mtime_ns)):
            raise InstallError("The GPLv3 companion changed during verification")
    return opened


def verify_gplv3_companion(output: Path, companion: Path, expected: bytes, *, stat_output=None) -> None:
    """Verify the existing GPL text and refuse to use its file as the supplement target."""
    output = validate_output_path(output)
    companion = validate_output_path(companion)
    if output == companion:
        raise InstallError("The LGPLv3 output must be distinct from the GPLv3 companion")
    try:
        if os.name == "nt":
            parent = check_windows_parent(companion)

            def check_parent():
                if check_windows_parent(companion) != parent:
                    raise InstallError("The GPLv3 companion directory changed during verification")

            verified = _verify_companion_file(companion, expected, check_parent=check_parent)
        else:
            directory = open_posix_parent(companion)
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

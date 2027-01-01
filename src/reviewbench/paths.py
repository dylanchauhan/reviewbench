"""Classify repository paths for collection and mutation."""

from __future__ import annotations

from pathlib import PurePosixPath

DOC_SUFFIXES = {".md", ".rst", ".txt", ".adoc"}
PYTHON_SUFFIXES = {".py", ".pyi"}
TEST_DIR_NAMES = {"test", "tests", "testing"}


def is_python_path(path: str) -> bool:
    return PurePosixPath(path).suffix in PYTHON_SUFFIXES


def is_test_path(path: str) -> bool:
    posix = PurePosixPath(path)
    parts = {part.lower() for part in posix.parts}
    name = posix.name.lower()
    if parts & TEST_DIR_NAMES:
        return True
    return name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"


def is_doc_path(path: str) -> bool:
    posix = PurePosixPath(path)
    if posix.suffix.lower() in DOC_SUFFIXES:
        return True
    return any(part.lower() in {"docs", "doc", "documentation"} for part in posix.parts)


def is_python_source_path(path: str) -> bool:
    return is_python_path(path) and not is_test_path(path) and not is_doc_path(path)


def language_for_path(path: str) -> str | None:
    if is_python_path(path):
        return "python"
    return None

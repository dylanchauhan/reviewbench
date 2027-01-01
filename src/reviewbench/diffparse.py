"""Parse unified diffs and recover changed line numbers in the new file."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass
class FileDiff:
    path: str
    old_path: str | None
    status: str
    added_lines: list[int] = field(default_factory=list)
    changed_lines: list[int] = field(default_factory=list)


def parse_unified_diff(diff: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    current: FileDiff | None = None
    new_lineno = 0
    in_hunk = False

    for raw_line in diff.splitlines():
        if raw_line.startswith("diff --git "):
            current = _start_file(raw_line)
            files.append(current)
            in_hunk = False
            continue
        if current is None:
            continue
        if raw_line.startswith("--- "):
            old = raw_line[4:]
            current.old_path = None if old == "/dev/null" else _strip_prefix(old)
            if old == "/dev/null":
                current.status = "added"
            continue
        if raw_line.startswith("+++ "):
            new = raw_line[4:]
            if new == "/dev/null":
                current.status = "deleted"
                current.path = current.old_path or current.path
            else:
                current.path = _strip_prefix(new)
            continue
        hunk = HUNK_RE.match(raw_line)
        if hunk:
            new_lineno = int(hunk.group(3))
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if raw_line.startswith("\\"):
            continue
        if raw_line.startswith("+"):
            current.added_lines.append(new_lineno)
            current.changed_lines.append(new_lineno)
            new_lineno += 1
        elif raw_line.startswith("-"):
            continue
        else:
            new_lineno += 1
    return files


def changed_line_map(diff: str) -> dict[str, list[int]]:
    mapping: dict[str, list[int]] = {}
    for file_diff in parse_unified_diff(diff):
        if file_diff.status == "deleted":
            continue
        mapping[file_diff.path] = sorted(set(file_diff.changed_lines))
    return mapping


def _start_file(header: str) -> FileDiff:
    # diff --git a/foo.py b/foo.py
    parts = header.split(" ")
    path = "unknown"
    old_path = None
    if len(parts) >= 4:
        old_path = _strip_prefix(parts[2])
        path = _strip_prefix(parts[3])
    return FileDiff(path=path, old_path=old_path, status="modified")


def _strip_prefix(path: str) -> str:
    if path.startswith("a/") or path.startswith("b/"):
        return path[2:]
    return path

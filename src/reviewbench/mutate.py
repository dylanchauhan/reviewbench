"""Line-local mutation operators applied only to PR-changed source lines."""

from __future__ import annotations

import ast
import io
import re
import tokenize
from collections.abc import Callable
from dataclasses import dataclass

KEYWORDS = {
    "False",
    "True",
    "None",
    "and",
    "as",
    "assert",
    "async",
    "await",
    "break",
    "class",
    "continue",
    "def",
    "del",
    "elif",
    "else",
    "except",
    "finally",
    "for",
    "from",
    "global",
    "if",
    "import",
    "in",
    "is",
    "lambda",
    "nonlocal",
    "not",
    "or",
    "pass",
    "raise",
    "return",
    "try",
    "while",
    "with",
    "yield",
}

IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
COMPARISONS = [
    ("==", "!="),
    ("!=", "=="),
    ("<=", "<"),
    (">=", ">"),
    ("<", "<="),
    (">", ">="),
]


@dataclass(frozen=True)
class Mutation:
    operator: str
    line: int
    original_text: str
    mutated_text: str
    description: str


OperatorFn = Callable[[str, int, list[str]], Mutation | None]


def generate_mutations(
    source: str,
    changed_lines: list[int],
    *,
    max_mutations: int = 8,
) -> list[Mutation]:
    lines = source.splitlines()
    code_lines = _code_line_numbers(source)
    blocked_lines = _non_body_line_numbers(source)
    eligible = [
        number
        for number in changed_lines
        if 1 <= number <= len(lines)
        and number in code_lines
        and number not in blocked_lines
        and _is_mutable_line(lines[number - 1])
    ]
    found: list[Mutation] = []
    used_lines: set[int] = set()
    for operator in OPERATORS:
        for number in eligible:
            if number in used_lines:
                continue
            mutation = operator(lines[number - 1], number, lines)
            if mutation is None:
                continue
            if not _still_parses(lines, mutation):
                continue
            found.append(mutation)
            used_lines.add(number)
            break
        if len(found) >= max_mutations:
            break
    return found[:max_mutations]


def apply_mutation(source: str, mutation: Mutation) -> str:
    lines = source.splitlines(keepends=True)
    if mutation.line < 1 or mutation.line > len(lines):
        raise ValueError(f"line {mutation.line} is outside the file")
    original = lines[mutation.line - 1]
    newline = ""
    body = original
    if original.endswith("\r\n"):
        newline = "\r\n"
        body = original[:-2]
    elif original.endswith("\n"):
        newline = "\n"
        body = original[:-1]
    if body != mutation.original_text:
        raise ValueError(
            f"source line {mutation.line} does not match mutation original text"
        )
    lines[mutation.line - 1] = mutation.mutated_text + newline
    return "".join(lines)


def mutation_patch(path: str, original: str, mutated: str) -> str:
    import difflib

    return "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            mutated.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )


def off_by_one(line: str, number: int, _lines: list[str]) -> Mutation | None:
    replacements = [
        (r"\+\s*1\b", "+ 2", "Replaced `+ 1` with `+ 2`"),
        (r"-\s*1\b", "- 2", "Replaced `- 1` with `- 2`"),
        (r"\brange\(([^)]+)\)", r"range(\1 - 1)", "Shortened a `range(...)` bound by one"),
    ]
    for pattern, repl, description in replacements:
        mutated = re.sub(pattern, repl, line, count=1)
        if mutated != line:
            return Mutation("off_by_one", number, line, mutated, description)
    return None


def flip_comparison(line: str, number: int, _lines: list[str]) -> Mutation | None:
    for old, new in COMPARISONS:
        # Do not treat the `>` in a `->` return annotation as a comparison.
        pattern = (
            rf"(?<![<>=!\-]){re.escape(old)}(?![=<])" if old in {"<", ">"} else re.escape(old)
        )
        if re.search(pattern, line):
            mutated = re.sub(pattern, new, line, count=1)
            if mutated != line:
                return Mutation(
                    "flip_comparison",
                    number,
                    line,
                    mutated,
                    f"Flipped comparison `{old}` to `{new}`",
                )
    return None


def flip_boolean(line: str, number: int, _lines: list[str]) -> Mutation | None:
    swaps = [
        (r"\band\b", "or", "Flipped `and` to `or`"),
        (r"\bor\b", "and", "Flipped `or` to `and`"),
        (r"\bTrue\b", "False", "Flipped `True` to `False`"),
        (r"\bFalse\b", "True", "Flipped `False` to `True`"),
        (r"\bnot\s+", "", "Removed a boolean `not`"),
    ]
    for pattern, repl, description in swaps:
        mutated = re.sub(pattern, repl, line, count=1)
        if mutated != line:
            return Mutation("flip_boolean", number, line, mutated, description)
    return None


def wrong_variable(line: str, number: int, lines: list[str]) -> Mutation | None:
    names = _local_names(line)
    if not names:
        return None
    same_line = [name for name in names[1:] if name != names[0]]
    nearby = []
    start = max(0, number - 8)
    end = min(len(lines), number + 7)
    for other in lines[start:end]:
        nearby.extend(_local_names(other))
    alternatives = same_line or [name for name in dict.fromkeys(nearby) if name not in names]
    if not alternatives:
        return None
    target = names[0]
    replacement = alternatives[0]
    mutated = re.sub(rf"\b{re.escape(target)}\b", replacement, line, count=1)
    if mutated == line:
        return None
    return Mutation(
        "wrong_variable",
        number,
        line,
        mutated,
        f"Replaced variable `{target}` with `{replacement}`",
    )


def remove_null_check(line: str, number: int, _lines: list[str]) -> Mutation | None:
    patterns = [
        (r"\bif\s+(.+?)\s+is\s+None\s*:", "if False:", "Removed a `is None` guard"),
        (r"\bif\s+(.+?)\s+is\s+not\s+None\s*:", "if True:", "Removed a `is not None` guard"),
        (r"\bis\s+None\b", "is not None", "Inverted a null check"),
        (r"\bis\s+not\s+None\b", "is None", "Inverted a non-null check"),
    ]
    for pattern, repl, description in patterns:
        mutated = re.sub(pattern, repl, line, count=1)
        if mutated != line:
            indent = re.match(r"\s*", line).group(0)
            if mutated.startswith("if "):
                mutated = indent + mutated
            return Mutation("remove_null_check", number, line, mutated, description)
    return None


def swap_args(line: str, number: int, _lines: list[str]) -> Mutation | None:
    match = re.search(r"\b([A-Za-z_][A-Za-z0-9_]*)\(([^,\n]+),\s*([^,\n\)]+)\)", line)
    if not match:
        return None
    first = match.group(2).strip()
    second = match.group(3).strip()
    if not first or not second or first == second:
        return None
    mutated = (
        line[: match.start(2)]
        + second
        + line[match.end(2) : match.start(3)]
        + first
        + line[match.end(3) :]
    )
    if mutated == line:
        return None
    return Mutation(
        "swap_args",
        number,
        line,
        mutated,
        f"Swapped call arguments `{first}` and `{second}`",
    )


def change_return(line: str, number: int, _lines: list[str]) -> Mutation | None:
    match = re.match(r"^(\s*)return\s+(.+?)\s*$", line)
    if not match:
        return None
    value = match.group(2)
    if value == "None":
        replacement = "False"
    elif value in {"True", "False"}:
        replacement = "True" if value == "False" else "False"
    else:
        replacement = "None"
    mutated = f"{match.group(1)}return {replacement}"
    return Mutation(
        "change_return",
        number,
        line,
        mutated,
        f"Changed return value from `{value}` to `{replacement}`",
    )


def drop_exception(line: str, number: int, _lines: list[str]) -> Mutation | None:
    stripped = line.lstrip()
    indent = line[: len(line) - len(stripped)]
    if stripped.startswith("raise "):
        return Mutation(
            "drop_exception",
            number,
            line,
            f"{indent}pass",
            "Dropped a `raise` and replaced it with `pass`",
        )
    match = re.match(r"except\s+([A-Za-z_][A-Za-z0-9_\.]*)", stripped)
    if match and match.group(1) != "Exception":
        mutated = line.replace(match.group(1), "Exception", 1)
        return Mutation(
            "drop_exception",
            number,
            line,
            mutated,
            f"Broadened `except {match.group(1)}` to `except Exception`",
        )
    return None


OPERATORS: list[OperatorFn] = [
    off_by_one,
    flip_comparison,
    flip_boolean,
    remove_null_check,
    swap_args,
    change_return,
    drop_exception,
    wrong_variable,
]


def _is_mutable_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return False
    if stripped.startswith(("import ", "from ", "@")):
        return False
    # Signature lines are declarations, not executable body bugs.
    return not stripped.startswith(("def ", "async def ", "class "))


def _non_body_line_numbers(source: str) -> set[int]:
    """Return lines that belong to headers, decorators, or annotation-only statements."""
    blocked: set[int] = set()
    lines = source.splitlines()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        for index, line in enumerate(lines, start=1):
            stripped = line.lstrip()
            if stripped.startswith(("def ", "async def ", "class ", "@", ")")):
                blocked.add(index)
        return blocked

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = node.lineno
            body = getattr(node, "body", None) or []
            end = _header_end_line(node, body, lines)
            blocked.update(range(start, max(start, end) + 1))
            for decorator in node.decorator_list:
                dec_start = decorator.lineno
                dec_end = getattr(decorator, "end_lineno", dec_start) or dec_start
                blocked.update(range(dec_start, dec_end + 1))
        elif isinstance(node, ast.AnnAssign) and node.value is None:
            start = node.lineno
            end = getattr(node, "end_lineno", start) or start
            blocked.update(range(start, end + 1))
    for index, line in enumerate(lines, start=1):
        if line.lstrip().startswith(")"):
            blocked.add(index)
    return blocked


def _header_end_line(node: ast.AST, body: list[ast.stmt], lines: list[str]) -> int:
    start = node.lineno
    if not body:
        return getattr(node, "end_lineno", start) or start
    first = body[0]
    # `def f(): return 1` and `) -> int: ...` keep a body statement on the header line.
    if first.lineno == start:
        return start
    if 1 <= first.lineno <= len(lines):
        prefix = lines[first.lineno - 1][: first.col_offset]
        if prefix.rstrip().endswith(":"):
            return first.lineno
    return first.lineno - 1


def _identifiers(line: str) -> list[str]:
    names = []
    for match in IDENT_RE.finditer(line):
        name = match.group(0)
        if name not in KEYWORDS:
            names.append(name)
    return names


def _local_names(line: str) -> list[str]:
    names = []
    for name in _identifiers(line):
        if name in {"self", "cls"}:
            continue
        if name.startswith("__") and name.endswith("__"):
            continue
        names.append(name)
    return names


def _code_line_numbers(source: str) -> set[int]:
    """Return line numbers that contain executable code rather than comments or strings."""
    code_lines: set[int] = set()
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for token in tokens:
            if token.type in {
                tokenize.NAME,
                tokenize.OP,
                tokenize.NUMBER,
            }:
                code_lines.add(token.start[0])
    except tokenize.TokenError:
        return set(range(1, source.count("\n") + 2))
    return code_lines


def _still_parses(lines: list[str], mutation: Mutation) -> bool:
    updated = list(lines)
    updated[mutation.line - 1] = mutation.mutated_text
    source = "\n".join(updated) + "\n"
    try:
        ast.parse(source)
    except SyntaxError:
        return False
    return True

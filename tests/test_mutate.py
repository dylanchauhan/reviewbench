from reviewbench.mutate import apply_mutation, generate_mutations

SOURCE = '''\
def clamp(value, low, high):
    if value is None:
        return low
    if value < low:
        return low
    if value > high:
        return high
    return value + 1


def parse(text):
    try:
        return int(text)
    except ValueError:
        raise RuntimeError("bad")
'''


def test_mutations_only_touch_changed_lines() -> None:
    mutations = generate_mutations(SOURCE, changed_lines=[3, 4, 5, 8], max_mutations=8)
    assert mutations
    assert all(item.line in {3, 4, 5, 8} for item in mutations)
    operators = {item.operator for item in mutations}
    assert "remove_null_check" in operators or "change_return" in operators


def test_apply_mutation_rewrites_one_line() -> None:
    mutations = generate_mutations(SOURCE, changed_lines=[4], max_mutations=1)
    assert mutations
    mutated = apply_mutation(SOURCE, mutations[0])
    assert mutated != SOURCE
    assert mutations[0].mutated_text in mutated.splitlines()


def test_off_by_one_and_flip_comparison() -> None:
    source = "def f(n):\n    if n < 1:\n        return n + 1\n    return n\n"
    mutations = generate_mutations(source, changed_lines=[2, 3], max_mutations=8)
    operators = {item.operator for item in mutations}
    assert "off_by_one" in operators
    assert "flip_comparison" in operators


def test_mutations_skip_docstrings() -> None:
    source = 'def f():\n    """Set flag to True."""\n    return True\n'
    mutations = generate_mutations(source, changed_lines=[2, 3], max_mutations=8)
    assert mutations
    assert all(item.line == 3 for item in mutations)


def test_wrong_variable_does_not_replace_self() -> None:
    source = "class C:\n    def f(self, index):\n        self._index = index\n"
    mutations = generate_mutations(source, changed_lines=[3], max_mutations=8)
    for item in mutations:
        assert "self" not in item.mutated_text or item.mutated_text.strip().startswith("self.")
        assert "__" not in item.mutated_text


def test_drop_exception_on_raise() -> None:
    source = "def f():\n    raise ValueError('x')\n"
    mutations = generate_mutations(source, changed_lines=[2], max_mutations=8)
    assert any(item.operator == "drop_exception" for item in mutations)
    dropped = next(item for item in mutations if item.operator == "drop_exception")
    assert dropped.mutated_text.strip() == "pass"


def test_mutations_skip_function_headers_and_annotations() -> None:
    source = '''\
def seek(self, index):
    return index + 1

async def parse_requirement(value: str) -> str:
    return value

def annotated(x: "Bar") -> "Baz":
    return x

class Box:
    count: int
    def size(self, width, height):
        return width + height
'''
    header_lines = [1, 4, 7, 10, 11, 12]
    mutations = generate_mutations(source, changed_lines=header_lines, max_mutations=8)
    assert mutations == []

    body = generate_mutations(source, changed_lines=[2, 5, 8, 13], max_mutations=8)
    assert body
    assert all(item.line in {2, 5, 8, 13} for item in body)
    assert all(
        not item.original_text.lstrip().startswith(("def ", "async def ", "class "))
        for item in body
    )


def test_mutations_skip_multiline_signatures() -> None:
    source = '''\
def seek(
    self,
    index: "int",
) -> int:
    return index
'''
    mutations = generate_mutations(source, changed_lines=[1, 2, 3, 4], max_mutations=8)
    assert mutations == []
    body = generate_mutations(source, changed_lines=[5], max_mutations=8)
    assert body
    assert body[0].line == 5


def test_mutations_skip_signature_close_with_ellipsis_body() -> None:
    source = '''\
def load(
    value: int,
) -> int: ...
'''
    mutations = generate_mutations(source, changed_lines=[1, 2, 3], max_mutations=8)
    assert mutations == []


def test_flip_comparison_ignores_return_arrow() -> None:
    from reviewbench.mutate import flip_comparison

    # A bare `->` should not be treated as `>`.
    assert flip_comparison("def f() -> int:", 1, ["def f() -> int:"]) is None
    assert flip_comparison("    mapper = factory -> value", 1, []) is None

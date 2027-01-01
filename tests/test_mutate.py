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

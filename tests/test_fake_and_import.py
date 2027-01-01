from pathlib import Path

from reviewbench.fake_reviewer import FakeReviewer
from reviewbench.import_reviewer import ImportReviewer
from reviewbench.review_models import ReviewCase

CASE = ReviewCase(
    case_id="demo/repo#1/wrong_variable-L11",
    kind="mutated",
    repo="demo/repo",
    pr_number=1,
    title="Fix clamp",
    diff=(
        "diff --git a/pkg/mod.py b/pkg/mod.py\n"
        "--- a/pkg/mod.py\n"
        "+++ b/pkg/mod.py\n"
        "@@ -10,3 +10,4 @@ def foo():\n"
        "     x = 1\n"
        "+    y = 3\n"
        "     return y\n"
        "diff --git a/tests/test_mod.py b/tests/test_mod.py\n"
        "--- a/tests/test_mod.py\n"
        "+++ b/tests/test_mod.py\n"
        "@@ -1,2 +1,3 @@\n"
        " def test_foo():\n"
        "+    assert True\n"
    ),
    base_sha="aaa",
    merge_sha="bbb",
    candidate_id="demo/repo#1",
)


def test_heuristic_comments_on_added_source_lines_only() -> None:
    result = FakeReviewer("heuristic").review(CASE)
    assert result.reviewer == "fake-heuristic"
    assert len(result.comments) == 1
    assert result.comments[0].file == "pkg/mod.py"
    assert result.comments[0].line == 11


def test_silent_reviewer_emits_nothing() -> None:
    result = FakeReviewer("silent").review(CASE)
    assert result.comments == []


def test_import_reviewer_reads_jsonl(tmp_path: Path) -> None:
    path = tmp_path / "reviews.jsonl"
    path.write_text(
        '{"case_id": "demo/repo#1/wrong_variable-L11", "comments": ['
        '{"file": "pkg/mod.py", "line": 11, "message": "wrong name", "severity": "error"}]}\n',
        encoding="utf-8",
    )
    result = ImportReviewer.from_path(path).review(CASE)
    assert result.error is None
    assert result.comments[0].line == 11
    assert result.comments[0].severity == "error"


def test_import_reviewer_reports_missing_case(tmp_path: Path) -> None:
    path = tmp_path / "reviews.json"
    path.write_text("[]", encoding="utf-8")
    result = ImportReviewer.from_path(path).review(CASE)
    assert result.error is not None
    assert result.comments == []

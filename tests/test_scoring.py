from pathlib import Path

from reviewbench.models import GroundTruth
from reviewbench.review_models import ReviewComment
from reviewbench.scoring import (
    keyword_describes_bug,
    location_matches,
    score_reviews,
    wilson_interval,
)

TRUTH = GroundTruth(
    bug_id="demo/repo#1/wrong_variable-L11",
    file="pkg/mod.py",
    start_line=11,
    end_line=11,
    operator="wrong_variable",
    description="Replaced variable `_index` with `index`",
    original_text="            self._index = index",
    mutated_text="            self.index = index",
)


def test_location_match_respects_file_and_tolerance() -> None:
    hit = ReviewComment(file="pkg/mod.py", line=13, message="near the bug")
    miss_file = ReviewComment(file="pkg/other.py", line=11, message="wrong file")
    miss_line = ReviewComment(file="pkg/mod.py", line=20, message="too far")
    no_line = ReviewComment(file="pkg/mod.py", line=None, message="file-level")
    assert location_matches(hit, TRUTH, tolerance=3)
    assert not location_matches(miss_file, TRUTH, tolerance=3)
    assert not location_matches(miss_line, TRUTH, tolerance=3)
    assert not location_matches(no_line, TRUTH, tolerance=3)


def test_wilson_interval_is_wider_for_small_n() -> None:
    small = wilson_interval(1, 2)
    large = wilson_interval(50, 100)
    assert small is not None and large is not None
    assert (small[1] - small[0]) > (large[1] - large[0])


def test_keyword_judge_requires_overlap() -> None:
    good = ReviewComment(
        file="pkg/mod.py",
        line=11,
        message="wrong_variable: self.index should stay self._index",
    )
    vague = ReviewComment(file="pkg/mod.py", line=11, message="Added line may be incorrect.")
    assert keyword_describes_bug(good, TRUTH)
    assert not keyword_describes_bug(vague, TRUTH)


def test_score_reviews_writes_csv_and_metrics(tmp_path: Path) -> None:
    mutations = tmp_path / "mutations.jsonl"
    mutations.write_text(
        (
            '{"id": "demo/repo#1/wrong_variable-L11", "candidate_id": "demo/repo#1", '
            '"repo": "demo/repo", "pr_number": 1, "base_sha": "a", "merge_sha": "b", '
            '"language": "python", "original_diff": "", "mutation_patch": "", '
            '"ground_truth": {"bug_id": "demo/repo#1/wrong_variable-L11", "file": "pkg/mod.py", '
            '"start_line": 11, "end_line": 11, "operator": "wrong_variable", '
            '"description": "Replaced variable `_index` with `index`", '
            '"original_text": "self._index = index", "mutated_text": "self.index = index"}, '
            '"test_command": "pytest", "install_commands": [], '
            '"validation": {"status": "validated", "kept": true, "runner": "venv", '
            '"python": "3.12", "validated_at": "2027-01-01T00:00:00+00:00"}}\n'
        ),
        encoding="utf-8",
    )
    reviews = tmp_path / "reviews.jsonl"
    reviews.write_text(
        '{"case_id": "demo/repo#1/wrong_variable-L11", "reviewer": "fake", "kind": "mutated", '
        '"repo": "demo/repo", "comments": [{"file": "pkg/mod.py", "line": 11, '
        '"message": "bad"}]}\n'
        '{"case_id": "clean:demo/repo#1", "reviewer": "fake", "kind": "clean", '
        '"repo": "demo/repo", "comments": [{"file": "pkg/mod.py", "line": 4, '
        '"message": "nit"}]}\n',
        encoding="utf-8",
    )
    summary = score_reviews(reviews, mutations, out_dir=tmp_path / "scores", judge="none")
    assert summary["recall"] == 1.0
    assert summary["clean_false_alarm_rate"] == 1.0
    assert summary["precision"] == 0.5
    assert (tmp_path / "scores" / "leaderboard.csv").exists()
    assert (tmp_path / "scores" / "case_scores.csv").exists()

from pathlib import Path

from reviewbench.cli import main
from reviewbench.fake_reviewer import FakeReviewer
from reviewbench.harness import run_reviewer
from reviewbench.review_cases import load_review_cases
from reviewbench.scoring import score_reviews


def test_fake_reviewer_end_to_end_on_sample(tmp_path: Path) -> None:
    cases = load_review_cases(
        Path("data/sample/mutations.jsonl"),
        candidates_path=Path("data/sample/candidates.jsonl"),
        include_clean=True,
    )
    reviews = tmp_path / "reviews.jsonl"
    stats = run_reviewer(
        cases,
        FakeReviewer("heuristic"),
        out_path=reviews,
        workers=2,
        cache_dir=tmp_path / "cache",
    )
    assert stats["cases"] == 23
    assert stats["errors"] == 0
    summary = score_reviews(
        reviews,
        Path("data/sample/mutations.jsonl"),
        out_dir=tmp_path / "scores",
        tolerance=3,
    )
    # The injected bugs sit on added source lines, so the heuristic catches them.
    assert summary["mutated_cases"] == 15
    assert summary["clean_cases"] == 8
    assert summary["recall"] == 1.0
    assert summary["precision"] is not None
    assert summary["precision"] < 1.0
    assert summary["clean_false_alarm_rate"] is not None


def test_harness_does_not_show_reviewers_the_labels(tmp_path: Path) -> None:
    seen: list[object] = []

    class SpyReviewer:
        name = "spy"

        def review(self, case):  # noqa: ANN001
            seen.append(case)
            from reviewbench.review_models import ReviewResult

            return ReviewResult(case_id=case.case_id, reviewer=self.name, comments=[])

    cases = load_review_cases(
        Path("data/sample/mutations.jsonl"),
        candidates_path=Path("data/sample/candidates.jsonl"),
        include_clean=True,
    )
    run_reviewer(cases, SpyReviewer(), out_path=tmp_path / "reviews.jsonl", workers=1)
    assert len(seen) == len(cases)
    for original, visible in zip(cases, seen, strict=True):
        assert visible.kind == "review"
        assert visible.case_id == original.public_id
        blob = str(visible.reviewer_payload()) + str(visible.__dict__)
        assert "changed_file" not in blob
        assert "wrong_variable" not in blob
        assert "swap_args" not in blob
        assert original.case_id not in blob
        assert original.kind not in {"review"}


def test_cli_harness_sample(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    out_dir = tmp_path / "sample-run"
    code = main(
        [
            "harness",
            "--sample",
            "--reviewer",
            "fake",
            "--out-dir",
            str(out_dir),
            "--workers",
            "2",
            "--cache-dir",
            str(tmp_path / "cache"),
        ]
    )
    assert code == 0
    assert (out_dir / "reviews.jsonl").exists()
    assert (out_dir / "scores" / "summary.json").exists()
    assert (out_dir / "scores" / "leaderboard.csv").exists()


def test_run_reviewer_writes_incrementally_and_logs_errors(tmp_path: Path, caplog) -> None:  # noqa: ANN001
    from reviewbench.review_models import ReviewResult

    class Boom:
        name = "boom"

        def review(self, case):  # noqa: ANN001
            return ReviewResult(
                case_id=case.case_id,
                reviewer=self.name,
                comments=[],
                error="sandbox PR was not opened",
            )

    cases = load_review_cases(
        Path("data/sample/mutations.jsonl"),
        candidates_path=Path("data/sample/candidates.jsonl"),
        include_clean=False,
        limit=2,
    )
    out = tmp_path / "reviews.jsonl"
    with caplog.at_level("ERROR"):
        stats = run_reviewer(cases, Boom(), out_path=out, workers=1)
    assert stats["errors"] == 2
    lines = [line for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert "sandbox PR was not opened" in caplog.text


def test_cli_harness_exits_nonzero_when_cases_error(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    from reviewbench.review_models import ReviewResult

    class Boom:
        name = "boom"

        def review(self, case):  # noqa: ANN001
            return ReviewResult(
                case_id=case.case_id,
                reviewer=self.name,
                comments=[],
                error="create pull failed",
            )

    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    monkeypatch.setattr("reviewbench.cli.build_reviewer", lambda *args, **kwargs: Boom())
    out_dir = tmp_path / "boom-run"
    code = main(
        [
            "harness",
            "--sample",
            "--reviewer",
            "fake",
            "--limit",
            "1",
            "--out-dir",
            str(out_dir),
            "--workers",
            "1",
            "--cache-dir",
            str(tmp_path / "cache"),
        ]
    )
    assert code == 1
    assert (out_dir / "reviews.jsonl").exists()
    assert not (out_dir / "scores" / "summary.json").exists()

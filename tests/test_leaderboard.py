import json
from pathlib import Path

from reviewbench.cli import main
from reviewbench.leaderboard import load_result_row, write_leaderboard


def _write_run(root: Path, *, reviewer: str, recall: float, latency: float, cost: float) -> Path:
    scores = root / "scores"
    scores.mkdir(parents=True)
    summary = {
        "reviewer": reviewer,
        "recall": recall,
        "recall_ci95": [0.2, 0.9],
        "precision": 0.5,
        "precision_ci95": [0.1, 0.8],
        "clean_false_alarm_rate": 0.25,
        "clean_false_alarm_ci95": [0.05, 0.6],
        "cases": 23,
        "mutated_cases": 15,
        "clean_cases": 8,
    }
    (scores / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (root / "review_stats.json").write_text(
        json.dumps(
            {
                "reviewer": reviewer,
                "estimated_cost_usd": cost,
                "mean_latency_s": latency,
            }
        ),
        encoding="utf-8",
    )
    (root / "reviews.jsonl").write_text(
        json.dumps({"case_id": "a", "latency_s": latency, "comments": []}) + "\n",
        encoding="utf-8",
    )
    return root


def test_leaderboard_reads_harness_dirs(tmp_path: Path) -> None:
    fake = _write_run(
        tmp_path / "fake", reviewer="fake-heuristic", recall=1.0, latency=0.01, cost=0.0
    )
    silent = _write_run(
        tmp_path / "silent", reviewer="fake-silent", recall=0.0, latency=0.02, cost=0.0
    )
    out_dir = tmp_path / "board"
    result = write_leaderboard([fake, silent], out_dir=out_dir)
    assert result["reviewers"] == ["fake-heuristic", "fake-silent"]
    markdown = (out_dir / "leaderboard.md").read_text(encoding="utf-8")
    csv_text = (out_dir / "leaderboard.csv").read_text(encoding="utf-8")
    assert "fake-heuristic" in markdown
    assert "Clean FAR" in markdown
    assert "0.25" in markdown
    assert "cost_usd" in csv_text
    assert "latency_s" in csv_text
    row = load_result_row(fake / "scores" / "summary.json")
    assert row["n"] == 23
    assert row["latency_s"] == 0.01
    assert row["cost_usd"] == 0.0


def test_cli_leaderboard(tmp_path: Path) -> None:
    fake = _write_run(
        tmp_path / "fake", reviewer="fake-heuristic", recall=1.0, latency=0.01, cost=0.0
    )
    out_dir = tmp_path / "board"
    code = main(["leaderboard", str(fake), "--out-dir", str(out_dir)])
    assert code == 0
    assert (out_dir / "leaderboard.md").exists()
    assert (out_dir / "leaderboard.csv").exists()


def test_leaderboard_excludes_reviewer_with_errors(tmp_path: Path) -> None:
    good = _write_run(
        tmp_path / "good", reviewer="fake-heuristic", recall=1.0, latency=0.01, cost=0.0
    )
    bad = _write_run(
        tmp_path / "bad", reviewer="github:coderabbitai", recall=0.0, latency=1.0, cost=0.0
    )
    stats = json.loads((bad / "review_stats.json").read_text(encoding="utf-8"))
    stats["errors"] = 19
    (bad / "review_stats.json").write_text(json.dumps(stats), encoding="utf-8")
    out_dir = tmp_path / "board"
    result = write_leaderboard([good, bad], out_dir=out_dir)
    assert result["reviewers"] == ["fake-heuristic"]
    assert result["skipped"] == ["github:coderabbitai"]
    markdown = (out_dir / "leaderboard.md").read_text(encoding="utf-8")
    assert "github:coderabbitai" not in markdown

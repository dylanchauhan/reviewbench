"""Match review comments to ground-truth bugs and compute metrics."""

from __future__ import annotations

import csv
import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reviewbench.dataset import read_jsonl, write_json, write_jsonl
from reviewbench.models import GroundTruth, MutatedPR
from reviewbench.review_models import ReviewComment, ReviewResult

DEFAULT_TOLERANCE = 3


@dataclass
class GroundTruthIndex:
    bugs: dict[str, GroundTruth]
    operators: dict[str, str]
    repos: dict[str, str]
    kinds: dict[str, str]


@dataclass
class CommentMatch:
    case_id: str
    comment_index: int
    file: str
    line: int | None
    matched: bool
    bug_id: str | None = None
    judged: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "comment_index": self.comment_index,
            "file": self.file,
            "line": self.line,
            "matched": self.matched,
            "bug_id": self.bug_id,
            "judged": self.judged,
        }


@dataclass
class CaseScore:
    case_id: str
    kind: str
    repo: str
    operator: str | None
    caught: bool | None
    judged_caught: bool | None
    comment_count: int
    matched_comments: int
    false_alarm_comments: int
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "kind": self.kind,
            "repo": self.repo,
            "operator": self.operator,
            "caught": self.caught,
            "judged_caught": self.judged_caught,
            "comment_count": self.comment_count,
            "matched_comments": self.matched_comments,
            "false_alarm_comments": self.false_alarm_comments,
            "error": self.error,
        }


@dataclass
class ScoreReport:
    reviewer: str
    tolerance: int
    judge: str
    cases: list[CaseScore] = field(default_factory=list)
    matches: list[CommentMatch] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)


def load_ground_truth(mutations_path: Path) -> GroundTruthIndex:
    bugs: dict[str, GroundTruth] = {}
    operators: dict[str, str] = {}
    repos: dict[str, str] = {}
    kinds: dict[str, str] = {}
    for raw in read_jsonl(mutations_path):
        record = MutatedPR.from_dict(raw)
        bugs[record.id] = record.ground_truth
        operators[record.id] = record.ground_truth.operator
        repos[record.id] = record.repo
        kinds[record.id] = "mutated"
        kinds[f"clean:{record.candidate_id}"] = "clean"
        repos[f"clean:{record.candidate_id}"] = record.repo
    return GroundTruthIndex(bugs=bugs, operators=operators, repos=repos, kinds=kinds)


def normalize_path(path: str) -> str:
    cleaned = path.strip().replace("\\", "/")
    if cleaned.startswith("a/") or cleaned.startswith("b/"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("./")


def location_matches(
    comment: ReviewComment, truth: GroundTruth, *, tolerance: int = DEFAULT_TOLERANCE
) -> bool:
    if not comment.file or not truth.file:
        return False
    if normalize_path(comment.file) != normalize_path(truth.file):
        return False
    if comment.line is None:
        return False
    start = comment.line
    end = comment.end_line if comment.end_line is not None else comment.line
    if end < start:
        start, end = end, start
    window_start = truth.start_line - tolerance
    window_end = truth.end_line + tolerance
    return not (end < window_start or start > window_end)


def keyword_describes_bug(comment: ReviewComment, truth: GroundTruth) -> bool:
    """Cheap deterministic judge: comment text overlaps the mutation."""
    haystack = comment.message.lower()
    needles = [
        truth.operator.lower(),
        truth.operator.replace("_", " "),
        truth.operator.replace("_", "-"),
        truth.mutated_text.strip().lower(),
        truth.original_text.strip().lower(),
    ]
    description_words = [word for word in truth.description.lower().split() if len(word) > 3]
    if any(needle and needle in haystack for needle in needles):
        return True
    hits = sum(1 for word in description_words if word in haystack)
    return hits >= 2


def score_reviews(
    reviews_path: Path,
    mutations_path: Path,
    *,
    out_dir: Path,
    tolerance: int = DEFAULT_TOLERANCE,
    judge: str = "none",
    judge_fn: Any | None = None,
) -> dict[str, Any]:
    index = load_ground_truth(mutations_path)
    results = [ReviewResult.from_dict(raw) for raw in read_jsonl(reviews_path)]
    reviewer = results[0].reviewer if results else "unknown"
    report = ScoreReport(reviewer=reviewer, tolerance=tolerance, judge=judge)

    for result in results:
        kind = result.kind or index.kinds.get(result.case_id, "mutated")
        truth = index.bugs.get(result.case_id)
        case_matches: list[CommentMatch] = []
        judged_hit = False
        location_hit = False
        matched_comments = 0
        for comment_index, comment in enumerate(result.comments):
            matched = bool(truth and location_matches(comment, truth, tolerance=tolerance))
            judged: bool | None = None
            if matched and truth is not None:
                location_hit = True
                matched_comments += 1
                judged = _judge_comment(comment, truth, judge=judge, judge_fn=judge_fn)
                if judged:
                    judged_hit = True
            match = CommentMatch(
                case_id=result.case_id,
                comment_index=comment_index,
                file=comment.file,
                line=comment.line,
                matched=matched,
                bug_id=truth.bug_id if matched and truth is not None else None,
                judged=judged,
            )
            case_matches.append(match)
            report.matches.append(match)
        false_alarms = len(result.comments) - matched_comments
        caught: bool | None
        judged_caught: bool | None
        if result.error or kind == "clean" or truth is None:
            caught = None
            judged_caught = None
        else:
            caught = location_hit
            judged_caught = judged_hit if judge != "none" else None
        report.cases.append(
            CaseScore(
                case_id=result.case_id,
                kind=kind,
                repo=result.repo or index.repos.get(result.case_id, ""),
                operator=index.operators.get(result.case_id),
                caught=caught,
                judged_caught=judged_caught,
                comment_count=len(result.comments),
                matched_comments=matched_comments,
                false_alarm_comments=false_alarms,
                error=result.error,
            )
        )

    report.summary = summarize_scores(report)
    write_outputs(report, out_dir)
    return report.summary


def summarize_scores(report: ScoreReport) -> dict[str, Any]:
    scored = [case for case in report.cases if not case.error]
    mutated = [case for case in scored if case.kind == "mutated" and case.caught is not None]
    clean = [case for case in scored if case.kind == "clean"]
    caught_n = sum(1 for case in mutated if case.caught)
    judged_n = sum(1 for case in mutated if case.judged_caught)
    comments = sum(case.comment_count for case in scored)
    matched = sum(case.matched_comments for case in scored)
    clean_with_comment = sum(1 for case in clean if case.comment_count > 0)
    mutated_false_alarm_prs = sum(1 for case in mutated if case.false_alarm_comments > 0)

    summary: dict[str, Any] = {
        "reviewer": report.reviewer,
        "tolerance": report.tolerance,
        "judge": report.judge,
        "cases": len(report.cases),
        "errors": sum(1 for case in report.cases if case.error),
        "mutated_cases": len(mutated),
        "clean_cases": len(clean),
        "bugs_caught": caught_n,
        "recall": _rate(caught_n, len(mutated)),
        "recall_ci95": wilson_interval(caught_n, len(mutated)),
        "precision": _rate(matched, comments),
        "precision_ci95": wilson_interval(matched, comments),
        "comments": comments,
        "matched_comments": matched,
        "false_alarm_comments": comments - matched,
        "clean_false_alarm_rate": _rate(clean_with_comment, len(clean)),
        "clean_false_alarm_ci95": wilson_interval(clean_with_comment, len(clean)),
        "mutated_prs_with_extra_comments": mutated_false_alarm_prs,
        "by_operator": _group_recall(mutated, key="operator"),
        "by_repo": _group_recall(mutated, key="repo"),
        "clean_false_alarms_by_repo": _group_clean(clean),
    }
    if report.judge != "none":
        summary["judged_bugs_caught"] = judged_n
        summary["judged_recall"] = _rate(judged_n, len(mutated))
        summary["judged_recall_ci95"] = wilson_interval(judged_n, len(mutated))
    return summary


def write_outputs(report: ScoreReport, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "summary.json", report.summary)
    write_jsonl(out_dir / "case_scores.jsonl", [case.to_dict() for case in report.cases])
    write_jsonl(out_dir / "matches.jsonl", [match.to_dict() for match in report.matches])
    _write_csv(out_dir / "case_scores.csv", [case.to_dict() for case in report.cases])
    leaderboard = [
        {
            "reviewer": report.summary.get("reviewer"),
            "recall": report.summary.get("recall"),
            "precision": report.summary.get("precision"),
            "clean_false_alarm_rate": report.summary.get("clean_false_alarm_rate"),
            "mutated_cases": report.summary.get("mutated_cases"),
            "clean_cases": report.summary.get("clean_cases"),
            "bugs_caught": report.summary.get("bugs_caught"),
            "comments": report.summary.get("comments"),
            "tolerance": report.tolerance,
            "judge": report.judge,
        }
    ]
    _write_csv(out_dir / "leaderboard.csv", leaderboard)
    write_jsonl(out_dir / "leaderboard.jsonl", leaderboard)


def wilson_interval(successes: int, n: int, z: float = 1.96) -> list[float] | None:
    """Wilson score interval for a binomial proportion."""
    if n <= 0:
        return None
    phat = successes / n
    z2 = z * z
    denom = 1.0 + z2 / n
    centre = phat + z2 / (2.0 * n)
    margin = z * math.sqrt((phat * (1.0 - phat) + z2 / (4.0 * n)) / n)
    low = max(0.0, (centre - margin) / denom)
    high = min(1.0, (centre + margin) / denom)
    return [round(low, 4), round(high, 4)]


def _judge_comment(
    comment: ReviewComment,
    truth: GroundTruth,
    *,
    judge: str,
    judge_fn: Any | None,
) -> bool | None:
    if judge == "none":
        return None
    if judge_fn is not None:
        return bool(judge_fn(comment, truth))
    if judge == "keyword":
        return keyword_describes_bug(comment, truth)
    if judge == "llm":
        raise RuntimeError("LLM judge requires a judge_fn; pass one from the CLI.")
    raise RuntimeError(f"Unknown judge {judge!r}. Use none, keyword, or llm.")


def _rate(successes: int, n: int) -> float | None:
    if n <= 0:
        return None
    return round(successes / n, 4)


def _group_recall(cases: list[CaseScore], *, key: str) -> dict[str, Any]:
    grouped: dict[str, list[CaseScore]] = defaultdict(list)
    for case in cases:
        grouped[str(getattr(case, key) or "unknown")].append(case)
    payload: dict[str, Any] = {}
    for name, items in sorted(grouped.items()):
        caught = sum(1 for case in items if case.caught)
        payload[name] = {
            "n": len(items),
            "caught": caught,
            "recall": _rate(caught, len(items)),
            "recall_ci95": wilson_interval(caught, len(items)),
        }
    return payload


def _group_clean(cases: list[CaseScore]) -> dict[str, Any]:
    grouped: dict[str, list[CaseScore]] = defaultdict(list)
    for case in cases:
        grouped[case.repo or "unknown"].append(case)
    payload: dict[str, Any] = {}
    for name, items in sorted(grouped.items()):
        flagged = sum(1 for case in items if case.comment_count > 0)
        payload[name] = {
            "n": len(items),
            "false_alarms": flagged,
            "false_alarm_rate": _rate(flagged, len(items)),
            "false_alarm_ci95": wilson_interval(flagged, len(items)),
        }
    return payload


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames = list(rows[0].keys())
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _csv_value(row.get(key)) for key in fieldnames})


def _csv_value(value: Any) -> Any:
    if isinstance(value, bool):
        return str(value).lower()
    if value is None:
        return ""
    return value

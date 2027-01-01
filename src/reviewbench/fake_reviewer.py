"""Deterministic reviewers for tests and no-key demos."""

from __future__ import annotations

import time

from reviewbench.diffparse import parse_unified_diff
from reviewbench.paths import is_python_source_path
from reviewbench.review_models import ReviewCase, ReviewComment, ReviewResult


class FakeReviewer:
    """A reviewer that never calls a network API.

    Modes:
    - `silent`: emit no comments. Useful as a zero-recall baseline.
    - `heuristic`: comment on every added Python source line in the diff.
      The injected bugs sit on added lines, so this catches them, but it
      also comments on every other added source line and therefore has
      poor precision. That is the point of the demo.
    """

    def __init__(self, mode: str = "heuristic") -> None:
        if mode not in {"heuristic", "silent"}:
            raise ValueError(f"Unknown fake reviewer mode: {mode}")
        self.mode = mode
        self.name = f"fake-{mode}"

    def review(self, case: ReviewCase) -> ReviewResult:
        started = time.monotonic()
        comments: list[ReviewComment] = []
        if self.mode == "heuristic":
            comments = _heuristic_comments(case.diff)
        return ReviewResult(
            case_id=case.case_id,
            reviewer=self.name,
            comments=comments,
            kind=case.kind,
            repo=case.repo,
            candidate_id=case.candidate_id,
            latency_s=round(time.monotonic() - started, 4),
        )


def _heuristic_comments(diff: str) -> list[ReviewComment]:
    comments: list[ReviewComment] = []
    for file_diff in parse_unified_diff(diff):
        if file_diff.status == "deleted":
            continue
        if not is_python_source_path(file_diff.path):
            continue
        for line in file_diff.added_lines:
            comments.append(
                ReviewComment(
                    file=file_diff.path,
                    line=line,
                    message=f"Added line {line} in {file_diff.path} may be incorrect.",
                    severity="warning",
                )
            )
    return comments

"""Score reviews that were produced outside the harness."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from reviewbench.dataset import read_jsonl
from reviewbench.review_models import ReviewCase, ReviewComment, ReviewResult
from reviewbench.reviewers import ReviewerError


class ImportReviewer:
    """Look up comments by `case_id` from a JSON or JSONL file.

    Accepted shapes:
    - JSONL `review_result` records (`case_id` + `comments`)
    - a JSON array of those objects
    - a JSON object mapping `case_id` to a comment list
    - GitHub-style review comments with `path`/`line`/`body`
    """

    def __init__(self, reviews: dict[str, ReviewResult], *, source: str) -> None:
        self.reviews = reviews
        self.name = f"import:{source}"
        self.aliases: dict[str, str] = {}

    def bind_aliases(self, public_to_internal: dict[str, str]) -> None:
        """Map opaque reviewer ids back to dataset case ids.

        Import files may be keyed by either id. The reviewer-facing case
        only carries the public id.
        """
        self.aliases = dict(public_to_internal)

    @classmethod
    def from_path(cls, path: Path | str) -> ImportReviewer:
        file_path = Path(path)
        if not file_path.exists():
            raise ReviewerError(f"Import path does not exist: {file_path}")
        reviews = load_imported_reviews(file_path)
        return cls(reviews, source=file_path.name)

    def review(self, case: ReviewCase) -> ReviewResult:
        found = (
            self.reviews.get(case.public_id)
            or self.reviews.get(case.case_id)
            or self.reviews.get(self.aliases.get(case.public_id, ""))
        )
        if found is None:
            return ReviewResult(
                case_id=case.case_id,
                reviewer=self.name,
                comments=[],
                kind=case.kind,
                repo=case.repo,
                candidate_id=case.candidate_id,
                error=f"No imported review for case_id {case.case_id}",
            )
        return ReviewResult(
            case_id=case.case_id,
            reviewer=self.name,
            comments=list(found.comments),
            kind=case.kind,
            repo=case.repo,
            candidate_id=case.candidate_id,
            raw_response=found.raw_response,
        )


def load_imported_reviews(path: Path) -> dict[str, ReviewResult]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl" or _looks_like_jsonl(text):
        records = list(read_jsonl(path))
        return _index_records(records)
    payload = json.loads(text)
    if isinstance(payload, list):
        return _index_records(payload)
    if isinstance(payload, dict):
        if "comments" in payload and "case_id" in payload:
            return _index_records([payload])
        reviews: dict[str, ReviewResult] = {}
        for case_id, value in payload.items():
            if isinstance(value, list):
                comments = [ReviewComment.from_dict(item) for item in value]
                reviews[str(case_id)] = ReviewResult(
                    case_id=str(case_id), reviewer="import", comments=comments
                )
            elif isinstance(value, dict):
                record = dict(value)
                record.setdefault("case_id", case_id)
                reviews[str(case_id)] = ReviewResult.from_dict(record)
        return reviews
    raise ReviewerError(f"Unsupported import format in {path}")


def _index_records(records: list[dict[str, Any]]) -> dict[str, ReviewResult]:
    indexed: dict[str, ReviewResult] = {}
    for record in records:
        case_id = record.get("case_id") or record.get("id")
        if not case_id:
            continue
        indexed[str(case_id)] = ReviewResult.from_dict({**record, "case_id": case_id})
    return indexed


def _looks_like_jsonl(text: str) -> bool:
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) <= 1:
        return False
    try:
        json.loads(lines[0])
        json.loads(lines[1])
    except json.JSONDecodeError:
        return False
    return True

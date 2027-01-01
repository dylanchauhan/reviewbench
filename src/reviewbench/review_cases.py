"""Build reviewer cases from mutated PRs and clean candidate PRs."""

from __future__ import annotations

from pathlib import Path

from reviewbench.dataset import read_jsonl
from reviewbench.models import CandidatePR, MutatedPR
from reviewbench.review_models import ReviewCase


def load_review_cases(
    mutations_path: Path,
    *,
    candidates_path: Path | None = None,
    include_clean: bool = True,
    kept_only: bool = True,
    limit: int | None = None,
) -> list[ReviewCase]:
    """Load mutated cases, then optional clean controls from the same PRs.

    Clean cases use the original merged-PR diff. Mutated cases use
    `reviewer_input.diff` (base → mutated merge) and never `mutation_patch`.
    """
    titles = _titles_by_candidate(candidates_path)
    cases: list[ReviewCase] = []
    seen_candidates: set[str] = set()

    for raw in read_jsonl(mutations_path):
        record = MutatedPR.from_dict(raw)
        if kept_only and not (record.validation and record.validation.kept):
            continue
        diff = _mutated_diff(record)
        if not diff.strip():
            continue
        cases.append(
            ReviewCase(
                case_id=record.id,
                kind="mutated",
                repo=record.repo,
                pr_number=record.pr_number,
                title=titles.get(record.candidate_id, f"{record.repo}#{record.pr_number}"),
                diff=diff,
                base_sha=record.base_sha,
                merge_sha=record.merge_sha,
                candidate_id=record.candidate_id,
                language=record.language,
            )
        )
        seen_candidates.add(record.candidate_id)
        if limit is not None and len(cases) >= limit:
            return cases

    if include_clean and candidates_path is not None:
        for raw in read_jsonl(candidates_path):
            candidate = CandidatePR.from_dict(raw)
            if candidate.id not in seen_candidates:
                continue
            cases.append(
                ReviewCase(
                    case_id=f"clean:{candidate.id}",
                    kind="clean",
                    repo=candidate.repo,
                    pr_number=candidate.pr_number,
                    title=candidate.title,
                    diff=candidate.diff,
                    base_sha=candidate.base_sha,
                    merge_sha=candidate.merge_sha,
                    candidate_id=candidate.id,
                    language=candidate.language,
                )
            )
    return cases


def _mutated_diff(record: MutatedPR) -> str:
    """Return only the reviewer-facing diff.

    Week-1 `reviewer_input` also stores `changed_file`, which is the
    ground-truth path. That field is ignored here and never copied onto
    the case a reviewer receives.
    """
    reviewer_input = record.reviewer_input or {}
    diff = reviewer_input.get("diff") or record.mutated_diff or ""
    return str(diff)


def _titles_by_candidate(candidates_path: Path | None) -> dict[str, str]:
    if candidates_path is None or not candidates_path.exists():
        return {}
    titles: dict[str, str] = {}
    for raw in read_jsonl(candidates_path):
        candidate = CandidatePR.from_dict(raw)
        titles[candidate.id] = candidate.title
    return titles

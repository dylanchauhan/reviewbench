"""Reviewer-facing records. Reviewers never see ground-truth labels."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Any

from reviewbench import SCHEMA_VERSION
from reviewbench.models import _drop_none

SEVERITIES = ("info", "warning", "error")


@dataclass
class ReviewComment:
    """One structured review comment.

    `line` is the new-file (right-hand) line number, matching ground-truth
    `start_line` / `end_line`. A missing line is a file-level comment.
    """

    file: str
    message: str
    line: int | None = None
    end_line: int | None = None
    severity: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return _drop_none(asdict(self))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ReviewComment:
        severity = data.get("severity")
        if isinstance(severity, str):
            severity = severity.strip().lower() or None
        line = data.get("line")
        end_line = data.get("end_line")
        return cls(
            file=str(data.get("file") or data.get("path") or ""),
            message=str(data.get("message") or data.get("body") or data.get("comment") or ""),
            line=int(line) if line is not None and str(line).strip() != "" else None,
            end_line=(
                int(end_line) if end_line is not None and str(end_line).strip() != "" else None
            ),
            severity=severity,
        )


@dataclass
class TokenUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return _drop_none(asdict(self))

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> TokenUsage | None:
        if not data:
            return None
        return cls(
            prompt_tokens=int(data.get("prompt_tokens") or 0),
            completion_tokens=int(data.get("completion_tokens") or 0),
            total_tokens=int(data.get("total_tokens") or 0),
            estimated_cost_usd=data.get("estimated_cost_usd"),
        )


@dataclass
class ReviewCase:
    """A PR diff a reviewer is allowed to see.

    Ground truth, mutation patches, and the mutated file name from validation
    are stripped before a case is handed to a reviewer.
    """

    case_id: str
    kind: str  # "mutated" or "clean"
    repo: str
    pr_number: int
    title: str
    diff: str
    base_sha: str
    merge_sha: str
    candidate_id: str
    language: str = "python"
    public_id: str = ""

    def __post_init__(self) -> None:
        if not self.public_id:
            self.public_id = hashlib.sha256(self.case_id.encode("utf-8")).hexdigest()[:12]

    def reviewer_payload(self) -> dict[str, Any]:
        """Public context for a reviewer. No labels and no operator names."""
        return {
            "public_id": self.public_id,
            "repo": self.repo,
            "pr_number": self.pr_number,
            "title": self.title,
            "diff": self.diff,
            "base_sha": self.base_sha,
            "merge_sha": self.merge_sha,
            "language": self.language,
        }

    def for_reviewer(self) -> ReviewCase:
        """Copy that is safe to hand to a reviewer.

        The internal `case_id` contains the mutation operator and line.
        `kind` would reveal whether a bug was injected. Both are replaced
        before any adapter sees the case.
        """
        return ReviewCase(
            case_id=self.public_id,
            kind="review",
            repo=self.repo,
            pr_number=self.pr_number,
            title=self.title,
            diff=self.diff,
            base_sha=self.base_sha,
            merge_sha=self.merge_sha,
            candidate_id="",
            language=self.language,
            public_id=self.public_id,
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["schema_version"] = SCHEMA_VERSION
        payload["record_type"] = "review_case"
        return payload


@dataclass
class ReviewResult:
    case_id: str
    reviewer: str
    comments: list[ReviewComment] = field(default_factory=list)
    kind: str = "mutated"
    repo: str = ""
    candidate_id: str = ""
    latency_s: float = 0.0
    cached: bool = False
    usage: TokenUsage | None = None
    error: str | None = None
    raw_response: str | None = None
    schema_version: str = SCHEMA_VERSION
    record_type: str = "review_result"

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "schema_version": self.schema_version,
            "record_type": self.record_type,
            "case_id": self.case_id,
            "reviewer": self.reviewer,
            "kind": self.kind,
            "repo": self.repo,
            "candidate_id": self.candidate_id,
            "comments": [comment.to_dict() for comment in self.comments],
            "latency_s": self.latency_s,
            "cached": self.cached,
            "usage": self.usage.to_dict() if self.usage else None,
            "error": self.error,
            "raw_response": self.raw_response,
        }
        return _drop_none(payload)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ReviewResult:
        comments = [ReviewComment.from_dict(item) for item in data.get("comments") or []]
        return cls(
            case_id=str(data["case_id"]),
            reviewer=str(data.get("reviewer") or "import"),
            comments=comments,
            kind=str(data.get("kind") or "mutated"),
            repo=str(data.get("repo") or ""),
            candidate_id=str(data.get("candidate_id") or ""),
            latency_s=float(data.get("latency_s") or 0.0),
            cached=bool(data.get("cached")),
            usage=TokenUsage.from_dict(data.get("usage")),
            error=data.get("error"),
            raw_response=data.get("raw_response"),
            schema_version=str(data.get("schema_version") or SCHEMA_VERSION),
            record_type=str(data.get("record_type") or "review_result"),
        )

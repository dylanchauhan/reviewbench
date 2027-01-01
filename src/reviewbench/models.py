"""Versioned dataset records for ReviewBench."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from reviewbench import SCHEMA_VERSION


def _drop_none(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _drop_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_drop_none(v) for v in value]
    return value


@dataclass
class ChangedFile:
    path: str
    status: str
    additions: int
    deletions: int
    language: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return _drop_none(asdict(self))


@dataclass
class CheckResult:
    name: str
    conclusion: str | None
    status: str | None = None
    html_url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return _drop_none(asdict(self))


@dataclass
class CandidatePR:
    """A merged PR that passed collection filters."""

    id: str
    repo: str
    pr_number: int
    title: str
    html_url: str
    author: str
    merged_at: str
    base_ref: str
    base_sha: str
    head_sha: str
    merge_sha: str
    language: str
    additions: int
    deletions: int
    changed_files_count: int
    changed_files: list[ChangedFile]
    diff: str
    test_command: str
    install_commands: list[str]
    ci_status: str
    ci_sha: str
    ci_source: str
    ci_checks: list[CheckResult] = field(default_factory=list)
    collection: dict[str, Any] = field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION
    record_type: str = "candidate_pr"

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["changed_files"] = [f.to_dict() for f in self.changed_files]
        payload["ci_checks"] = [c.to_dict() for c in self.ci_checks]
        return _drop_none(payload)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CandidatePR:
        files = [ChangedFile(**item) for item in data.get("changed_files", [])]
        checks = [CheckResult(**item) for item in data.get("ci_checks", [])]
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        known["changed_files"] = files
        known["ci_checks"] = checks
        return cls(**known)


@dataclass
class GroundTruth:
    bug_id: str
    file: str
    start_line: int
    end_line: int
    operator: str
    description: str
    original_text: str
    mutated_text: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GroundTruth:
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})


@dataclass
class TestRunResult:
    passed: bool
    exit_code: int | None
    duration_s: float
    timed_out: bool = False
    failed_tests: list[str] = field(default_factory=list)
    output_tail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TestRunResult:
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        known.setdefault("exit_code", None)
        known.setdefault("timed_out", False)
        known.setdefault("failed_tests", [])
        known.setdefault("output_tail", "")
        return cls(**known)


@dataclass
class ValidationResult:
    status: str
    kept: bool
    runner: str
    python: str
    validated_at: str
    unmutated: TestRunResult | None = None
    mutated: TestRunResult | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        if self.unmutated is not None:
            payload["unmutated"] = self.unmutated.to_dict()
        if self.mutated is not None:
            payload["mutated"] = self.mutated.to_dict()
        return _drop_none(payload)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ValidationResult:
        unmutated = data.get("unmutated")
        mutated = data.get("mutated")
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        known["unmutated"] = TestRunResult.from_dict(unmutated) if unmutated else None
        known["mutated"] = TestRunResult.from_dict(mutated) if mutated else None
        return cls(**known)


@dataclass
class MutatedPR:
    """A candidate PR with one injected bug and optional validation results.

    Week 2 reviewers should consume `reviewer_input.diff` (the mutated PR as a
    reviewer would see it) and match comments against `ground_truth`.
    """

    id: str
    candidate_id: str
    repo: str
    pr_number: int
    base_sha: str
    merge_sha: str
    language: str
    original_diff: str
    mutation_patch: str
    ground_truth: GroundTruth
    test_command: str
    install_commands: list[str]
    mutated_diff: str | None = None
    validation: ValidationResult | None = None
    reviewer_input: dict[str, Any] = field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION
    record_type: str = "mutated_pr"

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["ground_truth"] = self.ground_truth.to_dict()
        if self.validation is not None:
            payload["validation"] = self.validation.to_dict()
        if not payload.get("reviewer_input"):
            payload["reviewer_input"] = {
                "repo": self.repo,
                "pr_number": self.pr_number,
                "base_sha": self.base_sha,
                "merge_sha": self.merge_sha,
                "diff": self.mutated_diff or self.original_diff,
                "ground_truth_file": self.ground_truth.file,
            }
        return _drop_none(payload)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MutatedPR:
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        known["ground_truth"] = GroundTruth.from_dict(data["ground_truth"])
        if data.get("validation"):
            known["validation"] = ValidationResult.from_dict(data["validation"])
        return cls(**known)

"""Generate mutation records from collected candidate PRs."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from reviewbench.dataset import read_jsonl, write_json, write_jsonl
from reviewbench.diffparse import changed_line_map
from reviewbench.github_client import GitHubClient
from reviewbench.models import CandidatePR, GroundTruth, MutatedPR
from reviewbench.mutate import apply_mutation, generate_mutations, mutation_patch
from reviewbench.paths import is_python_source_path

LOGGER = logging.getLogger(__name__)


def inject_mutations(
    candidates_path: Path,
    out_path: Path,
    *,
    client: GitHubClient | None = None,
    max_mutations_per_pr: int = 8,
    limit: int | None = None,
    stats_path: Path | None = None,
    file_loader: Any | None = None,
) -> dict[str, Any]:
    github = client
    loader = file_loader
    if loader is None:
        github = github or GitHubClient()

        def loader(repo: str, path: str, ref: str) -> str:
            assert github is not None
            return github.get_file(repo, path, ref)

    records: list[MutatedPR] = []
    stats = {
        "candidates_read": 0,
        "mutations_generated": 0,
        "candidates_with_mutations": 0,
        "skipped": {},
    }

    for raw in read_jsonl(candidates_path):
        if limit is not None and stats["candidates_read"] >= limit:
            break
        candidate = CandidatePR.from_dict(raw)
        stats["candidates_read"] += 1
        produced = _inject_one(candidate, loader, max_mutations_per_pr, stats)
        if produced:
            stats["candidates_with_mutations"] += 1
            records.extend(produced)

    stats["mutations_generated"] = len(records)
    write_jsonl(out_path, [item.to_dict() for item in records])
    if stats_path is not None:
        write_json(stats_path, stats)
    return stats


def _inject_one(
    candidate: CandidatePR,
    loader: Any,
    max_mutations_per_pr: int,
    stats: dict[str, Any],
) -> list[MutatedPR]:
    line_map = changed_line_map(candidate.diff)
    mutations: list[MutatedPR] = []
    remaining = max_mutations_per_pr
    source_files = [
        item.path
        for item in candidate.changed_files
        if is_python_source_path(item.path) and item.status != "removed"
    ]
    if not source_files:
        _bump(stats["skipped"], "no_python_source")
        return []

    for path in source_files:
        if remaining <= 0:
            break
        changed = line_map.get(path) or []
        if not changed:
            continue
        try:
            source = loader(candidate.repo, path, candidate.merge_sha)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning(
                "Could not load %s@%s:%s (%s)",
                candidate.repo,
                candidate.merge_sha,
                path,
                exc,
            )
            _bump(stats["skipped"], "file_load_error")
            continue
        generated = generate_mutations(source, changed, max_mutations=remaining)
        for mutation in generated:
            mutated_source = apply_mutation(source, mutation)
            bug_id = f"{candidate.id}/{mutation.operator}-L{mutation.line}"
            record = MutatedPR(
                id=bug_id,
                candidate_id=candidate.id,
                repo=candidate.repo,
                pr_number=candidate.pr_number,
                base_sha=candidate.base_sha,
                merge_sha=candidate.merge_sha,
                language=candidate.language,
                original_diff=candidate.diff,
                mutation_patch=mutation_patch(path, source, mutated_source),
                ground_truth=GroundTruth(
                    bug_id=bug_id,
                    file=path,
                    start_line=mutation.line,
                    end_line=mutation.line,
                    operator=mutation.operator,
                    description=mutation.description,
                    original_text=mutation.original_text,
                    mutated_text=mutation.mutated_text,
                ),
                test_command=candidate.test_command,
                install_commands=candidate.install_commands,
                reviewer_input={
                    "repo": candidate.repo,
                    "pr_number": candidate.pr_number,
                    "title": candidate.title,
                    "base_sha": candidate.base_sha,
                    "merge_sha": candidate.merge_sha,
                    "diff": candidate.diff,
                    "note": "Reviewers should use mutated_diff, not mutation_patch",
                },
            )
            mutations.append(record)
            remaining -= 1
            if remaining <= 0:
                break
    if not mutations:
        _bump(stats["skipped"], "no_applicable_operator")
    return mutations


def _bump(counter: dict[str, int], key: str) -> None:
    counter[key] = counter.get(key, 0) + 1

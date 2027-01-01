"""Collect merged PRs that are good ReviewBench candidates."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from reviewbench.config import CollectConfig, RepoConfig, load_config
from reviewbench.dataset import write_json, write_jsonl
from reviewbench.github_client import GitHubClient
from reviewbench.models import CandidatePR, ChangedFile, CheckResult
from reviewbench.paths import is_python_source_path, is_test_path, language_for_path

LOGGER = logging.getLogger(__name__)

SUCCESS_CONCLUSIONS = {"success", "skipped", "neutral"}
FAILURE_CONCLUSIONS = {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}


def collect_candidates(
    config_path: Path,
    out_path: Path,
    *,
    client: GitHubClient | None = None,
    max_candidates: int | None = None,
    repos: list[str] | None = None,
    stats_path: Path | None = None,
) -> dict[str, Any]:
    config = load_config(config_path)
    github = client or GitHubClient()
    selected = [repo for repo in config.repos if repos is None or repo.name in repos]
    stats: dict[str, Any] = {
        "schema_version": config.schema_version,
        "started_at": _now(),
        "config_path": str(config_path),
        "repos": {},
        "prs_scanned": 0,
        "candidates_kept": 0,
        "rejected": {},
    }
    candidates: list[CandidatePR] = []
    tests_present_cache: dict[str, bool] = {}

    for repo_cfg in selected:
        repo_stats = {
            "scanned": 0,
            "kept": 0,
            "rejected": {},
        }
        LOGGER.info("Scanning %s", repo_cfg.name)
        try:
            merged = github.list_merged_pulls(
                repo_cfg.name,
                merged_limit=repo_cfg.scan_merged_prs,
                closed_limit=max(500, repo_cfg.scan_merged_prs * 8),
            )
        except Exception as exc:  # noqa: BLE001 - keep going across repos
            LOGGER.warning("Skipping %s: %s", repo_cfg.name, exc)
            repo_stats["rejected"]["repo_unavailable"] = 1
            _bump(stats["rejected"], "repo_unavailable")
            stats["repos"][repo_cfg.name] = repo_stats
            continue
        for summary in merged:
            if repo_stats["kept"] >= repo_cfg.max_candidates:
                break
            if max_candidates is not None and len(candidates) >= max_candidates:
                break
            repo_stats["scanned"] += 1
            stats["prs_scanned"] += 1
            number = int(summary["number"])
            try:
                candidate, reason = _evaluate_pr(
                    github, config, repo_cfg, number, tests_present_cache
                )
            except Exception as exc:  # noqa: BLE001 - collection should continue
                reason = f"error:{type(exc).__name__}"
                candidate = None
                LOGGER.warning("Failed %s#%s: %s", repo_cfg.name, number, exc)
            if candidate is None:
                _bump(repo_stats["rejected"], reason or "unknown")
                _bump(stats["rejected"], reason or "unknown")
                continue
            candidates.append(candidate)
            repo_stats["kept"] += 1
            stats["candidates_kept"] += 1
            LOGGER.info("Kept %s", candidate.id)
        stats["repos"][repo_cfg.name] = repo_stats
        if max_candidates is not None and len(candidates) >= max_candidates:
            break

    stats["finished_at"] = _now()
    write_jsonl(out_path, [item.to_dict() for item in candidates])
    if stats_path is not None:
        write_json(stats_path, stats)
    return stats


def _evaluate_pr(
    github: GitHubClient,
    config: CollectConfig,
    repo_cfg: RepoConfig,
    number: int,
    tests_present_cache: dict[str, bool],
) -> tuple[CandidatePR | None, str | None]:
    pull = github.get_pull(repo_cfg.name, number)
    if not pull.get("merged_at") or not pull.get("merge_commit_sha"):
        return None, "not_merged"

    additions = int(pull.get("additions") or 0)
    deletions = int(pull.get("deletions") or 0)
    changed_lines = additions + deletions
    files_count = int(pull.get("changed_files") or 0)
    if changed_lines < config.min_changed_lines:
        return None, "diff_too_small"
    if additions < config.min_additions:
        return None, "too_few_additions"
    if changed_lines > config.max_changed_lines:
        return None, "diff_too_large"
    if files_count > config.max_files:
        return None, "too_many_files"

    files = github.get_pull_files(repo_cfg.name, number)
    changed = [
        ChangedFile(
            path=item["filename"],
            status=item.get("status", "modified"),
            additions=int(item.get("additions") or 0),
            deletions=int(item.get("deletions") or 0),
            language=language_for_path(item["filename"]),
        )
        for item in files
    ]
    python_source = [item for item in changed if is_python_source_path(item.path)]
    if len(python_source) < config.min_python_source_files:
        return None, "no_python_source"

    other_source = [
        item
        for item in changed
        if _suffix(item.path) in {".js", ".ts", ".go", ".rs", ".java", ".c", ".h", ".cpp", ".rb"}
    ]
    if other_source:
        return None, "mixed_language"

    tests_changed = any(is_test_path(item.path) for item in changed)
    if config.require_tests_changed_or_present and not tests_changed:
        present = tests_present_cache.get(repo_cfg.name)
        if present is None:
            present = _repo_has_tests(github, repo_cfg.name, pull["base"]["sha"])
            tests_present_cache[repo_cfg.name] = present
        if not present:
            return None, "no_tests"

    merge_sha = pull["merge_commit_sha"]
    head_sha = pull["head"]["sha"]
    ci_status, ci_sha, ci_source, checks = _ci_status(github, repo_cfg.name, merge_sha, head_sha)
    if config.require_ci_success and ci_status != "success":
        return None, f"ci_{ci_status}"

    diff = github.get_pull_diff(repo_cfg.name, number)
    collected_at = _now()
    candidate = CandidatePR(
        id=f"{repo_cfg.name}#{number}",
        repo=repo_cfg.name,
        pr_number=number,
        title=pull.get("title") or "",
        html_url=pull.get("html_url") or "",
        author=(pull.get("user") or {}).get("login") or "",
        merged_at=pull["merged_at"],
        base_ref=pull["base"]["ref"],
        base_sha=pull["base"]["sha"],
        head_sha=head_sha,
        merge_sha=merge_sha,
        language=config.language,
        additions=additions,
        deletions=deletions,
        changed_files_count=files_count,
        changed_files=changed,
        diff=diff,
        test_command=repo_cfg.test_command,
        install_commands=repo_cfg.install_commands,
        ci_status=ci_status,
        ci_sha=ci_sha,
        ci_source=ci_source,
        ci_checks=checks,
        collection={
            "collected_at": collected_at,
            "filters": config.filters_dict(),
            "config_fingerprint": _fingerprint(config),
        },
    )
    return candidate, None


def _repo_has_tests(github: GitHubClient, repo: str, ref: str) -> bool:
    for path in ("tests", "test", "pytest.ini", "conftest.py"):
        if github.path_exists(repo, path, ref=ref):
            return True
    return False


def _ci_status(
    github: GitHubClient, repo: str, merge_sha: str, head_sha: str
) -> tuple[str, str, str, list[CheckResult]]:
    merge_result = _status_for_sha(github, repo, merge_sha)
    if merge_result[0] != "missing":
        return merge_result[0], merge_sha, "merge_sha", merge_result[1]
    head_result = _status_for_sha(github, repo, head_sha)
    if head_result[0] != "missing":
        return head_result[0], head_sha, "head_sha", head_result[1]
    return "missing", merge_sha, "none", []


def _status_for_sha(
    github: GitHubClient, repo: str, sha: str
) -> tuple[str, list[CheckResult]]:
    checks: list[CheckResult] = []
    runs = github.get_check_runs(repo, sha)
    for run in runs:
        checks.append(
            CheckResult(
                name=run.get("name") or "check",
                conclusion=run.get("conclusion"),
                status=run.get("status"),
                html_url=run.get("html_url"),
            )
        )
    combined = github.get_combined_status(repo, sha)
    for status in combined.get("statuses", []):
        checks.append(
            CheckResult(
                name=status.get("context") or "status",
                conclusion=status.get("state"),
                status=status.get("state"),
                html_url=status.get("target_url"),
            )
        )

    if not checks:
        return "missing", []

    conclusions = [(item.conclusion or "").lower() for item in checks]
    if any(value in FAILURE_CONCLUSIONS or value in {"failure", "error"} for value in conclusions):
        return "failure", checks
    pending = [
        item
        for item in checks
        if (item.status or "").lower() in {"queued", "in_progress", "pending"}
        and not item.conclusion
    ]
    if pending:
        return "pending", checks
    if any(value in SUCCESS_CONCLUSIONS or value == "success" for value in conclusions):
        return "success", checks
    if (combined.get("state") or "").lower() == "success":
        return "success", checks
    return "unknown", checks


def _fingerprint(config: CollectConfig) -> str:
    payload = json.dumps(config.filters_dict(), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def _bump(counter: dict[str, int], key: str) -> None:
    counter[key] = counter.get(key, 0) + 1


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _suffix(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    if "." not in name:
        return ""
    return "." + name.rsplit(".", 1)[-1].lower()

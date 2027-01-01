"""Validate mutations by running the original repository test suite."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from reviewbench.dataset import read_jsonl, write_json, write_jsonl
from reviewbench.models import MutatedPR, TestRunResult, ValidationResult
from reviewbench.mutate import Mutation, apply_mutation

LOGGER = logging.getLogger(__name__)
FAILED_TEST_RE = re.compile(r"^(?:FAILED|ERROR)\s+(\S+)", re.MULTILINE)


def validate_mutations(
    mutations_path: Path,
    out_path: Path,
    *,
    cache_dir: Path,
    limit: int | None = None,
    timeout_s: int = 180,
    keep_only_validated: bool = False,
    stats_path: Path | None = None,
    rejected_path: Path | None = None,
) -> dict:
    cache_dir = cache_dir.resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)
    grouped: dict[str, list[MutatedPR]] = {}
    for raw in read_jsonl(mutations_path):
        record = MutatedPR.from_dict(raw)
        grouped.setdefault(record.candidate_id, []).append(record)

    kept: list[MutatedPR] = []
    rejected: list[MutatedPR] = []
    stats = {
        "candidates_considered": 0,
        "mutations_considered": 0,
        "mutations_validated": 0,
        "unmutated_failed": 0,
        "survived": 0,
        "errors": 0,
    }

    processed = 0
    for candidate_id, records in grouped.items():
        if limit is not None and processed >= limit:
            break
        stats["candidates_considered"] += 1
        LOGGER.info("Validating %s (%s mutations)", candidate_id, len(records))
        try:
            validated_records = _validate_candidate(
                records, cache_dir=cache_dir, timeout_s=timeout_s
            )
        except Exception as exc:  # noqa: BLE001
            LOGGER.exception("Validation failed for %s", candidate_id)
            validated_records = []
            for record in records:
                record.validation = ValidationResult(
                    status="error",
                    kept=False,
                    runner="venv",
                    python=sys.version.split()[0],
                    validated_at=_now(),
                    error=str(exc),
                )
                validated_records.append(record)

        for record in validated_records:
            stats["mutations_considered"] += 1
            status = record.validation.status if record.validation else "error"
            if record.validation and record.validation.kept:
                stats["mutations_validated"] += 1
                kept.append(record)
            else:
                if status == "unmutated_failed":
                    stats["unmutated_failed"] += 1
                elif status == "survived":
                    stats["survived"] += 1
                else:
                    stats["errors"] += 1
                rejected.append(record)
            processed += 1
            if limit is not None and processed >= limit:
                break

    output_records = kept if keep_only_validated else kept + rejected
    write_jsonl(out_path, [item.to_dict() for item in output_records])
    if rejected_path is not None:
        write_jsonl(rejected_path, [item.to_dict() for item in rejected])
    if stats_path is not None:
        write_json(stats_path, stats)
    return stats


def _validate_candidate(
    records: list[MutatedPR],
    *,
    cache_dir: Path,
    timeout_s: int,
) -> list[MutatedPR]:
    first = records[0]
    repo_dir = _ensure_checkout(first.repo, first.merge_sha, cache_dir)
    venv_dir = cache_dir / "venvs" / _slug(first.repo) / first.merge_sha[:12]
    python_bin = _ensure_venv(repo_dir, venv_dir, first.install_commands)

    baseline = _run_tests(repo_dir, python_bin, first.test_command, timeout_s)
    results: list[MutatedPR] = []
    if not baseline.passed:
        for record in records:
            record.validation = ValidationResult(
                status="unmutated_failed",
                kept=False,
                runner="venv",
                python=sys.version.split()[0],
                validated_at=_now(),
                unmutated=baseline,
                error="Unmutated merge commit did not pass the test suite",
            )
            results.append(record)
        return results

    for record in records:
        target = repo_dir / record.ground_truth.file
        original = target.read_text(encoding="utf-8")
        mutation = Mutation(
            operator=record.ground_truth.operator,
            line=record.ground_truth.start_line,
            original_text=record.ground_truth.original_text,
            mutated_text=record.ground_truth.mutated_text,
            description=record.ground_truth.description,
        )
        try:
            target.write_text(apply_mutation(original, mutation), encoding="utf-8")
            mutated_run = _run_tests(repo_dir, python_bin, first.test_command, timeout_s)
            record.mutated_diff = _git_diff(repo_dir, record.base_sha)
            kept = (not mutated_run.passed) and (not mutated_run.timed_out)
            record.validation = ValidationResult(
                status="validated" if kept else "survived",
                kept=kept,
                runner="venv",
                python=sys.version.split()[0],
                validated_at=_now(),
                unmutated=baseline,
                mutated=mutated_run,
            )
            record.reviewer_input = {
                "repo": record.repo,
                "pr_number": record.pr_number,
                "base_sha": record.base_sha,
                "merge_sha": record.merge_sha,
                "diff": record.mutated_diff,
                "changed_file": record.ground_truth.file,
            }
        except Exception as exc:  # noqa: BLE001
            record.validation = ValidationResult(
                status="error",
                kept=False,
                runner="venv",
                python=sys.version.split()[0],
                validated_at=_now(),
                unmutated=baseline,
                error=str(exc),
            )
        finally:
            target.write_text(original, encoding="utf-8")
            _git(repo_dir, ["checkout", "--", record.ground_truth.file])
        results.append(record)
    return results


def _ensure_checkout(repo: str, sha: str, cache_dir: Path) -> Path:
    repo_dir = (cache_dir / "repos" / _slug(repo)).resolve()
    if not (repo_dir / ".git").exists():
        if repo_dir.exists():
            shutil.rmtree(repo_dir)
        repo_dir.parent.mkdir(parents=True, exist_ok=True)
        _run(
            ["git", "clone", f"https://github.com/{repo}.git", str(repo_dir)],
            cwd=repo_dir.parent,
        )
    try:
        _git(repo_dir, ["fetch", "origin", sha])
    except RuntimeError:
        _git(repo_dir, ["fetch", "origin"])
    _git(repo_dir, ["checkout", "--force", sha])
    _git(repo_dir, ["clean", "-fdx"])
    return repo_dir


def _ensure_venv(repo_dir: Path, venv_dir: Path, install_commands: list[str]) -> Path:
    python_bin = venv_dir / "bin" / "python"
    stamp = venv_dir / ".reviewbench-installed"
    stamp_value = "\n".join(install_commands) + "\n"
    if python_bin.exists() and stamp.exists() and stamp.read_text(encoding="utf-8") == stamp_value:
        return python_bin
    if venv_dir.exists():
        shutil.rmtree(venv_dir)
    venv_dir.parent.mkdir(parents=True, exist_ok=True)
    _run([sys.executable, "-m", "venv", str(venv_dir)], cwd=repo_dir)
    env = os.environ.copy()
    env["VIRTUAL_ENV"] = str(venv_dir)
    env["PATH"] = f"{venv_dir / 'bin'}:{env.get('PATH', '')}"
    _run([str(python_bin), "-m", "pip", "install", "--upgrade", "pip"], cwd=repo_dir, env=env)
    for command in install_commands:
        _run(command, cwd=repo_dir, env=env, shell=True)
    stamp.write_text(stamp_value, encoding="utf-8")
    return python_bin


def _run_tests(
    repo_dir: Path, python_bin: Path, test_command: str, timeout_s: int
) -> TestRunResult:
    env = os.environ.copy()
    env["VIRTUAL_ENV"] = str(python_bin.parent.parent)
    env["PATH"] = f"{python_bin.parent}:{env.get('PATH', '')}"
    started = time.monotonic()
    try:
        completed = subprocess.run(
            test_command,
            cwd=repo_dir,
            env=env,
            shell=True,
            text=True,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
        duration = time.monotonic() - started
        output = (completed.stdout or "") + "\n" + (completed.stderr or "")
        return TestRunResult(
            passed=completed.returncode == 0,
            exit_code=completed.returncode,
            duration_s=round(duration, 3),
            failed_tests=FAILED_TEST_RE.findall(output)[:20],
            output_tail=output[-4000:],
        )
    except subprocess.TimeoutExpired as exc:
        duration = time.monotonic() - started
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        output = f"{stdout}\n{stderr}" if stdout or stderr else ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        return TestRunResult(
            passed=False,
            exit_code=None,
            duration_s=round(duration, 3),
            timed_out=True,
            output_tail=str(output)[-4000:],
        )


def _git_diff(repo_dir: Path, base_sha: str) -> str:
    completed = subprocess.run(
        ["git", "diff", base_sha],
        cwd=repo_dir,
        text=True,
        capture_output=True,
        check=False,
    )
    return completed.stdout


def _git(repo_dir: Path, args: list[str]) -> None:
    _run(["git", *args], cwd=repo_dir)


def _run(
    command: list[str] | str,
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    shell: bool = False,
) -> None:
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        shell=shell,
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"Command failed ({completed.returncode}): {command}\n"
            f"{completed.stdout}\n{completed.stderr}"
        )


def _slug(repo: str) -> str:
    return repo.replace("/", "__")


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()

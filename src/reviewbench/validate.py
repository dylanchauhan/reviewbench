"""Validate mutations by running the original repository test suite."""

from __future__ import annotations

import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from reviewbench.dataset import append_jsonl, read_jsonl, write_json, write_jsonl
from reviewbench.models import MutatedPR, TestRunResult, ValidationResult
from reviewbench.mutate import Mutation, apply_mutation

LOGGER = logging.getLogger(__name__)
FAILED_TEST_RE = re.compile(r"^(?:FAILED|ERROR)\s+(\S+)", re.MULTILINE)

DROP_REASONS = (
    "unmutated_failed",
    "survived",
    "timeout",
    "install_failed",
    "clone_failed",
    "error",
)


class ValidationFailure(RuntimeError):
    """A classified validation failure for one candidate or mutation."""

    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status


def validate_mutations(
    mutations_path: Path,
    out_path: Path,
    *,
    cache_dir: Path,
    limit: int | None = None,
    timeout_s: int = 180,
    install_timeout_s: int = 300,
    clone_timeout_s: int = 300,
    keep_only_validated: bool = False,
    stats_path: Path | None = None,
    rejected_path: Path | None = None,
    workers: int = 1,
    resume: bool = False,
    checkpoint_path: Path | None = None,
) -> dict:
    cache_dir = cache_dir.resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "pip").mkdir(parents=True, exist_ok=True)

    records = [MutatedPR.from_dict(raw) for raw in read_jsonl(mutations_path)]
    grouped: dict[str, list[MutatedPR]] = {}
    for record in records:
        grouped.setdefault(record.candidate_id, []).append(record)

    checkpoint = checkpoint_path or out_path.with_suffix(out_path.suffix + ".checkpoint.jsonl")
    completed = _load_checkpoint(checkpoint) if resume else {}
    if not resume and checkpoint.exists():
        checkpoint.unlink()

    pending_by_repo: dict[str, list[tuple[str, list[MutatedPR]]]] = {}
    processed = 0
    for candidate_id, group in grouped.items():
        remaining = [item for item in group if item.id not in completed]
        if not remaining:
            processed += len(group)
            continue
        if limit is not None and processed >= limit:
            break
        if limit is not None:
            room = max(0, limit - processed)
            remaining = remaining[:room]
        pending_by_repo.setdefault(remaining[0].repo, []).append((candidate_id, remaining))
        processed += len(remaining)
        if limit is not None and processed >= limit:
            break

    write_lock = threading.Lock()
    workers = max(1, workers)

    def _run_group(item: tuple[str, list[MutatedPR]]) -> list[MutatedPR]:
        candidate_id, group = item
        LOGGER.info("Validating %s (%s mutations)", candidate_id, len(group))
        try:
            return _validate_candidate(
                group,
                cache_dir=cache_dir,
                timeout_s=timeout_s,
                install_timeout_s=install_timeout_s,
                clone_timeout_s=clone_timeout_s,
            )
        except ValidationFailure as exc:
            LOGGER.warning("Validation %s for %s: %s", exc.status, candidate_id, exc)
            return [
                _mark_failure(record, status=exc.status, error=str(exc)) for record in group
            ]
        except Exception as exc:  # noqa: BLE001
            LOGGER.exception("Validation failed for %s", candidate_id)
            return [_mark_failure(record, status="error", error=str(exc)) for record in group]

    def _run_repo(repo_groups: list[tuple[str, list[MutatedPR]]]) -> list[MutatedPR]:
        # Keep one checkout per repo. Candidates in the same repository share a
        # working tree, so they must run sequentially even when repos overlap.
        finished_records: list[MutatedPR] = []
        for item in repo_groups:
            group_records = _run_group(item)
            for record in group_records:
                _checkpoint_record(checkpoint, record, write_lock)
            finished_records.extend(group_records)
        return finished_records

    finished: dict[str, MutatedPR] = dict(completed)
    repo_jobs = list(pending_by_repo.values())
    if workers == 1 or len(repo_jobs) <= 1:
        for repo_groups in repo_jobs:
            for record in _run_repo(repo_groups):
                finished[record.id] = record
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(repo_jobs))) as pool:
            futures = [pool.submit(_run_repo, repo_groups) for repo_groups in repo_jobs]
            for future in as_completed(futures):
                for record in future.result():
                    finished[record.id] = record

    ordered = [finished[record.id] for record in records if record.id in finished]
    stats = summarize_validation(ordered)
    kept = [item for item in ordered if item.validation and item.validation.kept]
    rejected = [item for item in ordered if not (item.validation and item.validation.kept)]
    output_records = kept if keep_only_validated else ordered
    write_jsonl(out_path, [item.to_dict() for item in output_records])
    if rejected_path is not None:
        write_jsonl(rejected_path, [item.to_dict() for item in rejected])
    if stats_path is not None:
        write_json(stats_path, stats)
    return stats


def summarize_validation(records: list[MutatedPR]) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "candidates_considered": 0,
        "mutations_considered": 0,
        "mutations_validated": 0,
        "unmutated_failed": 0,
        "survived": 0,
        "timeout": 0,
        "install_failed": 0,
        "clone_failed": 0,
        "errors": 0,
        "dropped": {reason: 0 for reason in DROP_REASONS},
        "repos": {},
        "operators": {},
    }
    candidates: set[str] = set()
    for record in records:
        stats["mutations_considered"] += 1
        candidates.add(record.candidate_id)
        status = record.validation.status if record.validation else "error"
        kept = bool(record.validation and record.validation.kept)
        repo_stats = stats["repos"].setdefault(
            record.repo,
            {
                "candidates": set(),
                "mutations": 0,
                "validated": 0,
                "survived": 0,
                "dropped": {reason: 0 for reason in DROP_REASONS},
            },
        )
        operator_stats = stats["operators"].setdefault(
            record.ground_truth.operator,
            {
                "mutations": 0,
                "validated": 0,
                "survived": 0,
                "dropped": {reason: 0 for reason in DROP_REASONS},
            },
        )
        repo_stats["candidates"].add(record.candidate_id)
        repo_stats["mutations"] += 1
        operator_stats["mutations"] += 1
        if kept:
            stats["mutations_validated"] += 1
            repo_stats["validated"] += 1
            operator_stats["validated"] += 1
            continue
        reason = status if status in DROP_REASONS else "error"
        stats["dropped"][reason] += 1
        repo_stats["dropped"][reason] += 1
        operator_stats["dropped"][reason] += 1
        if reason == "unmutated_failed":
            stats["unmutated_failed"] += 1
        elif reason == "survived":
            stats["survived"] += 1
            repo_stats["survived"] += 1
            operator_stats["survived"] += 1
        elif reason == "timeout":
            stats["timeout"] += 1
        elif reason == "install_failed":
            stats["install_failed"] += 1
        elif reason == "clone_failed":
            stats["clone_failed"] += 1
        else:
            stats["errors"] += 1

    stats["candidates_considered"] = len(candidates)
    for repo_stats in stats["repos"].values():
        repo_stats["candidates"] = len(repo_stats["candidates"])
        decided = repo_stats["validated"] + repo_stats["survived"]
        repo_stats["kill_rate"] = (
            round(repo_stats["validated"] / decided, 4) if decided else None
        )
    for operator_stats in stats["operators"].values():
        decided = operator_stats["validated"] + operator_stats["survived"]
        operator_stats["kill_rate"] = (
            round(operator_stats["validated"] / decided, 4) if decided else None
        )
    decided = stats["mutations_validated"] + stats["survived"]
    stats["kill_rate"] = round(stats["mutations_validated"] / decided, 4) if decided else None
    return stats


def compact_record(record: dict[str, Any], *, tail_chars: int = 1500) -> dict[str, Any]:
    """Shrink bulky test logs before committing a dataset snapshot."""
    validation = record.get("validation")
    if not isinstance(validation, dict):
        return record
    for key in ("unmutated", "mutated"):
        run = validation.get(key)
        if isinstance(run, dict) and isinstance(run.get("output_tail"), str):
            run["output_tail"] = run["output_tail"][-tail_chars:]
    return record


def _validate_candidate(
    records: list[MutatedPR],
    *,
    cache_dir: Path,
    timeout_s: int,
    install_timeout_s: int,
    clone_timeout_s: int,
) -> list[MutatedPR]:
    first = records[0]
    try:
        repo_dir = _ensure_checkout(
            first.repo, first.merge_sha, cache_dir, timeout_s=clone_timeout_s
        )
    except Exception as exc:  # noqa: BLE001
        raise ValidationFailure("clone_failed", str(exc)) from exc

    venv_dir = cache_dir / "venvs" / _slug(first.repo) / first.merge_sha[:12]
    try:
        python_bin = _ensure_venv(
            repo_dir,
            venv_dir,
            first.install_commands,
            cache_dir=cache_dir,
            timeout_s=install_timeout_s,
        )
    except Exception as exc:  # noqa: BLE001
        raise ValidationFailure("install_failed", str(exc)) from exc

    baseline = _run_tests(repo_dir, python_bin, first.test_command, timeout_s)
    results: list[MutatedPR] = []
    if baseline.timed_out:
        for record in records:
            record.validation = ValidationResult(
                status="timeout",
                kept=False,
                runner="venv",
                python=sys.version.split()[0],
                validated_at=_now(),
                unmutated=baseline,
                error="Unmutated merge commit timed out",
            )
            results.append(record)
        return results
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
            if mutated_run.timed_out:
                status = "timeout"
                kept = False
                error = "Mutated test run timed out"
            elif mutated_run.passed:
                status = "survived"
                kept = False
                error = None
            else:
                status = "validated"
                kept = True
                error = None
            record.validation = ValidationResult(
                status=status,
                kept=kept,
                runner="venv",
                python=sys.version.split()[0],
                validated_at=_now(),
                unmutated=baseline,
                mutated=mutated_run,
                error=error,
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
            if target.exists():
                target.write_text(original, encoding="utf-8")
            _git(repo_dir, ["checkout", "--", record.ground_truth.file])
            _git(repo_dir, ["clean", "-fd"])
        results.append(record)
    return results


def _ensure_checkout(repo: str, sha: str, cache_dir: Path, *, timeout_s: int) -> Path:
    repo_dir = (cache_dir / "repos" / _slug(repo)).resolve()
    lock_path = cache_dir / "locks" / f"{_slug(repo)}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = lock_path.open("a+", encoding="utf-8")
    try:
        _flock(lock_file)
        if not (repo_dir / ".git").exists():
            if repo_dir.exists():
                shutil.rmtree(repo_dir)
            repo_dir.parent.mkdir(parents=True, exist_ok=True)
            clone_url = _clone_url(repo, cache_dir)
            _run(
                ["git", "clone", clone_url, str(repo_dir)],
                cwd=repo_dir.parent,
                timeout_s=timeout_s,
            )
        try:
            _git(repo_dir, ["fetch", "origin", sha], timeout_s=timeout_s)
        except RuntimeError:
            _git(repo_dir, ["fetch", "origin"], timeout_s=timeout_s)
        _git(repo_dir, ["checkout", "--force", sha], timeout_s=timeout_s)
        _git(repo_dir, ["clean", "-fdx"], timeout_s=timeout_s)
        return repo_dir
    finally:
        _funlock(lock_file)
        lock_file.close()


def _ensure_venv(
    repo_dir: Path,
    venv_dir: Path,
    install_commands: list[str],
    *,
    cache_dir: Path,
    timeout_s: int,
) -> Path:
    python_bin = venv_dir / "bin" / "python"
    stamp = venv_dir / ".reviewbench-installed"
    stamp_value = "\n".join(install_commands) + "\n"
    lock_path = venv_dir.parent / f"{venv_dir.name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = lock_path.open("a+", encoding="utf-8")
    try:
        _flock(lock_file)
        if (
            python_bin.exists()
            and stamp.exists()
            and stamp.read_text(encoding="utf-8") == stamp_value
        ):
            return python_bin
        if venv_dir.exists():
            shutil.rmtree(venv_dir)
        venv_dir.parent.mkdir(parents=True, exist_ok=True)
        _run([sys.executable, "-m", "venv", str(venv_dir)], cwd=repo_dir, timeout_s=timeout_s)
        env = os.environ.copy()
        env["VIRTUAL_ENV"] = str(venv_dir)
        env["PATH"] = f"{venv_dir / 'bin'}:{env.get('PATH', '')}"
        env["PIP_CACHE_DIR"] = str(cache_dir / "pip")
        env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
        _run(
            [str(python_bin), "-m", "pip", "install", "--upgrade", "pip"],
            cwd=repo_dir,
            env=env,
            timeout_s=timeout_s,
        )
        for command in install_commands:
            _run(command, cwd=repo_dir, env=env, shell=True, timeout_s=timeout_s)
        stamp.write_text(stamp_value, encoding="utf-8")
        return python_bin
    finally:
        _funlock(lock_file)
        lock_file.close()


def _run_tests(
    repo_dir: Path, python_bin: Path, test_command: str, timeout_s: int
) -> TestRunResult:
    env = os.environ.copy()
    env["VIRTUAL_ENV"] = str(python_bin.parent.parent)
    env["PATH"] = f"{python_bin.parent}:{env.get('PATH', '')}"
    started = time.monotonic()
    process = subprocess.Popen(
        test_command,
        cwd=repo_dir,
        env=env,
        shell=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout_s)
        duration = time.monotonic() - started
        output = (stdout or "") + "\n" + (stderr or "")
        return TestRunResult(
            passed=process.returncode == 0,
            exit_code=process.returncode,
            duration_s=round(duration, 3),
            failed_tests=FAILED_TEST_RE.findall(output)[:20],
            output_tail=output[-4000:],
        )
    except subprocess.TimeoutExpired:
        _kill_process_group(process)
        stdout, stderr = process.communicate()
        duration = time.monotonic() - started
        output = f"{stdout or ''}\n{stderr or ''}"
        return TestRunResult(
            passed=False,
            exit_code=None,
            duration_s=round(duration, 3),
            timed_out=True,
            output_tail=output[-4000:],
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


def _git(repo_dir: Path, args: list[str], timeout_s: int | None = None) -> None:
    _run(["git", *args], cwd=repo_dir, timeout_s=timeout_s)


def _run(
    command: list[str] | str,
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    shell: bool = False,
    timeout_s: int | None = None,
) -> None:
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        shell=shell,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        _kill_process_group(process)
        process.communicate()
        raise RuntimeError(f"Command timed out after {timeout_s}s: {command}") from exc
    if process.returncode != 0:
        raise RuntimeError(
            f"Command failed ({process.returncode}): {command}\n{stdout}\n{stderr}"
        )


def _kill_process_group(process: subprocess.Popen[str]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        process.kill()


def _clone_url(repo: str, cache_dir: Path) -> str:
    local = cache_dir / "sources" / _slug(repo)
    if local.exists():
        return str(local)
    if Path(repo).exists():
        return repo
    return f"https://github.com/{repo}.git"


def _mark_failure(record: MutatedPR, *, status: str, error: str) -> MutatedPR:
    record.validation = ValidationResult(
        status=status,
        kept=False,
        runner="venv",
        python=sys.version.split()[0],
        validated_at=_now(),
        error=error,
    )
    return record


def _load_checkpoint(path: Path) -> dict[str, MutatedPR]:
    if not path.exists():
        return {}
    loaded: dict[str, MutatedPR] = {}
    for raw in read_jsonl(path):
        record = MutatedPR.from_dict(raw)
        loaded[record.id] = record
    return loaded


def _checkpoint_record(path: Path, record: MutatedPR, lock: threading.Lock) -> None:
    with lock:
        append_jsonl(path, record.to_dict())


def _flock(handle: Any) -> None:
    try:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except ImportError:
        return


def _funlock(handle: Any) -> None:
    try:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except ImportError:
        return


def _slug(repo: str) -> str:
    return repo.replace("/", "__")


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()

"""Run a reviewer over review cases with caching, rate limits, and cost tracking."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from reviewbench.dataset import append_jsonl, write_json
from reviewbench.review_models import ReviewCase, ReviewResult
from reviewbench.reviewers import Reviewer

LOGGER = logging.getLogger(__name__)


class RateLimiter:
    """Simple spacing limiter shared by worker threads."""

    def __init__(self, min_interval_s: float) -> None:
        self.min_interval_s = max(0.0, min_interval_s)
        self._lock = threading.Lock()
        self._next_ok = 0.0

    def wait(self) -> None:
        if self.min_interval_s <= 0:
            return
        with self._lock:
            now = time.monotonic()
            sleep_for = self._next_ok - now
            if sleep_for > 0:
                time.sleep(sleep_for)
                now = time.monotonic()
            self._next_ok = now + self.min_interval_s


class ReviewCache:
    """Disk cache keyed by reviewer identity and case diff."""

    def __init__(self, cache_dir: Path | None) -> None:
        self.cache_dir = cache_dir
        if cache_dir is not None:
            cache_dir.mkdir(parents=True, exist_ok=True)

    def get(self, reviewer_name: str, case: ReviewCase) -> ReviewResult | None:
        path = self._path(reviewer_name, case)
        if path is None or not path.exists():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        result = ReviewResult.from_dict(payload)
        result.cached = True
        return result

    def put(self, reviewer_name: str, case: ReviewCase, result: ReviewResult) -> None:
        path = self._path(reviewer_name, case)
        if path is None or result.error:
            return
        path.write_text(json.dumps(result.to_dict(), ensure_ascii=False) + "\n", encoding="utf-8")

    def _path(self, reviewer_name: str, case: ReviewCase) -> Path | None:
        if self.cache_dir is None:
            return None
        digest = hashlib.sha256(
            f"{reviewer_name}\n{case.case_id}\n{case.diff}".encode()
        ).hexdigest()
        return self.cache_dir / f"{digest}.json"


def run_reviewer(
    cases: list[ReviewCase],
    reviewer: Reviewer,
    *,
    out_path: Path,
    workers: int = 4,
    min_interval_s: float = 0.0,
    cache_dir: Path | None = None,
    stats_path: Path | None = None,
) -> dict[str, Any]:
    cache = ReviewCache(cache_dir)
    limiter = RateLimiter(min_interval_s)
    results: list[ReviewResult | None] = [None] * len(cases)
    bind_aliases = getattr(reviewer, "bind_aliases", None)
    if callable(bind_aliases):
        bind_aliases({case.public_id: case.case_id for case in cases})

    def _one(index: int, case: ReviewCase) -> tuple[int, ReviewResult]:
        cached = cache.get(reviewer.name, case)
        if cached is not None:
            cached.kind = case.kind
            cached.repo = case.repo
            cached.candidate_id = case.candidate_id
            return index, cached
        limiter.wait()
        result = reviewer.review(case.for_reviewer())
        result.case_id = case.case_id
        result.kind = case.kind
        result.repo = case.repo
        result.candidate_id = case.candidate_id
        cache.put(reviewer.name, case, result)
        return index, result

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("", encoding="utf-8")
    write_lock = threading.Lock()

    def _record(index: int, case: ReviewCase, result: ReviewResult) -> None:
        results[index] = result
        with write_lock:
            append_jsonl(out_path, result.to_dict())
        if result.error:
            LOGGER.error(
                "Review failed for %s (%s): %s",
                case.case_id,
                result.reviewer,
                result.error,
            )
        else:
            LOGGER.info("Reviewed %s (%s)", case.case_id, result.reviewer)

    worker_count = max(1, workers)
    if worker_count == 1:
        for index, case in enumerate(cases):
            _, result = _one(index, case)
            _record(index, case, result)
    else:
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = {
                pool.submit(_one, index, case): (index, case)
                for index, case in enumerate(cases)
            }
            for future in as_completed(futures):
                index, case = futures[future]
                _, result = future.result()
                _record(index, case, result)

    finished = [item for item in results if item is not None]
    stats = summarize_run(finished, reviewer.name)
    if stats_path is not None:
        write_json(stats_path, stats)
    return stats


def summarize_run(results: list[ReviewResult], reviewer_name: str) -> dict[str, Any]:
    prompt_tokens = 0
    completion_tokens = 0
    cost = 0.0
    cost_known = False
    errors = 0
    cached = 0
    comments = 0
    latencies: list[float] = []
    for result in results:
        comments += len(result.comments)
        latencies.append(float(result.latency_s or 0.0))
        if result.error:
            errors += 1
        if result.cached:
            cached += 1
        if result.usage:
            prompt_tokens += result.usage.prompt_tokens
            completion_tokens += result.usage.completion_tokens
            if result.usage.estimated_cost_usd is not None:
                cost += result.usage.estimated_cost_usd
                cost_known = True
    mean_latency = round(sum(latencies) / len(latencies), 4) if latencies else 0.0
    return {
        "reviewer": reviewer_name,
        "cases": len(results),
        "comments": comments,
        "errors": errors,
        "cached": cached,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "estimated_cost_usd": round(cost, 6) if cost_known else 0.0,
        "mean_latency_s": mean_latency,
    }

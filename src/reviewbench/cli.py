"""Command-line interface for ReviewBench week 1."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from reviewbench import SCHEMA_VERSION, __version__
from reviewbench.collect import collect_candidates
from reviewbench.dataset import read_jsonl, write_json
from reviewbench.inject import inject_mutations
from reviewbench.validate import validate_mutations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="reviewbench",
        description="Collect real PRs, inject test-validated bugs, and write a versioned dataset.",
    )
    parser.add_argument("--version", action="version", version=f"reviewbench {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    collect = sub.add_parser("collect", help="Collect candidate merged PRs from GitHub")
    collect.add_argument("--config", type=Path, default=Path("configs/sources.yaml"))
    collect.add_argument("--out", type=Path, default=Path("data/work/candidates.jsonl"))
    collect.add_argument("--stats", type=Path, default=Path("data/work/collect_stats.json"))
    collect.add_argument("--max-candidates", type=int, default=None)
    collect.add_argument("--repo", action="append", dest="repos")

    inject = sub.add_parser("inject", help="Inject mutations into collected candidate PRs")
    inject.add_argument("--candidates", type=Path, default=Path("data/work/candidates.jsonl"))
    inject.add_argument("--out", type=Path, default=Path("data/work/mutations.jsonl"))
    inject.add_argument("--stats", type=Path, default=Path("data/work/inject_stats.json"))
    inject.add_argument("--max-mutations-per-pr", type=int, default=8)
    inject.add_argument("--limit", type=int, default=None)

    validate = sub.add_parser("validate", help="Keep only mutations that the repo tests catch")
    validate.add_argument("--mutations", type=Path, default=Path("data/work/mutations.jsonl"))
    validate.add_argument("--out", type=Path, default=Path("data/work/validated.jsonl"))
    validate.add_argument("--rejected", type=Path, default=Path("data/work/rejected.jsonl"))
    validate.add_argument("--stats", type=Path, default=Path("data/work/validate_stats.json"))
    validate.add_argument("--cache-dir", type=Path, default=Path(".reviewbench-cache"))
    validate.add_argument("--limit", type=int, default=None)
    validate.add_argument("--timeout", type=int, default=180)
    validate.add_argument("--keep-only-validated", action="store_true")

    pipeline = sub.add_parser("pipeline", help="Run collect, inject, and validate")
    pipeline.add_argument("--config", type=Path, default=Path("configs/sources.yaml"))
    pipeline.add_argument("--out-dir", type=Path, default=Path("data/work"))
    pipeline.add_argument("--cache-dir", type=Path, default=Path(".reviewbench-cache"))
    pipeline.add_argument("--max-candidates", type=int, default=None)
    pipeline.add_argument("--max-mutations-per-pr", type=int, default=8)
    pipeline.add_argument("--validate-limit", type=int, default=None)
    pipeline.add_argument("--timeout", type=int, default=180)
    pipeline.add_argument("--repo", action="append", dest="repos")
    pipeline.add_argument("--smoke", action="store_true", help="Small end-to-end run")

    stats = sub.add_parser("stats", help="Summarize a JSONL dataset")
    stats.add_argument("path", type=Path)

    schema = sub.add_parser("schema", help="Print the dataset schema version")
    schema.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )

    if args.command == "collect":
        result = collect_candidates(
            args.config,
            args.out,
            max_candidates=args.max_candidates,
            repos=args.repos,
            stats_path=args.stats,
        )
        print(json.dumps(result, indent=2))
        return 0
    if args.command == "inject":
        result = inject_mutations(
            args.candidates,
            args.out,
            max_mutations_per_pr=args.max_mutations_per_pr,
            limit=args.limit,
            stats_path=args.stats,
        )
        print(json.dumps(result, indent=2))
        return 0
    if args.command == "validate":
        result = validate_mutations(
            args.mutations,
            args.out,
            cache_dir=args.cache_dir,
            limit=args.limit,
            timeout_s=args.timeout,
            keep_only_validated=args.keep_only_validated,
            stats_path=args.stats,
            rejected_path=args.rejected,
        )
        print(json.dumps(result, indent=2))
        return 0
    if args.command == "pipeline":
        return _run_pipeline(args)
    if args.command == "stats":
        print(json.dumps(_summarize(args.path), indent=2))
        return 0
    if args.command == "schema":
        payload = {
            "schema_version": SCHEMA_VERSION,
            "record_types": ["candidate_pr", "mutated_pr"],
        }
        print(json.dumps(payload, indent=2) if args.json else SCHEMA_VERSION)
        return 0
    return 1


def _run_pipeline(args: argparse.Namespace) -> int:
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    max_candidates = args.max_candidates
    validate_limit = args.validate_limit
    repos = args.repos
    if args.smoke:
        max_candidates = max_candidates or 6
        validate_limit = validate_limit or 12
        repos = repos or [
            "more-itertools/more-itertools",
            "pallets/click",
            "jd/tenacity",
        ]

    collect_stats = collect_candidates(
        args.config,
        out_dir / "candidates.jsonl",
        max_candidates=max_candidates,
        repos=repos,
        stats_path=out_dir / "collect_stats.json",
    )
    inject_stats = inject_mutations(
        out_dir / "candidates.jsonl",
        out_dir / "mutations.jsonl",
        max_mutations_per_pr=args.max_mutations_per_pr,
        stats_path=out_dir / "inject_stats.json",
    )
    validate_stats = validate_mutations(
        out_dir / "mutations.jsonl",
        out_dir / "validated.jsonl",
        cache_dir=args.cache_dir,
        limit=validate_limit,
        timeout_s=args.timeout,
        stats_path=out_dir / "validate_stats.json",
        rejected_path=out_dir / "rejected.jsonl",
    )
    summary = {
        "schema_version": SCHEMA_VERSION,
        "collect": collect_stats,
        "inject": inject_stats,
        "validate": validate_stats,
    }
    write_json(out_dir / "pipeline_stats.json", summary)
    print(json.dumps(summary, indent=2))
    return 0


def _summarize(path: Path) -> dict:
    records = list(read_jsonl(path))
    types: dict[str, int] = {}
    kept = 0
    for record in records:
        record_type = record.get("record_type", "unknown")
        types[record_type] = types.get(record_type, 0) + 1
        validation = record.get("validation") or {}
        if validation.get("kept"):
            kept += 1
    return {
        "path": str(path),
        "records": len(records),
        "record_types": types,
        "validated_kept": kept,
    }


if __name__ == "__main__":
    sys.exit(main())

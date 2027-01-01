"""Command-line interface for ReviewBench."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from reviewbench import SCHEMA_VERSION, __version__
from reviewbench.collect import collect_candidates
from reviewbench.dataset import read_jsonl, write_json
from reviewbench.harness import run_reviewer
from reviewbench.inject import inject_mutations
from reviewbench.leaderboard import write_leaderboard
from reviewbench.packets import export_review_packets
from reviewbench.review_cases import load_review_cases
from reviewbench.reviewers import ReviewerError, build_reviewer
from reviewbench.scoring import score_reviews
from reviewbench.validate import validate_mutations

GITHUB_REVIEWERS = {"github", "github-bot", "coderabbit", "copilot"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="reviewbench",
        description=(
            "Collect real PRs, inject test-validated bugs, run reviewers, and score results."
        ),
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
    validate.add_argument("--install-timeout", type=int, default=300)
    validate.add_argument("--clone-timeout", type=int, default=300)
    validate.add_argument("--workers", type=int, default=1)
    validate.add_argument("--resume", action="store_true")
    validate.add_argument("--checkpoint", type=Path, default=None)
    validate.add_argument("--keep-only-validated", action="store_true")

    pipeline = sub.add_parser("pipeline", help="Run collect, inject, and validate")
    pipeline.add_argument("--config", type=Path, default=Path("configs/sources.yaml"))
    pipeline.add_argument("--out-dir", type=Path, default=Path("data/work"))
    pipeline.add_argument("--cache-dir", type=Path, default=Path(".reviewbench-cache"))
    pipeline.add_argument("--max-candidates", type=int, default=None)
    pipeline.add_argument("--max-mutations-per-pr", type=int, default=8)
    pipeline.add_argument("--validate-limit", type=int, default=None)
    pipeline.add_argument("--timeout", type=int, default=180)
    pipeline.add_argument("--workers", type=int, default=1)
    pipeline.add_argument("--resume", action="store_true")
    pipeline.add_argument("--repo", action="append", dest="repos")
    pipeline.add_argument("--smoke", action="store_true", help="Small end-to-end run")

    review = sub.add_parser("review", help="Run a reviewer over mutated and clean PRs")
    _add_review_args(review)

    score = sub.add_parser("score", help="Match review comments to ground-truth bugs")
    _add_score_args(score)

    harness = sub.add_parser("harness", help="Run a reviewer and score the results")
    _add_review_args(harness)
    harness.add_argument("--out-dir", type=Path, default=Path("data/work/harness"))
    harness.add_argument("--tolerance", type=int, default=3)
    harness.add_argument("--judge", choices=["none", "keyword", "llm"], default="none")

    packets = sub.add_parser(
        "export-packets",
        help="Write blind review packets and the import JSONL schema",
    )
    packets.add_argument("--mutations", type=Path, default=Path("data/work/validated.jsonl"))
    packets.add_argument("--candidates", type=Path, default=Path("data/work/candidates.jsonl"))
    packets.add_argument("--out-dir", type=Path, default=Path("results/review_packets"))
    packets.add_argument("--include-clean", action=argparse.BooleanOptionalAction, default=True)
    packets.add_argument("--kept-only", action=argparse.BooleanOptionalAction, default=True)
    packets.add_argument("--limit", type=int, default=None)
    packets.add_argument("--sample", action="store_true")
    packets.add_argument(
        "--seed",
        type=int,
        default=20270101,
        help="Shuffle seed recorded in export_manifest.json",
    )
    packets.add_argument(
        "--isolate-siblings",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Also write batch_N.jsonl files with at most one packet per upstream PR",
    )

    leaderboard = sub.add_parser(
        "leaderboard",
        help="Compare scored result files as markdown and CSV",
    )
    leaderboard.add_argument("results", nargs="+", type=Path)
    leaderboard.add_argument("--out-dir", type=Path, default=Path("results/leaderboard"))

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
            install_timeout_s=args.install_timeout,
            clone_timeout_s=args.clone_timeout,
            keep_only_validated=args.keep_only_validated,
            stats_path=args.stats,
            rejected_path=args.rejected,
            workers=args.workers,
            resume=args.resume,
            checkpoint_path=args.checkpoint,
        )
        print(json.dumps(result, indent=2))
        return 0
    if args.command == "pipeline":
        return _run_pipeline(args)
    if args.command == "review":
        try:
            result = _run_review(args, out_path=args.out, stats_path=args.stats)
        except ReviewerError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps(result, indent=2))
        return 0
    if args.command == "score":
        try:
            result = _run_score(args)
        except ReviewerError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps(result, indent=2))
        return 0
    if args.command == "harness":
        return _run_harness(args)
    if args.command == "export-packets":
        _apply_sample_defaults(args)
        candidates = args.candidates if args.candidates.exists() else None
        result = export_review_packets(
            args.mutations,
            candidates_path=candidates,
            out_dir=args.out_dir,
            include_clean=args.include_clean,
            kept_only=args.kept_only,
            limit=args.limit,
            seed=args.seed,
            isolate_siblings=args.isolate_siblings,
        )
        print(json.dumps(result, indent=2))
        return 0
    if args.command == "leaderboard":
        result = write_leaderboard(args.results, out_dir=args.out_dir)
        print(json.dumps({k: v for k, v in result.items() if k != "rows"}, indent=2))
        print((args.out_dir / "leaderboard.md").read_text(encoding="utf-8"))
        return 1 if result.get("skipped") else 0
    if args.command == "stats":
        print(json.dumps(_summarize(args.path), indent=2))
        return 0
    if args.command == "schema":
        payload = {
            "schema_version": SCHEMA_VERSION,
            "record_types": [
                "candidate_pr",
                "mutated_pr",
                "review_result",
                "review_packet",
            ],
        }
        print(json.dumps(payload, indent=2) if args.json else SCHEMA_VERSION)
        return 0
    return 1


def _add_review_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--reviewer",
        default="fake",
        help="fake, silent, llm, import, github, coderabbit, or copilot",
    )
    parser.add_argument("--mutations", type=Path, default=Path("data/work/validated.jsonl"))
    parser.add_argument("--candidates", type=Path, default=Path("data/work/candidates.jsonl"))
    parser.add_argument("--out", type=Path, default=Path("data/work/reviews.jsonl"))
    parser.add_argument("--stats", type=Path, default=Path("data/work/review_stats.json"))
    parser.add_argument("--include-clean", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--kept-only", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--min-interval", type=float, default=0.0)
    parser.add_argument("--cache-dir", type=Path, default=Path(".reviewbench-cache/reviews"))
    parser.add_argument("--fake-mode", choices=["heuristic", "silent"], default="heuristic")
    parser.add_argument("--model", default=None)
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--import-path", type=Path, default=None)
    parser.add_argument("--bot-login", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--sample",
        action="store_true",
        help="Use the committed data/sample dataset and a fake reviewer by default",
    )


def _add_score_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reviews", type=Path, default=Path("data/work/reviews.jsonl"))
    parser.add_argument("--mutations", type=Path, default=Path("data/work/validated.jsonl"))
    parser.add_argument("--out-dir", type=Path, default=Path("data/work/scores"))
    parser.add_argument("--tolerance", type=int, default=3)
    parser.add_argument("--judge", choices=["none", "keyword", "llm"], default="none")
    parser.add_argument("--sample", action="store_true")


def _apply_sample_defaults(args: argparse.Namespace) -> None:
    if not getattr(args, "sample", False):
        return
    sample = Path("data/sample")
    if hasattr(args, "mutations"):
        args.mutations = sample / "mutations.jsonl"
    if hasattr(args, "candidates"):
        args.candidates = sample / "candidates.jsonl"
    command = getattr(args, "command", "")
    if command == "review":
        if args.out == Path("data/work/reviews.jsonl"):
            args.out = Path("results/sample/reviews.jsonl")
        if args.stats == Path("data/work/review_stats.json"):
            args.stats = Path("results/sample/review_stats.json")
    if command == "score":
        if args.reviews == Path("data/work/reviews.jsonl"):
            args.reviews = Path("results/sample/reviews.jsonl")
        if args.out_dir == Path("data/work/scores"):
            args.out_dir = Path("results/sample/scores")
    if command == "harness" and args.out_dir == Path("data/work/harness"):
        args.out_dir = Path("results/sample")
    if command == "export-packets" and args.out_dir == Path("results/review_packets"):
        args.out_dir = Path("results/review_packets/sample")


def _run_review(
    args: argparse.Namespace, *, out_path: Path, stats_path: Path
) -> dict:
    _apply_sample_defaults(args)
    cases = load_review_cases(
        args.mutations,
        candidates_path=args.candidates if args.candidates.exists() else None,
        include_clean=args.include_clean,
        kept_only=args.kept_only,
        limit=args.limit,
    )
    reviewer = build_reviewer(
        args.reviewer,
        fake_mode=args.fake_mode,
        model=args.model,
        base_url=args.base_url,
        import_path=args.import_path,
        bot_login=args.bot_login,
        dry_run=args.dry_run,
    )
    cache_dir = None if args.reviewer in {"import", "file", "json"} else args.cache_dir
    workers = args.workers
    if args.reviewer.strip().lower() in GITHUB_REVIEWERS and workers == 4:
        workers = 1
    return run_reviewer(
        cases,
        reviewer,
        out_path=out_path,
        workers=workers,
        min_interval_s=args.min_interval,
        cache_dir=cache_dir,
        stats_path=stats_path,
    )


def _run_score(args: argparse.Namespace) -> dict:
    _apply_sample_defaults(args)
    judge_fn = None
    if args.judge == "llm":
        from reviewbench.llm_judge import make_llm_judge

        judge_fn = make_llm_judge()
    return score_reviews(
        args.reviews,
        args.mutations,
        out_dir=args.out_dir,
        tolerance=args.tolerance,
        judge=args.judge,
        judge_fn=judge_fn,
    )


def _run_harness(args: argparse.Namespace) -> int:
    _apply_sample_defaults(args)
    out_dir: Path = args.out_dir
    try:
        review_stats = _run_review(
            args,
            out_path=out_dir / "reviews.jsonl",
            stats_path=out_dir / "review_stats.json",
        )
        score_args = argparse.Namespace(
            reviews=out_dir / "reviews.jsonl",
            mutations=args.mutations,
            out_dir=out_dir / "scores",
            tolerance=args.tolerance,
            judge=args.judge,
            sample=False,
            command="score",
        )
        if int(review_stats.get("errors") or 0) > 0:
            summary = {"review": review_stats, "score": None}
            write_json(out_dir / "harness_summary.json", summary)
            print(json.dumps(summary, indent=2))
            print(
                f"{review_stats['errors']} case(s) failed; refusing to score empty reviews. "
                f"See {out_dir / 'reviews.jsonl'}",
                file=sys.stderr,
            )
            return 1
        score_stats = _run_score(score_args)
    except ReviewerError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    summary = {"review": review_stats, "score": score_stats}
    write_json(out_dir / "harness_summary.json", summary)
    print(json.dumps(summary, indent=2))
    return 0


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
        workers=args.workers,
        resume=args.resume,
        checkpoint_path=out_dir / "validation_checkpoint.jsonl",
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

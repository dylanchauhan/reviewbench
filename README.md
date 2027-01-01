# ReviewBench

ReviewBench measures whether AI code reviewers and coding agents catch **real bugs**.
It starts from merged pull requests in public repositories, injects known bugs into
the lines those PRs actually changed, and keeps a mutation only when the project's
own tests fail on the mutated tree and pass on the original merge commit.

Ground truth comes from real PRs and real test results. Model opinions are never
used as labels.

This repository currently implements **week 1**: project scaffold, PR collection,
bug injection, and test-backed validation. Later weeks add the reviewer harness,
scoring, comparison runs, a daily rerun, and a leaderboard.

## Pipeline

```
GitHub merged PRs
        │
        ▼
   collect  →  data/work/candidates.jsonl
        │         small/medium Python diffs, tests present, CI green
        ▼
   inject   →  data/work/mutations.jsonl
        │         operators applied only to lines added in the PR diff
        ▼
   validate →  data/work/validated.jsonl
                  checkout merge SHA, run tests, keep mutations the tests catch
```

A later reviewer harness can feed `reviewer_input.diff` (the mutated PR as a
reviewer would see it) to multiple systems and match comments against
`ground_truth.file` plus `ground_truth.start_line` / `end_line`.

## Setup

Python 3.11+ is required. Validation also needs `git`, and Click's pager tests
need the `less` binary.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
export GITHUB_TOKEN=ghp_...   # public-repo read access is enough
```

## Commands

Collect candidate PRs:

```bash
reviewbench collect --config configs/sources.yaml --out data/work/candidates.jsonl
```

Inject mutations:

```bash
reviewbench inject --candidates data/work/candidates.jsonl --out data/work/mutations.jsonl
```

Validate mutations against each repository's test suite:

```bash
reviewbench validate \
  --mutations data/work/mutations.jsonl \
  --out data/work/validated.jsonl \
  --cache-dir .reviewbench-cache
```

Run the week-1 pipeline, including a small smoke subset:

```bash
reviewbench pipeline --smoke --out-dir data/work
```

Useful extras: `reviewbench schema`, `reviewbench stats data/sample/mutations.jsonl`.

## Starter repositories

The week-1 config targets pytest-based Python libraries with public PR history,
CI on merge, and test suites that can be re-run during validation:

| Repository | Why it is in the starter set |
| --- | --- |
| `more-itertools/more-itertools` | Small pure-Python API, fast tests, many compact PRs |
| `python-attrs/attrs` | Mature library with a strict, high-coverage suite |
| `pypa/packaging` | Packaging edge cases and careful unit tests |
| `pallets/click` | Widely used CLI toolkit with a thorough pytest suite |
| `jd/tenacity` | Small retry library; validation finishes quickly |
| `marshmallow-code/marshmallow` | Serialization rules that tests actually exercise |
| `pallets/flask` | Real application-framework PRs, still pytest-based |
| `pallets/werkzeug` | WSGI utilities with frequent small-to-medium PRs |

The collector scans recent merged PRs and keeps those that:

- change 4–400 lines, including at least 3 additions
- touch Python source in one language
- change at most 20 files
- have tests in the PR or in the repository
- show successful CI on the merge commit, or on the PR head if the merge commit has no checks

That config kept **104** candidates from **366** scanned PRs, which is the intended
50–100 working set for later reviewer runs.

## Dataset schema

Records are JSONL. Every object has `schema_version` (`1.0.0`) and `record_type`.
See [`data/schema/README.md`](data/schema/README.md).

### `candidate_pr`

`repo`, `pr_number`, `base_sha`, `head_sha`, `merge_sha`, `diff`, `changed_files`,
`test_command`, `install_commands`, `ci_status`, `ci_sha`, `ci_source`.

### `mutated_pr`

One injected bug per record:

- `original_diff`: the real PR
- `mutation_patch`: the injected change against the merge commit
- `mutated_diff`: base → mutated merge; this is the reviewer-facing diff
- `ground_truth`: `file`, `start_line`, `end_line`, `operator`, `description`,
  `original_text`, `mutated_text`
- `validation`: unmutated and mutated test results, plus `kept`
- `reviewer_input`: the payload a week-2 harness should send to reviewers

Mutation operators: `off_by_one`, `flip_comparison`, `flip_boolean`,
`wrong_variable`, `remove_null_check`, `swap_args`, `change_return`,
`drop_exception`. Operators run only on executable lines added by the PR, not on
comments or docstrings.

A mutation is kept only when:

1. the unmutated merge commit passes the repository tests
2. the mutated tree fails those tests

## Week-1 numbers

Collection and injection were run on the full starter config. Validation was
smoke-tested on 8 real PRs from four repositories.

| Step | Count |
| --- | ---: |
| Merged PRs scanned | 366 |
| Candidate PRs kept | 104 |
| Mutations generated | 294 |
| Smoke PRs validated | 8 |
| Smoke mutations considered | 18 |
| Mutations kept (tests caught the bug) | 15 |
| Mutations that survived the tests | 3 |
| Unmutated trees that failed baseline tests | 0 |

The committed sample is in [`data/sample/`](data/sample/):

- `candidates.jsonl`: the 8 smoke-test PRs
- `mutations.jsonl`: the 15 validated mutations
- `validation_results.jsonl`: all 18 smoke mutations, including the 3 survivors
- `week1_stats.json`: the counts above

## Development

```bash
ruff check src tests
pytest
```

GitHub Actions runs the same lint and test commands on Python 3.11 and 3.12.

## Week-2 next steps

- Build the reviewer harness that sends `reviewer_input.diff` to multiple systems
- Match reviewer comments to `ground_truth` locations and score catch vs false alarm
- Validate the remaining candidate mutations, not just the smoke subset
- Add a Docker runner for repositories whose tests need extra system packages

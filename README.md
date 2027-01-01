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

- Validate the remaining candidate mutations, not just the smoke subset
- Add a Docker runner for repositories whose tests need extra system packages
- Run the LLM baseline and imported reviews on the full validated set
- Publish a leaderboard from the score CSV

## Week-2 reviewer harness

The harness sends each case to a reviewer, then scores the comments against
the week-1 labels. Reviewers see the diff and PR metadata only. They do not
see `ground_truth`, `mutation_patch`, `reviewer_input.changed_file`, the
internal case id (which contains the mutation operator and line), or whether
the case is mutated or clean.

A case is either:

- **mutated**: a kept mutation. The diff is `reviewer_input.diff`.
- **clean**: the original unmutated PR. Any comment here is a false alarm.

### Reviewers

| Name | What it does | Credentials |
| --- | --- | --- |
| `fake` / `heuristic` | Comments on every added Python source line | none |
| `silent` | Emits no comments | none |
| `llm` | Prompts an OpenAI-compatible chat model and parses JSON comments | `REVIEWBENCH_LLM_API_KEY` or `OPENAI_API_KEY` or `XAI_API_KEY`. Optional: `REVIEWBENCH_LLM_BASE_URL`, `REVIEWBENCH_LLM_MODEL` |
| `import` | Scores reviews produced outside the harness | `--import-path` JSON or JSONL |
| `github` / `coderabbit` / `copilot` | Opens sandbox PRs and scrapes the bot | `GITHUB_TOKEN`, `REVIEWBENCH_SANDBOX_REPO`, `REVIEWBENCH_GITHUB_REVIEWER` |

xAI works through the same LLM adapter with
`REVIEWBENCH_LLM_BASE_URL=https://api.x.ai/v1`. GitHub bot setup is in
[`docs/github-reviewers.md`](docs/github-reviewers.md).

### Matching and metrics

A comment matches a bug when it names the same file and a new-file line within
`--tolerance` (default 3) of `ground_truth.start_line` / `end_line`. File-level
comments with no line do not match.

- **Recall**: fraction of mutated cases with at least one location match
- **Precision**: fraction of comments that location-match a bug
- **Clean false-alarm rate**: fraction of clean PRs that received any comment
- Breakdowns by operator and repository
- Wilson 95% confidence intervals

`--judge keyword` or `--judge llm` adds a second recall number that also asks
whether the comment describes the bug. Location-only scores stay in the report.

### Commands

No-key demo on the committed sample:

```bash
reviewbench harness --sample --reviewer fake
```

That writes `results/sample/`. A silent baseline:

```bash
reviewbench harness --sample --reviewer silent --out-dir results/sample-silent
```

Run and score separately:

```bash
reviewbench review --reviewer llm --mutations data/work/validated.jsonl \
  --candidates data/work/candidates.jsonl --out data/work/reviews.jsonl
reviewbench score --reviews data/work/reviews.jsonl \
  --mutations data/work/validated.jsonl --out-dir data/work/scores
```

Import reviews produced elsewhere:

```bash
reviewbench review --reviewer import --import-path path/to/reviews.jsonl --sample
reviewbench score --sample
```

The sample fake-heuristic run is committed under [`results/sample/`](results/sample/).
On the 15 kept sample mutations and 8 clean PRs it caught every injected bug
(recall 1.0) with precision 0.051 and a clean false-alarm rate of 1.0. That
reviewer is a plumbing check. A useful reviewer has to keep recall high without
commenting on every added line.

## Week-3 real reviewers, blind packets, and comparison tables

Week 3 runs reviewers that do not need an LLM API key: CodeRabbit on the
sandbox, and an external reviewer that reads unlabeled packets.

### CodeRabbit

CodeRabbit reviews a GitHub pull request, not a JSON blob. The adapter rebuilds
each sample case on
[`dylanchauhan/reviewbench-sandbox`](https://github.com/dylanchauhan/reviewbench-sandbox),
posts `@coderabbitai review`, waits for the COMMENTED review, and scrapes
inline comments. Details and the required token are in
[`docs/github-reviewers.md`](docs/github-reviewers.md).

This cloud environment can write to `reviewbench` and cannot write to the
sandbox. From the owner's Mac, with `gh` logged in:

```bash
./scripts/run_coderabbit_sample.sh
```

Copilot remains pending until the GitHub plan includes code review.

If a Mac run fails with `SSL: CERTIFICATE_VERIFY_FAILED` / `unable to get
local issuer certificate`, the python.org macOS build has no CA bundle.
Reinstall with `pip install -e ".[dev]"` so `certifi` is present, or:

```bash
export SSL_CERT_FILE=$(python -m certifi)
```

### Blind packets

```bash
reviewbench export-packets --sample
```

That writes shuffled packets under
[`results/review_packets/sample/`](results/review_packets/sample/), plus
isolated `batch_N.jsonl` files. Review each case in an independent context.
Do not give an external reviewer the full `packets.jsonl` file: sibling
packets from the same upstream PR can be diffed against each other.
`--seed` records the shuffle. `--isolate-siblings` is on by default.
Packets omit `merge_sha` and `pr_number`. Returned reviews are
JSONL keyed by `public_id`:

```json
{"case_id": "0123456789ab", "comments": [{"file": "pkg/mod.py", "line": 12, "message": "This index is off by one.", "severity": "warning"}]}
```

### Comparison table

```bash
reviewbench leaderboard results/sample results/sample-silent --out-dir results/leaderboard
```

The command writes markdown for the README and CSV for a later sheet. Columns
are reviewer, recall, precision, clean false-alarm rate, confidence intervals,
n, cost, and latency.

Sample comparison of the two no-key plumbing reviewers:

| Reviewer | Recall | Precision | Clean FAR | n | Cost (USD) | Latency (s) |
| --- | --- | --- | --- | --- | --- | --- |
| fake-heuristic | 1 [0.7961, 1] | 0.0511 [0.0396, 0.0658] | 1 [0.6756, 1] | 23 | 0 | 0.0004 |
| fake-silent | 0 [0, 0.2039] |  | 0 [0, 0.3244] | 23 | 0 | 0 |

The same table is committed under [`results/leaderboard/`](results/leaderboard/).


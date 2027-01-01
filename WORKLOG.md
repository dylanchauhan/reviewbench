# ReviewBench worklog

Plain-language notes for design decisions. Each entry is something the owner
should be able to explain in an interview.

## 2027-01-01 — Week 2: reviewer harness and scoring

Week 1 produced labeled bugs: a mutated PR diff plus the file and line of the
injected defect. Week 2 asks a different question: if we hand that diff to a
reviewer, does the reviewer point at the bug, and does it stay quiet on the
original PR?

### What I built

- A reviewer interface. Input is a case (repo, title, diff). Output is a list
  of comments with file, line, message, and optional severity.
- Four adapters:
  - a deterministic fake reviewer for tests and demos
  - a plain-LLM baseline that talks to any OpenAI-compatible chat API
  - a file importer so reviews from Grok Bot, a human, or an exported bot
    log can be scored later
  - a GitHub sandbox adapter for CodeRabbit / Copilot, with a dry-run and a
    clear error when credentials are missing
- Scoring that matches comments to ground-truth locations, then reports
  recall, precision, clean-PR false alarms, per-operator and per-repo
  breakdowns, and Wilson confidence intervals.
- A CLI (`review`, `score`, `harness`) with parallel workers, a response
  cache, rate limiting, and token/cost totals.

### Why these choices

**Hide the labels.** If the reviewer sees `wrong_variable-L3185` or
`changed_file`, the benchmark is cheating. The harness therefore builds a
`reviewer_payload` with an opaque `public_id` and never sends ground truth.

**Clean PRs are part of the score.** A reviewer that comments on every added
line will catch every injected bug and look perfect on recall. Running the
same reviewer on the original PR shows the false alarms. The sample
heuristic run is the teaching example: recall 1.0, precision about 0.05,
clean false-alarm rate 1.0.

**Location match first, language judge second.** Line matching is cheap,
deterministic, and easy to audit. Whether the comment actually describes
the bug is a separate, optional judge (`keyword` or `llm`) so a fuzzy
language model is never the only label.

**Wilson intervals, not just a percentage.** The sample has 15 bugs. A
recall of 1.0 on 15 cases is not the same claim as 1.0 on 300 cases. The
interval makes that visible.

**OpenAI-compatible LLM adapter.** One HTTP client covers OpenAI, xAI, and
other providers that speak `/chat/completions`. The API key comes from the
environment. CI never needs a key because tests use a fake HTTP opener.

**GitHub bots need a real PR.** Those products review GitHub, not a JSON
blob. The adapter reconstructs the case in a sandbox repo, waits, and
scrapes comments. That path needs a token with write access to a sandbox
the owner controls. Until those secrets exist, the adapter fails loudly
or runs as a dry-run.

### How to rerun the demo

```bash
reviewbench harness --sample --reviewer fake
```

No API key is required. The committed output is in `results/sample/`.

## 2027-01-01 — Hide week-1 reviewer_input labels from reviewers

Week-1 validation wrote `reviewer_input.changed_file`, which is the same path
as `ground_truth.file`. The harness already used only `reviewer_input.diff`,
but it still handed each adapter the internal `ReviewCase`, whose `case_id`
contains the operator and line and whose `kind` says whether a bug was
injected. Reviewers now receive `for_reviewer()`: an opaque `public_id`, no
kind, and no candidate id. A test walks every sample case and asserts those
labels are absent from what the adapter sees.

The mutation operators can also edit `def` headers and `->` annotations.
That lives in week-1 injection code, so it is tracked as a separate issue
rather than changed in this harness PR.

## 2027-01-01 — Skip function headers before full validation

A review of the week-1 sample found mutations on `def` headers, for example
`swap_args` rewriting `def partial_value(arg, given)` and `wrong_variable`
renaming `_has_tornado`. Those edits can still fail tests, so the old validator
kept them, but they are signature changes rather than the executable-body bugs
ReviewBench is supposed to inject.

The injector now refuses three kinds of lines:

- function and class headers, including multi-line signatures
- decorator lines
- annotation-only statements such as `count: int`

Eligibility uses the Python AST so a header that wraps across several lines is
blocked as a unit. `_is_mutable_line` still rejects a `def` / `class` line if
parsing fails. `flip_comparison` also ignores the `>` in `->`, so a return
annotation cannot be rewritten as `>=`.

This matters for the full validation run: the mutation set has to be regenerated
after the fix, otherwise the benchmark would keep scoring reviewers on signature
edits.

## 2027-01-01 — Full mutation validation

Week 1 already collected real merged PRs, injected bugs into the lines those PRs
changed, and smoke-tested validation on 8 PRs. The smoke run kept 15 of 18
mutations because the upstream tests failed on the mutated tree and passed on
the original merge commit. About 276 generated mutations were still unvalidated,
so the benchmark was not yet a complete dataset.

This change finishes that missing step.

### Why validation has to re-run the original tests

A mutation is only a useful review target if it is a real behavioral bug. The
keep rule is:

1. the unmutated merge commit passes the repository's own tests
2. the mutated tree fails those tests

If the original tree already fails, the result is unusable: we cannot tell
whether a later failure came from the injected bug. If the mutated tree still
passes, the tests did not catch the change, so a reviewer cannot be scored
against a test-backed label.

### Why the validator needed more than a sequential loop

The week-1 validator already cloned each repo, cached a virtualenv per merge
commit, and applied one mutation at a time. That was enough for 18 mutations.
A full run is hundreds of test suites, so four practical problems show up:

- **Time.** Repositories are independent, so validation can run several repos at
  once. Candidates from the *same* repo still share one checkout, so they stay
  sequential. That is the safe form of parallelism here.
- **Repeated installs.** Creating a virtualenv and installing a project is often
  slower than the tests. The validator still caches one environment per
  `(repo, merge SHA)` and now also shares a pip download cache.
- **Hung commands.** A clone, install, or test run can stall. Each of those
  steps now has a timeout, and a timeout is recorded as `timeout` rather than
  being mixed in with surviving mutants.
- **Interrupted runs.** A full validation can stop halfway. Each finished
  mutation is appended to a checkpoint file. `--resume` skips IDs that already
  have a result, so a restart does not redo completed work.

### Why drop reasons are stored separately

A rejected mutation is not always a surviving mutant. The stats now count:

- `unmutated_failed`: the original merge commit did not pass
- `survived`: the tests still passed after the mutation
- `timeout`: clone, install, or tests exceeded the time limit
- `install_failed`: the project environment could not be built
- `clone_failed`: the repository checkout failed
- `error`: anything else, such as a mutation that could not be applied

Kill rate is `kept / (kept + survived)`. Mutations dropped for environment
problems are left out of that ratio, because they never produced a clean
test verdict.

The first full run also showed that a green GitHub CI check is not the same as
"this checkout's tests pass in our virtualenv." Flask needed `asgiref`, Werkzeug
needed `ephemeral-port-reserve`, and some older Tenacity trees needed
`typeguard`. Those packages are now part of the install commands. A timeout
also has to kill the whole process group: `shell=True` starts a shell, and
killing only the shell can leave pytest running in the background.

### Dataset files

`data/work/` stays gitignored because it holds clones, virtualenvs, and scratch
runs. The committed snapshot lives under `data/v1/`: candidates, generated
mutations, kept bugs, every validation outcome, and the final counts. Large
pytest logs are trimmed in the committed copy so the repo stays reviewable; the
keep/drop decision itself is stored on every record.

## 2027-01-01 — Final validation counts

After the header fix and the missing test-dependency fix, every one of the 283
generated mutations has a recorded outcome:

- 217 kept
- 57 survived the tests
- 9 timed out
- 0 baseline, install, clone, or unexpected errors

The kill rate among mutations that produced a clean test verdict is
217 / (217 + 57) = 79.2%. That number is useful later: if a reviewer catches
far fewer than 79% of these bugs, the tests are currently a stronger detector
than that reviewer on this dataset.

Two collection details are worth remembering in an interview. First, GitHub CI
being green did not guarantee our virtualenv could run the tests; Flask,
Werkzeug, and some older Tenacity trees needed extra test packages. Second,
re-running week-1 injection produced 313 mutations rather than the published
294, probably because the original run lost some source files to transient
GitHub errors. The committed v1 set uses the re-run, header-safe 283 mutations.

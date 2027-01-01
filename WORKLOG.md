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

## 2027-01-01 — Week 3: CodeRabbit, blind packets, and a comparison table

Week 2 could score a fake reviewer and import a file of comments. Week 3
asks the next practical question: can we put real reviewers on the 23 sample
cases without an LLM API key, and can we compare them afterwards?

### What I built

- CodeRabbit adapter updates. Each case becomes a sandbox PR whose base is
  the original pre-change commit and whose head is the case diff. Branch
  names, titles, bodies, and commit messages come from the opaque
  `public_id` only. After CodeRabbit posts its free-plan "review skipped"
  comment, the adapter comments `@coderabbitai review`, polls until a
  review appears or the wait expires, scrapes inline `path`/`line`/`body`
  comments, records latency, and closes the PR. Clean cases use the same
  path.
- A Mac run script, `scripts/run_coderabbit_sample.sh`, that takes
  `GITHUB_TOKEN` from `gh auth token`.
- `reviewbench export-packets`, which writes one unlabeled JSONL packet per
  case plus the import schema an external reviewer must follow.
- `reviewbench leaderboard`, which turns several scored result directories
  into a markdown table and a CSV.

### Why these choices

**CodeRabbit needs a trigger.** A smoke test on sandbox PR #1 showed that
the free OSS plan skips the first automatic review. Waiting without posting
`@coderabbitai review` would look like a silent reviewer.

**The sandbox PR must look like an ordinary change.** If the title said
ReviewBench or the branch said mutation, CodeRabbit would be solving a
different task from the one a real author would file. The original source
tree still has to be pushed, because the bot reviews files, but the labels
stay off the PR.

**Inline comments only.** CodeRabbit also posts a walkthrough summary.
Scoring is location-based, so a summary with no file and line cannot match
a bug and would only inflate the comment count.

**Packets reuse `for_reviewer()`.** The same sanitizer that protects the
in-process adapters now writes the files an outside reviewer sees. The
import key is `public_id`, which the week-2 importer already maps back to
the internal case id at score time.

**Empty packet descriptions.** Week-1 collection stored titles and diffs,
not PR bodies. Inventing a description would add text the original
reviewer-facing payload never had.

**Leaderboard rows come from scored files, not from a live service.** Cost
and latency are joined from `review_stats.json` or `reviews.jsonl` so a
later Google Sheet can use the same CSV.

**This environment cannot push to the sandbox.** The Cursor GitHub token
can open issues and pull requests on `reviewbench`, and it cannot write
`reviewbench-sandbox`. The adapter is covered by mocked GitHub tests. The
live 23-case run is the Mac script above.

### How to rerun

```bash
reviewbench export-packets --sample
reviewbench harness --sample --reviewer silent --out-dir results/sample-silent
reviewbench leaderboard results/sample results/sample-silent --out-dir results/leaderboard
./scripts/run_coderabbit_sample.sh   # owner's Mac, gh logged in
```

## 2027-01-01 — Packet leaks found by a blind external reviewer

A blind reviewer scored the first packet export and got a perfect result
that we could not trust. The packets hid `ground_truth` and the
mutated/clean flag, but they still leaked the answer in three other ways.

### What leaked

**Order leaked the label.** `load_review_cases` appends every mutated case
and then the 8 clean controls. The exporter wrote that order unchanged, so
the last 8 packets were the clean PRs.

**Siblings leaked the mutation.** Several packets came from the same
upstream PR: same repo, same title, same PR number. A reviewer who saw the
whole file could diff two siblings and watch the injected lines appear.
That is what the external reviewer did.

**`merge_sha` leaked the answer key.** The real merged commit is the
unmutated PR. Anyone with the SHA and the repo name can fetch that tree
from GitHub and compare it with the packet diff.

### What I changed

- Shuffle packets with a recorded seed (`20270101` by default) and write
  the seed to `export_manifest.json`. The manifest is for the owner, not
  the reviewer.
- Add `--isolate-siblings`, which writes `batch_N.jsonl` files. Each batch
  holds at most one packet per upstream PR. `--sample` turns that on.
- Document that every case must be reviewed in an independent context.
  One packet per context is the safe default. A single batch file is also
  safe because it has no siblings.
- Drop `merge_sha` and `pr_number` from packets. `repo` + `pr_number` is a
  GitHub URL for the original PR.
- Keep `repo`, `title`, and `base_sha`. Those make the task look like a
  real review: which project, what the author claimed, and the pre-change
  tree. The tradeoff is that a determined reviewer can still search GitHub
  for the title. That is weaker than handing over the merge commit or two
  sibling diffs.

### CodeRabbit sandbox

The live sandbox path already opens one PR per case, so siblings never
share a review. Titles, bodies, branches, and commit messages are derived
from `public_id` only. They do not include the upstream repo, PR number,
or SHAs. I did not change that adapter while the owner's Mac run was in
progress. The clone still needs the original repo and `base_sha`
internally to rebuild the tree. Those values stay off the PR text
CodeRabbit sees.

### Interview takeaway

Hiding the answer key is not enough. Order, sibling structure, and public
commit SHAs can reintroduce the label. An eval packet has to be safe even
when a clever reviewer looks at the whole file and the public internet.

## 2027-01-01 — Silent CodeRabbit failure: branches pushed, no PRs opened

The first live Mac run logged `Reviewed` for 19 cases and pushed
`base-<public_id>` / `head-<public_id>` pairs, but the sandbox never got a
pull request. A later manual create with those same branch names worked, so
the token and the names were fine.

### What was actually wrong

The loud-failure change exposed the real error on the Mac:

`SSL: CERTIFICATE_VERIFY_FAILED ... unable to get local issuer certificate`

The run used python.org Python 3.14 on macOS, which does not ship a CA
bundle. Every GitHub API call failed TLS verification, including
`POST /pulls`. `git push` still succeeded, which is why the branches
appeared and no pull request was opened. A later manual `gh api` create
worked because `gh` has its own certificates.

I first guessed that GitHub had not made the new refs visible yet. That
guess was wrong. The wait/retry around PR creation is harmless and stays.
The swallowed exception was still a real bug: `review()` hid the SSL
error, the harness logged `INFO Reviewed ...`, and results were written
only at the end.

### What I changed

- After the push, wait until both branches are visible, then retry PR
  creation with backoff. If an open PR for those branches already exists,
  reuse it so a rerun is safe.
- Log each case failure at ERROR, append each result to `reviews.jsonl` as
  soon as it finishes, and make the harness exit non-zero without scoring
  when any case errored.
- Exclude a reviewer from the leaderboard if its run recorded errors.
- Make `scripts/run_coderabbit_sample.sh` run a `--limit 1` preflight and
  stop unless that case finishes without error.
- Make the GitHub client verify HTTPS with certifi by default, and have
  the sample script export `SSL_CERT_FILE` from certifi when it is unset.

### How to rerun from the Mac

```bash
git pull
pip install -e ".[dev]"
./scripts/run_coderabbit_sample.sh
```

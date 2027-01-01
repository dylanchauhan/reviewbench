# GitHub-integrated reviewers

CodeRabbit, Copilot code review, and similar products do not take a raw diff on
stdin. They review a GitHub pull request. ReviewBench therefore reconstructs
each case as a PR in a sandbox repository the owner controls, waits for the
bot, and scrapes comments through the GitHub API.

The public sandbox for this project is
[`dylanchauhan/reviewbench-sandbox`](https://github.com/dylanchauhan/reviewbench-sandbox).
The CodeRabbit GitHub App is installed there. A Copilot auto-review ruleset
exists, but Copilot review is pending until the owner's plan includes it.

## Required secrets

| Variable | Purpose |
| --- | --- |
| `GITHUB_TOKEN` | Token with **write** access to the sandbox. Public read is not enough, because the harness pushes branches, opens PRs, and posts the CodeRabbit trigger comment. On a Mac where `gh` is logged in as the sandbox owner, `gh auth token` is enough. |
| `REVIEWBENCH_SANDBOX_REPO` | `owner/name` of the sandbox. Default for the sample script: `dylanchauhan/reviewbench-sandbox`. |
| `REVIEWBENCH_GITHUB_REVIEWER` | Bot login to keep, for example `coderabbitai` or `copilot-pull-request-reviewer`. The CLI aliases `coderabbit` and `copilot` fill this in. |
| `REVIEWBENCH_GITHUB_WAIT_S` | Optional. Seconds to wait for the bot. Default `420` for CodeRabbit and `180` otherwise. |
| `REVIEWBENCH_GITHUB_POLL_S` | Optional. Seconds between polls. Default `10`. |
| `SSL_CERT_FILE` | Optional. CA bundle for GitHub HTTPS. Defaults to certifi. Needed on python.org macOS builds that ship without certificates. |

If the token or sandbox is missing, `reviewbench review --reviewer coderabbit`
exits with a message that names the missing variables. `--dry-run` prints the
plan and does not call GitHub.

A Cursor cloud agent token can write to `dylanchauhan/reviewbench` and cannot
write to the sandbox. Live CodeRabbit runs therefore happen from the owner's
machine:

```bash
./scripts/run_coderabbit_sample.sh
```

That script exports `GITHUB_TOKEN="$(gh auth token)"`, runs a one-case
preflight (`--limit 1`), and only then runs the 23 sample cases. It is safe
to rerun: branches are force-pushed and leftover open PRs are reused. If any
case errors, the harness exits non-zero and does not score empty reviews.

## CodeRabbit flow

CodeRabbit's free OSS plan posts a "review skipped" comment on a new PR and
only reviews after someone comments `@coderabbitai review`. The adapter:

1. Clone the original public repository into `.reviewbench-cache/github-reviewer`.
2. Check out `base_sha` (the PR's pre-change code) and create `base-<public_id>`.
3. Apply the case diff and create `head-<public_id>`. Mutated cases use
   `reviewer_input.diff`. Clean cases use the original PR diff. Both go through
   the same path.
4. Force-push both branches to the sandbox.
5. Open a pull request whose title, body, and branch names are derived only
   from the opaque `public_id`. The PR never says mutation, bug, clean, or
   ReviewBench.
6. Wait until CodeRabbit posts the skip comment, or until a short grace period
   expires, then comment `@coderabbitai review`.
7. Poll until CodeRabbit submits a review, or until the wait expires.
8. Scrape inline review comments (`path`, `line`, `body`) into the harness
   comment format. Summary walkthrough text is ignored because it has no line.
9. Record latency for the whole open-wait-scrape cycle.
10. Close the sandbox PR.

The reviewer never receives `ground_truth`, `mutation_patch`, the internal
`case_id`, or a mutated/clean flag.

## Limits

- The sandbox repo must allow the installed bot to review pull requests.
- Copilot code review availability depends on the GitHub plan and org settings.
- Force-pushing reconstructed history uploads the original repository objects
  to the sandbox. Use a dedicated repo, not `reviewbench` itself.
- This path is slower and more brittle than the plain-LLM adapter. Use it when
  the question is "does the GitHub bot catch the bug in its native UI?", not
  when you need a cheap baseline.
- GitHub bot runs default to one worker so sandbox PRs and CodeRabbit reviews
  stay sequential.

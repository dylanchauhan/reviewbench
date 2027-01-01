# GitHub-integrated reviewers

CodeRabbit, Copilot code review, and similar products do not take a raw diff on
stdin. They review a GitHub pull request. ReviewBench therefore reconstructs
each case as a PR in a sandbox repository the owner controls, waits for the
bot, and scrapes comments through the GitHub API.

## Required secrets

| Variable | Purpose |
| --- | --- |
| `GITHUB_TOKEN` | Token with `repo` access to the sandbox. Public read is not enough, because the harness pushes branches and opens PRs. |
| `REVIEWBENCH_SANDBOX_REPO` | `owner/name` of a repository used only for these eval PRs. Prefer a private repo. |
| `REVIEWBENCH_GITHUB_REVIEWER` | Bot login to keep, for example `coderabbitai` or `copilot-pull-request-reviewer`. The CLI aliases `coderabbit` and `copilot` fill this in. |
| `REVIEWBENCH_GITHUB_WAIT_S` | Optional. Seconds to wait for the bot. Default `180`. |

If the token or sandbox is missing, `reviewbench review --reviewer coderabbit`
exits with a message that names the missing variables. `--dry-run` prints the
plan and does not call GitHub.

## Live flow

1. Clone the original public repository into `.reviewbench-cache/github-reviewer`.
2. Check out `base_sha` and create a base branch.
3. Apply the case diff (`reviewer_input.diff` for mutated cases, the original
   PR diff for clean cases) and create a head branch.
4. Force-push both branches to the sandbox.
5. Open a pull request from head into base. The title uses an opaque
   `public_id`, not the mutation operator.
6. Poll review comments, reviews, and issue comments until the bot comments or
   the wait expires.
7. Keep only comments whose author matches the bot login or a known alias.
8. Close the sandbox PR.

The reviewer never receives `ground_truth`, `mutation_patch`, or the internal
`case_id` (that id contains the operator name).

## Limits

- The sandbox repo must allow the installed bot to review pull requests.
- Copilot code review availability depends on the GitHub plan and org settings.
- Force-pushing reconstructed history uploads the original repository objects
  to the sandbox. Use a dedicated repo, not `reviewbench` itself.
- This path is slower and more brittle than the plain-LLM adapter. Use it when
  the question is "does the GitHub bot catch the bug in its native UI?", not
  when you need a cheap baseline.

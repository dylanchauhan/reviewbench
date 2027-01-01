# ReviewBench dataset schema `1.0.0`

Records are JSON objects, one per line (JSONL). Every record includes
`schema_version` and `record_type`.

## `candidate_pr`

A merged pull request that passed collection filters.

Required fields: `id`, `repo`, `pr_number`, `base_sha`, `head_sha`, `merge_sha`,
`diff`, `changed_files`, `test_command`, `install_commands`, `ci_status`.

## `mutated_pr`

A candidate PR with one injected bug.

`ground_truth` is the label a later reviewer harness should match against:

- `file`, `start_line`, `end_line`
- `operator`, `description`
- `original_text`, `mutated_text`

`reviewer_input.diff` is the mutated PR diff (base → mutated merge) once
validation has run. Reviewers should never see `mutation_patch`.

`validation.kept` is true only when the unmutated merge commit passed the
repository tests and the mutated tree failed them.

`validation.status` is one of `validated`, `survived`, `timeout`,
`unmutated_failed`, `install_failed`, `clone_failed`, or `error`.

The committed full snapshot lives in [`data/v1/`](../v1/).

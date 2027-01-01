# Blind review packets

These 23 packets are what an external reviewer may see. Each JSONL
record has a `public_id`, the pull-request title, an empty description
(the week-1 collector did not store PR bodies), the diff, the repository
name, the language, and the pre-change `base_sha`.

The packets do not include ground truth, mutation operators, internal
case ids, whether a case is mutated or clean, the upstream PR number, or
`merge_sha`. Packet order is shuffled with a recorded seed.

This export also wrote 4 isolated batches (`batch_N.jsonl`). Each batch holds at most one packet per upstream pull request.

## Independent review

Review every case in an independent context. If one model or person sees
two packets from the same upstream PR, they can diff the siblings and
locate the injected change. Prefer one packet per context. A
`batch_N.jsonl` file is safe to open as a set because it contains at most
one sibling. Do not hand the reviewer `packets.jsonl` or
`export_manifest.json`.

## Context fields

- `merge_sha` is omitted. It is the real merged commit and would let a
  reviewer fetch the unmutated answer key.
- `pr_number` is omitted. Combined with `repo`, it is a direct GitHub URL
  for the upstream PR.
- `repo`, `title`, and `base_sha` stay. They make the review look like a
  real change: the project, the author's title, and the pre-change tree.
  The tradeoff is that a determined reviewer could still search GitHub
  for the title. Independent review and the missing merge SHA keep that
  from becoming a sibling diff or a direct answer-key fetch.

## Return format

Write one JSON object per line, using the packet `public_id` as `case_id`.
The exact schema is in [`import_schema.json`](import_schema.json).

```bash
reviewbench review --reviewer import --import-path path/to/reviews.jsonl --sample
reviewbench score --sample --reviews results/sample/reviews.jsonl
```

Score against the original dataset, not against these packets. The packets
are intentionally unlabeled.

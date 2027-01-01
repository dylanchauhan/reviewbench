# Blind review packets

These 23 packets are what an external reviewer may see. Each JSONL
record has a `public_id`, the pull-request title, an empty description
(the week-1 collector did not store PR bodies), the diff, and the same
repo/SHA context the harness already gives other adapters.

The packets do not include ground truth, mutation operators, internal
case ids, or whether a case is mutated or clean.

## Return format

Write one JSON object per line, using the packet `public_id` as `case_id`.
The exact schema is in [`import_schema.json`](import_schema.json).

```bash
reviewbench review --reviewer import --import-path path/to/reviews.jsonl --sample
reviewbench score --sample --reviews results/sample/reviews.jsonl
```

Score against the original dataset, not against these packets. The packets
are intentionally unlabeled.

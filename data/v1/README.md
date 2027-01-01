# ReviewBench dataset v1

This directory is the first full, test-validated snapshot.

A mutation is kept only when the unmutated merge commit passes the repository
tests and the mutated tree fails them.

## Files

- `candidates.jsonl`: 104 collected candidate PRs
- `mutations.jsonl`: 283 generated mutations after skipping function/class headers
- `validated.jsonl`: 217 mutations the upstream tests caught
- `rejected.jsonl`: 66 mutations dropped as survivors or timeouts
- `validation_results.jsonl`: every mutation with its validation outcome
- `stats.json`: collection, injection, header-fix, and validation counts

Pytest logs in the committed copy are trimmed. The keep/drop decision and failed
test names are unchanged.

## Regenerating

```bash
reviewbench collect --config configs/sources.yaml --out data/work/candidates.jsonl
reviewbench inject --candidates data/work/candidates.jsonl --out data/work/mutations.jsonl
reviewbench validate \
  --mutations data/work/mutations.jsonl \
  --out data/work/validation_results.jsonl \
  --rejected data/work/rejected.jsonl \
  --stats data/work/validate_stats.json \
  --cache-dir .reviewbench-cache \
  --workers 4 \
  --timeout 300 \
  --resume \
  --checkpoint data/work/validation_checkpoint.jsonl
```

`--resume` skips mutation IDs already present in the checkpoint file.

# Sample harness run

These files are a no-key demo of the week-2 harness on `data/sample/`.

The reviewer is `fake-heuristic`: it comments on every added Python source line.
That is enough to catch the injected bugs, which sit on added lines, and noisy
enough to show why precision and clean-PR false alarms matter.

Reproduce:

```bash
reviewbench harness --sample --reviewer fake
```

`reviews.jsonl` is the raw reviewer output. `scores/` holds case-level CSV/JSONL,
comment matches, `summary.json`, and a one-row `leaderboard.csv`.

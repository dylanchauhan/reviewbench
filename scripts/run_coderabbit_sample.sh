#!/usr/bin/env bash
# Run CodeRabbit on the committed sample from a machine whose `gh` login can
# write to the sandbox repository. No LLM API key is required.
# Safe to rerun: the adapter force-pushes the same public_id branches and
# reuses or recreates the matching sandbox PR.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if ! command -v gh >/dev/null 2>&1; then
  echo "gh is required so this script can read a GitHub token with: gh auth token" >&2
  exit 2
fi

export GITHUB_TOKEN="${GITHUB_TOKEN:-$(gh auth token)}"
export REVIEWBENCH_SANDBOX_REPO="${REVIEWBENCH_SANDBOX_REPO:-dylanchauhan/reviewbench-sandbox}"
if [[ -z "${SSL_CERT_FILE:-}" ]]; then
  if cert_file="$(python3 -c 'import certifi; print(certifi.where())' 2>/dev/null)"; then
    export SSL_CERT_FILE="$cert_file"
  fi
fi
export REVIEWBENCH_GITHUB_REVIEWER="${REVIEWBENCH_GITHUB_REVIEWER:-coderabbitai}"
export REVIEWBENCH_GITHUB_WAIT_S="${REVIEWBENCH_GITHUB_WAIT_S:-420}"

if [[ -z "${GITHUB_TOKEN}" ]]; then
  echo "GITHUB_TOKEN is empty. Log in with gh auth login, then rerun." >&2
  exit 2
fi

OUT_DIR="${1:-results/coderabbit-sample}"
PREFLIGHT_DIR="${OUT_DIR}-preflight"

echo "Preflight: opening one sandbox PR and waiting for CodeRabbit"
reviewbench harness \
  --sample \
  --reviewer coderabbit \
  --limit 1 \
  --workers 1 \
  --out-dir "$PREFLIGHT_DIR" \
  --cache-dir .reviewbench-cache/coderabbit

python3 - "$PREFLIGHT_DIR/reviews.jsonl" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
if not path.exists():
    raise SystemExit(f"preflight wrote no reviews file: {path}")
rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
if len(rows) != 1:
    raise SystemExit(f"preflight expected 1 review, found {len(rows)}")
row = rows[0]
if row.get("error"):
    raise SystemExit(f"preflight failed: {row['error']}")
print(
    "Preflight passed: CodeRabbit finished one case "
    f"with {len(row.get('comments') or [])} inline comment(s)"
)
PY

echo "Running all 23 sample cases"
reviewbench harness \
  --sample \
  --reviewer coderabbit \
  --workers 1 \
  --out-dir "$OUT_DIR" \
  --cache-dir .reviewbench-cache/coderabbit

reviewbench leaderboard \
  results/sample \
  "$OUT_DIR" \
  --out-dir results/leaderboard

echo "Wrote CodeRabbit scores under ${OUT_DIR} and a comparison table under results/leaderboard/"

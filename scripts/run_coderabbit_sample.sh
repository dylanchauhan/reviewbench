#!/usr/bin/env bash
# Run CodeRabbit on the committed sample from a machine whose `gh` login can
# write to the sandbox repository. No LLM API key is required.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if ! command -v gh >/dev/null 2>&1; then
  echo "gh is required so this script can read a GitHub token with: gh auth token" >&2
  exit 2
fi

export GITHUB_TOKEN="${GITHUB_TOKEN:-$(gh auth token)}"
export REVIEWBENCH_SANDBOX_REPO="${REVIEWBENCH_SANDBOX_REPO:-dylanchauhan/reviewbench-sandbox}"
export REVIEWBENCH_GITHUB_REVIEWER="${REVIEWBENCH_GITHUB_REVIEWER:-coderabbitai}"
export REVIEWBENCH_GITHUB_WAIT_S="${REVIEWBENCH_GITHUB_WAIT_S:-420}"

if [[ -z "${GITHUB_TOKEN}" ]]; then
  echo "GITHUB_TOKEN is empty. Log in with gh auth login, then rerun." >&2
  exit 2
fi

OUT_DIR="${1:-results/coderabbit-sample}"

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

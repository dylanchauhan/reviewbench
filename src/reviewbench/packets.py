"""Export blind review packets and the import schema for returned reviews."""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from reviewbench import SCHEMA_VERSION
from reviewbench.dataset import write_json, write_jsonl
from reviewbench.review_cases import load_review_cases
from reviewbench.review_models import ReviewCase

PACKET_RECORD_TYPE = "review_packet"
DEFAULT_PACKET_SEED = 20270101
PACKET_FIELDS = (
    "schema_version",
    "record_type",
    "public_id",
    "title",
    "description",
    "diff",
    "repo",
    "language",
    "base_sha",
)
OMITTED_PACKET_FIELDS = (
    "merge_sha",
    "pr_number",
)

IMPORT_SCHEMA: dict[str, Any] = {
    "schema_version": SCHEMA_VERSION,
    "format": "jsonl",
    "description": (
        "One JSON object per reviewed case. `case_id` must be the packet "
        "`public_id`. The import adapter also accepts `file`/`path` and "
        "`message`/`body` on each comment."
    ),
    "record": {
        "case_id": "12-character public_id from the packet",
        "comments": [
            {
                "file": "path.py",
                "line": 12,
                "message": "What is wrong on this line.",
                "severity": "warning",
            }
        ],
    },
    "example_jsonl": (
        '{"case_id": "0123456789ab", "comments": [{"file": "pkg/mod.py", '
        '"line": 12, "message": "This index is off by one.", "severity": "warning"}]}'
    ),
    "notes": [
        "Return an empty comments list when the diff looks correct.",
        "line is the new-file (right-hand) line number.",
        "Do not include ground truth, operator names, or mutated/clean labels.",
        "Review each packet in an independent context. Do not open sibling packets together.",
    ],
}


def packet_from_case(case: ReviewCase) -> dict[str, Any]:
    """Build the reviewer-visible packet. Labels and answer-key SHAs stay off."""
    visible = case.for_reviewer()
    payload = visible.reviewer_payload()
    return {
        "schema_version": SCHEMA_VERSION,
        "record_type": PACKET_RECORD_TYPE,
        "public_id": payload["public_id"],
        "title": payload["title"],
        "description": "",
        "diff": payload["diff"],
        "repo": payload["repo"],
        "language": payload["language"],
        "base_sha": payload["base_sha"],
    }


def export_review_packets(
    mutations_path: Path,
    *,
    candidates_path: Path | None,
    out_dir: Path,
    include_clean: bool = True,
    kept_only: bool = True,
    limit: int | None = None,
    seed: int = DEFAULT_PACKET_SEED,
    isolate_siblings: bool = False,
) -> dict[str, Any]:
    cases = load_review_cases(
        mutations_path,
        candidates_path=candidates_path,
        include_clean=include_clean,
        kept_only=kept_only,
        limit=limit,
    )
    shuffled = shuffle_cases(cases, seed=seed)
    packets = [packet_from_case(case) for case in shuffled]
    out_dir.mkdir(parents=True, exist_ok=True)
    _clear_previous_batches(out_dir)
    packets_path = out_dir / "packets.jsonl"
    schema_path = out_dir / "import_schema.json"
    readme_path = out_dir / "README.md"
    manifest_path = out_dir / "export_manifest.json"
    write_jsonl(packets_path, packets)
    write_json(schema_path, IMPORT_SCHEMA)

    batch_paths: list[str] = []
    batches: list[list[ReviewCase]] = []
    if isolate_siblings:
        batches = isolate_sibling_batches(shuffled)
        for index, batch in enumerate(batches):
            path = out_dir / f"batch_{index}.jsonl"
            write_jsonl(path, [packet_from_case(case) for case in batch])
            batch_paths.append(str(path))

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "seed": seed,
        "shuffled": True,
        "isolate_siblings": isolate_siblings,
        "cases": len(packets),
        "batches": len(batches),
        "packet_fields": list(PACKET_FIELDS),
        "omitted_fields": list(OMITTED_PACKET_FIELDS),
        "kept_context_fields": ["repo", "title", "base_sha", "language"],
        "review_protocol": (
            "Review each packet in an independent context. Do not give the "
            "reviewer packets.jsonl or this manifest when sibling isolation matters."
        ),
        "batch_public_ids": [[case.public_id for case in batch] for batch in batches],
    }
    write_json(manifest_path, manifest)
    readme_path.write_text(
        _readme_text(len(packets), isolate_siblings=isolate_siblings, batches=len(batches)),
        encoding="utf-8",
    )
    return {
        "cases": len(packets),
        "seed": seed,
        "isolate_siblings": isolate_siblings,
        "batches": len(batches),
        "packets_path": str(packets_path),
        "batch_paths": batch_paths,
        "import_schema_path": str(schema_path),
        "manifest_path": str(manifest_path),
        "readme_path": str(readme_path),
    }


def shuffle_cases(cases: list[ReviewCase], *, seed: int) -> list[ReviewCase]:
    ordered = list(cases)
    random.Random(seed).shuffle(ordered)
    return ordered


def isolate_sibling_batches(cases: list[ReviewCase]) -> list[list[ReviewCase]]:
    """Split cases so each batch has at most one packet per upstream PR."""
    batches: list[list[ReviewCase]] = []
    for case in cases:
        placed = False
        for batch in batches:
            if all(existing.candidate_id != case.candidate_id for existing in batch):
                batch.append(case)
                placed = True
                break
        if not placed:
            batches.append([case])
    return batches


def load_packets(path: Path) -> list[dict[str, Any]]:
    packets: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                packets.append(json.loads(line))
    return packets


def _clear_previous_batches(out_dir: Path) -> None:
    for path in out_dir.glob("batch_*.jsonl"):
        path.unlink()


def _readme_text(count: int, *, isolate_siblings: bool, batches: int) -> str:
    isolation = (
        f"This export also wrote {batches} isolated batches (`batch_N.jsonl`). "
        "Each batch holds at most one packet per upstream pull request."
        if isolate_siblings
        else (
            "This export did not isolate siblings. Re-run with "
            "`--isolate-siblings` before an external review."
        )
    )
    return f"""# Blind review packets

These {count} packets are what an external reviewer may see. Each JSONL
record has a `public_id`, the pull-request title, an empty description
(the week-1 collector did not store PR bodies), the diff, the repository
name, the language, and the pre-change `base_sha`.

The packets do not include ground truth, mutation operators, internal
case ids, whether a case is mutated or clean, the upstream PR number, or
`merge_sha`. Packet order is shuffled with a recorded seed.

{isolation}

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
"""

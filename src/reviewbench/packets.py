"""Export blind review packets and the import schema for returned reviews."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from reviewbench import SCHEMA_VERSION
from reviewbench.dataset import write_json, write_jsonl
from reviewbench.review_cases import load_review_cases
from reviewbench.review_models import ReviewCase

PACKET_RECORD_TYPE = "review_packet"
PACKET_FIELDS = (
    "schema_version",
    "record_type",
    "public_id",
    "title",
    "description",
    "diff",
    "repo",
    "pr_number",
    "language",
    "base_sha",
    "merge_sha",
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
    ],
}


def packet_from_case(case: ReviewCase) -> dict[str, Any]:
    """Build the reviewer-visible packet. Labels stay off this record."""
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
        "pr_number": payload["pr_number"],
        "language": payload["language"],
        "base_sha": payload["base_sha"],
        "merge_sha": payload["merge_sha"],
    }


def export_review_packets(
    mutations_path: Path,
    *,
    candidates_path: Path | None,
    out_dir: Path,
    include_clean: bool = True,
    kept_only: bool = True,
    limit: int | None = None,
) -> dict[str, Any]:
    cases = load_review_cases(
        mutations_path,
        candidates_path=candidates_path,
        include_clean=include_clean,
        kept_only=kept_only,
        limit=limit,
    )
    packets = [packet_from_case(case) for case in cases]
    out_dir.mkdir(parents=True, exist_ok=True)
    packets_path = out_dir / "packets.jsonl"
    schema_path = out_dir / "import_schema.json"
    readme_path = out_dir / "README.md"
    write_jsonl(packets_path, packets)
    write_json(schema_path, IMPORT_SCHEMA)
    readme_path.write_text(_readme_text(len(packets)), encoding="utf-8")
    return {
        "cases": len(packets),
        "packets_path": str(packets_path),
        "import_schema_path": str(schema_path),
        "readme_path": str(readme_path),
    }


def load_packets(path: Path) -> list[dict[str, Any]]:
    packets: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                packets.append(json.loads(line))
    return packets


def _readme_text(count: int) -> str:
    return f"""# Blind review packets

These {count} packets are what an external reviewer may see. Each JSONL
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
"""

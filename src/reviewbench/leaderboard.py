"""Build a comparison table from scored reviewer result files."""

from __future__ import annotations

import csv
import json
import logging
from pathlib import Path
from typing import Any

from reviewbench.dataset import read_jsonl

LOGGER = logging.getLogger(__name__)

TABLE_FIELDS = (
    "reviewer",
    "recall",
    "recall_ci95",
    "precision",
    "precision_ci95",
    "clean_false_alarm_rate",
    "clean_false_alarm_ci95",
    "n",
    "mutated_cases",
    "clean_cases",
    "cost_usd",
    "latency_s",
)


def write_leaderboard(inputs: list[Path], *, out_dir: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    skipped: list[str] = []
    for path in inputs:
        row = load_result_row(path)
        if int(row.get("errors") or 0) > 0:
            skipped.append(str(row.get("reviewer") or path))
            LOGGER.warning(
                "Excluding %s from the leaderboard because %s case(s) errored",
                row.get("reviewer") or path,
                row.get("errors"),
            )
            continue
        rows.append(row)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "leaderboard.csv"
    md_path = out_dir / "leaderboard.md"
    json_path = out_dir / "leaderboard.json"
    _write_csv(csv_path, rows)
    md_path.write_text(render_markdown(rows), encoding="utf-8")
    json_path.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    return {
        "reviewers": [row["reviewer"] for row in rows],
        "skipped": skipped,
        "csv": str(csv_path),
        "markdown": str(md_path),
        "json": str(json_path),
        "rows": rows,
    }


def load_result_row(path: Path) -> dict[str, Any]:
    summary, stats, reviews_path = _load_bundle(path)
    latencies = _latencies(reviews_path) if reviews_path is not None else []
    mutated = int(summary.get("mutated_cases") or 0)
    clean = int(summary.get("clean_cases") or 0)
    n = int(summary.get("cases") or (mutated + clean))
    cost = None
    if stats:
        cost = stats.get("estimated_cost_usd")
    latency = None
    if latencies:
        latency = round(sum(latencies) / len(latencies), 4)
    elif stats and stats.get("mean_latency_s") is not None:
        latency = stats.get("mean_latency_s")
    errors = 0
    if stats and stats.get("errors") is not None:
        errors = int(stats.get("errors") or 0)
    elif summary.get("errors") is not None:
        errors = int(summary.get("errors") or 0)
    return {
        "errors": errors,
        "reviewer": summary.get("reviewer") or (stats or {}).get("reviewer") or path.name,
        "recall": summary.get("recall"),
        "recall_ci95": summary.get("recall_ci95"),
        "precision": summary.get("precision"),
        "precision_ci95": summary.get("precision_ci95"),
        "clean_false_alarm_rate": summary.get("clean_false_alarm_rate"),
        "clean_false_alarm_ci95": summary.get("clean_false_alarm_ci95"),
        "n": n,
        "mutated_cases": mutated,
        "clean_cases": clean,
        "cost_usd": cost,
        "latency_s": latency,
        "source": str(path),
    }


def render_markdown(rows: list[dict[str, Any]]) -> str:
    headers = [
        "Reviewer",
        "Recall",
        "Precision",
        "Clean FAR",
        "n",
        "Cost (USD)",
        "Latency (s)",
    ]
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append(
            "| "
            + " | ".join(
                [
                    str(row.get("reviewer") or ""),
                    _metric(row.get("recall"), row.get("recall_ci95")),
                    _metric(row.get("precision"), row.get("precision_ci95")),
                    _metric(row.get("clean_false_alarm_rate"), row.get("clean_false_alarm_ci95")),
                    str(row.get("n") if row.get("n") is not None else ""),
                    _plain(row.get("cost_usd")),
                    _plain(row.get("latency_s")),
                ]
            )
            + " |"
        )
    lines.append("")
    return "\n".join(lines)


def _load_bundle(path: Path) -> tuple[dict[str, Any], dict[str, Any] | None, Path | None]:
    resolved = path
    if resolved.is_dir():
        for candidate in (
            resolved / "scores" / "summary.json",
            resolved / "summary.json",
            resolved / "harness_summary.json",
        ):
            if candidate.exists():
                resolved = candidate
                break
        else:
            raise FileNotFoundError(f"No summary.json under {path}")
    payload = json.loads(resolved.read_text(encoding="utf-8"))
    summary = payload.get("score") if isinstance(payload.get("score"), dict) else payload
    stats = payload.get("review") if isinstance(payload.get("review"), dict) else None
    search_roots = [resolved.parent, resolved.parent.parent]
    if stats is None:
        for root in search_roots:
            stats_path = root / "review_stats.json"
            if stats_path.exists():
                stats = json.loads(stats_path.read_text(encoding="utf-8"))
                break
            harness_path = root / "harness_summary.json"
            if harness_path.exists():
                harness = json.loads(harness_path.read_text(encoding="utf-8"))
                if isinstance(harness.get("review"), dict):
                    stats = harness["review"]
                    break
    reviews_path = None
    for root in search_roots:
        candidate = root / "reviews.jsonl"
        if candidate.exists():
            reviews_path = candidate
            break
    if not isinstance(summary, dict) or "recall" not in summary:
        raise ValueError(f"{path} is not a scored result file")
    return summary, stats, reviews_path


def _latencies(path: Path) -> list[float]:
    values: list[float] = []
    for raw in read_jsonl(path):
        if raw.get("latency_s") is None:
            continue
        values.append(float(raw["latency_s"]))
    return values


def _metric(value: Any, interval: Any) -> str:
    text = _plain(value)
    if isinstance(interval, list) and len(interval) == 2:
        return f"{text} [{_plain(interval[0])}, {_plain(interval[1])}]"
    return text


def _plain(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return str(value)


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(TABLE_FIELDS))
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _csv_value(row.get(key)) for key in TABLE_FIELDS})


def _csv_value(value: Any) -> Any:
    if isinstance(value, list):
        return json.dumps(value)
    if value is None:
        return ""
    return value

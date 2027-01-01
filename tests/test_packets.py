import json
from pathlib import Path

from reviewbench.cli import main
from reviewbench.dataset import read_jsonl
from reviewbench.models import CandidatePR, MutatedPR
from reviewbench.packets import (
    DEFAULT_PACKET_SEED,
    IMPORT_SCHEMA,
    PACKET_FIELDS,
    export_review_packets,
)
from reviewbench.review_cases import load_review_cases

SAMPLE = Path("data/sample")
FORBIDDEN_KEYS = {
    "ground_truth",
    "mutation_patch",
    "changed_file",
    "case_id",
    "kind",
    "operator",
    "start_line",
    "end_line",
    "bug_id",
    "original_text",
    "mutated_text",
    "candidate_id",
    "merge_sha",
    "pr_number",
}


def _sample_cases():
    return load_review_cases(
        SAMPLE / "mutations.jsonl",
        candidates_path=SAMPLE / "candidates.jsonl",
        include_clean=True,
    )


def test_sample_packets_hide_labels(tmp_path: Path) -> None:
    out_dir = tmp_path / "packets"
    result = export_review_packets(
        SAMPLE / "mutations.jsonl",
        candidates_path=SAMPLE / "candidates.jsonl",
        out_dir=out_dir,
        isolate_siblings=True,
    )
    assert result["cases"] == 23
    packets = list(read_jsonl(out_dir / "packets.jsonl"))
    assert len(packets) == 23
    cases = _sample_cases()
    cases_by_public = {case.public_id: case for case in cases}
    records = {
        MutatedPR.from_dict(raw).id: MutatedPR.from_dict(raw)
        for raw in read_jsonl(SAMPLE / "mutations.jsonl")
    }
    operators = {record.ground_truth.operator for record in records.values()}
    public_ids = {case.public_id for case in cases}
    internal_ids = {case.case_id for case in cases}
    kinds = {case.kind for case in cases}

    for packet in packets:
        case = cases_by_public[packet["public_id"]]
        assert set(packet) == set(PACKET_FIELDS)
        assert FORBIDDEN_KEYS.isdisjoint(packet)
        assert packet["record_type"] == "review_packet"
        assert packet["public_id"] in public_ids
        blob = json.dumps(packet)
        assert case.case_id not in blob
        for internal in internal_ids:
            assert internal not in blob
        for kind in kinds:
            assert f'"kind": "{kind}"' not in blob
            assert f'"kind":"{kind}"' not in blob
        if case.kind != "mutated":
            continue
        truth = records[case.case_id].ground_truth
        assert truth.bug_id not in blob
        assert truth.operator not in packet["public_id"]
        for operator in operators:
            assert operator not in packet["public_id"]

    schema = json.loads((out_dir / "import_schema.json").read_text(encoding="utf-8"))
    assert schema["format"] == "jsonl"
    assert "public_id" in schema["description"]
    assert schema["record"]["case_id"]
    example = json.loads(schema["example_jsonl"])
    assert "case_id" in example
    assert "comments" in example
    assert IMPORT_SCHEMA["format"] == "jsonl"


def test_packet_order_is_shuffled_with_recorded_seed(tmp_path: Path) -> None:
    cases = _sample_cases()
    original_ids = [case.public_id for case in cases]
    kinds = {case.public_id: case.kind for case in cases}
    out_dir = tmp_path / "packets"
    export_review_packets(
        SAMPLE / "mutations.jsonl",
        candidates_path=SAMPLE / "candidates.jsonl",
        out_dir=out_dir,
        seed=DEFAULT_PACKET_SEED,
    )
    packets = list(read_jsonl(out_dir / "packets.jsonl"))
    shuffled_ids = [packet["public_id"] for packet in packets]
    assert shuffled_ids != original_ids
    assert set(shuffled_ids) == set(original_ids)
    trailing = [kinds[public_id] for public_id in shuffled_ids[-8:]]
    assert trailing != ["clean"] * 8
    manifest = json.loads((out_dir / "export_manifest.json").read_text(encoding="utf-8"))
    assert manifest["seed"] == DEFAULT_PACKET_SEED
    assert manifest["shuffled"] is True

    again = tmp_path / "again"
    export_review_packets(
        SAMPLE / "mutations.jsonl",
        candidates_path=SAMPLE / "candidates.jsonl",
        out_dir=again,
        seed=DEFAULT_PACKET_SEED,
    )
    again_ids = [packet["public_id"] for packet in read_jsonl(again / "packets.jsonl")]
    assert again_ids == shuffled_ids


def test_isolate_siblings_puts_one_upstream_pr_in_each_batch(tmp_path: Path) -> None:
    cases = _sample_cases()
    candidate_by_public = {case.public_id: case.candidate_id for case in cases}
    out_dir = tmp_path / "packets"
    result = export_review_packets(
        SAMPLE / "mutations.jsonl",
        candidates_path=SAMPLE / "candidates.jsonl",
        out_dir=out_dir,
        isolate_siblings=True,
    )
    assert result["batches"] >= 2
    batch_files = sorted(out_dir.glob("batch_*.jsonl"))
    assert len(batch_files) == result["batches"]
    seen: set[str] = set()
    for path in batch_files:
        packets = list(read_jsonl(path))
        candidate_ids = [candidate_by_public[packet["public_id"]] for packet in packets]
        assert len(candidate_ids) == len(set(candidate_ids))
        for packet in packets:
            assert packet["public_id"] not in seen
            seen.add(packet["public_id"])
    assert seen == set(candidate_by_public)


def test_packets_omit_answer_key_merge_sha(tmp_path: Path) -> None:
    out_dir = tmp_path / "packets"
    export_review_packets(
        SAMPLE / "mutations.jsonl",
        candidates_path=SAMPLE / "candidates.jsonl",
        out_dir=out_dir,
        isolate_siblings=True,
    )
    merge_shas = {
        CandidatePR.from_dict(raw).merge_sha for raw in read_jsonl(SAMPLE / "candidates.jsonl")
    }
    merge_shas.update(
        MutatedPR.from_dict(raw).merge_sha for raw in read_jsonl(SAMPLE / "mutations.jsonl")
    )
    blobs = [
        (out_dir / "packets.jsonl").read_text(encoding="utf-8"),
        *[path.read_text(encoding="utf-8") for path in sorted(out_dir.glob("batch_*.jsonl"))],
    ]
    for blob in blobs:
        assert '"merge_sha"' not in blob
        assert '"pr_number"' not in blob
        for sha in merge_shas:
            assert sha not in blob
        for packet in (json.loads(line) for line in blob.splitlines() if line.strip()):
            assert "merge_sha" not in packet
            assert "pr_number" not in packet
            assert "repo" in packet
            assert "base_sha" in packet
            assert "title" in packet


def test_cli_export_packets_sample(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    out_dir = tmp_path / "sample-packets"
    code = main(["export-packets", "--sample", "--out-dir", str(out_dir)])
    assert code == 0
    assert (out_dir / "packets.jsonl").exists()
    assert (out_dir / "import_schema.json").exists()
    assert (out_dir / "export_manifest.json").exists()
    assert (out_dir / "README.md").exists()
    assert list(out_dir.glob("batch_*.jsonl"))

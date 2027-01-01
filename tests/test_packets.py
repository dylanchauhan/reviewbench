import json
from pathlib import Path

from reviewbench.cli import main
from reviewbench.dataset import read_jsonl
from reviewbench.models import MutatedPR
from reviewbench.packets import IMPORT_SCHEMA, PACKET_FIELDS, export_review_packets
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
}


def test_sample_packets_hide_labels(tmp_path: Path) -> None:
    out_dir = tmp_path / "packets"
    result = export_review_packets(
        SAMPLE / "mutations.jsonl",
        candidates_path=SAMPLE / "candidates.jsonl",
        out_dir=out_dir,
    )
    assert result["cases"] == 23
    packets = list(read_jsonl(out_dir / "packets.jsonl"))
    assert len(packets) == 23
    cases = load_review_cases(
        SAMPLE / "mutations.jsonl",
        candidates_path=SAMPLE / "candidates.jsonl",
        include_clean=True,
    )
    records = {
        MutatedPR.from_dict(raw).id: MutatedPR.from_dict(raw)
        for raw in read_jsonl(SAMPLE / "mutations.jsonl")
    }
    operators = {record.ground_truth.operator for record in records.values()}
    public_ids = {case.public_id for case in cases}
    internal_ids = {case.case_id for case in cases}
    kinds = {case.kind for case in cases}

    for packet, case in zip(packets, cases, strict=True):
        assert set(packet) == set(PACKET_FIELDS)
        assert FORBIDDEN_KEYS.isdisjoint(packet)
        assert packet["record_type"] == "review_packet"
        assert packet["public_id"] == case.public_id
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


def test_cli_export_packets_sample(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    out_dir = tmp_path / "sample-packets"
    code = main(["export-packets", "--sample", "--out-dir", str(out_dir)])
    assert code == 0
    assert (out_dir / "packets.jsonl").exists()
    assert (out_dir / "import_schema.json").exists()
    assert (out_dir / "README.md").exists()

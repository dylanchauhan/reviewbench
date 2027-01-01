import json
from pathlib import Path

from reviewbench.review_cases import load_review_cases

SAMPLE = Path("data/sample")


def test_sample_cases_include_mutated_and_clean() -> None:
    cases = load_review_cases(
        SAMPLE / "mutations.jsonl",
        candidates_path=SAMPLE / "candidates.jsonl",
        include_clean=True,
    )
    kinds = {case.kind for case in cases}
    assert kinds == {"mutated", "clean"}
    assert sum(1 for case in cases if case.kind == "mutated") == 15
    assert sum(1 for case in cases if case.kind == "clean") == 8


def test_reviewer_payload_hides_labels() -> None:
    from reviewbench.dataset import read_jsonl
    from reviewbench.models import MutatedPR

    records = {
        MutatedPR.from_dict(raw).id: MutatedPR.from_dict(raw)
        for raw in read_jsonl(SAMPLE / "mutations.jsonl")
    }
    cases = load_review_cases(
        SAMPLE / "mutations.jsonl",
        candidates_path=SAMPLE / "candidates.jsonl",
        include_clean=True,
    )
    leak_keys = {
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
    }
    operators = {record.ground_truth.operator for record in records.values()}
    for case in cases:
        visible = case.for_reviewer()
        payload = visible.reviewer_payload()
        blob = json_blob(payload) + json_blob(visible.__dict__)
        assert leak_keys.isdisjoint(payload)
        assert "changed_file" not in blob
        assert visible.kind == "review"
        assert visible.case_id == case.public_id
        assert visible.candidate_id == ""
        if case.kind != "mutated":
            continue
        record = records[case.case_id]
        truth = record.ground_truth
        assert record.reviewer_input.get("changed_file") == truth.file
        assert truth.operator not in blob
        assert truth.bug_id not in blob
        assert case.case_id not in blob
        assert f"L{truth.start_line}" not in visible.case_id
        for operator in operators:
            assert operator not in visible.case_id
            assert operator not in visible.kind


def json_blob(value: object) -> str:
    return json.dumps(value, default=str)

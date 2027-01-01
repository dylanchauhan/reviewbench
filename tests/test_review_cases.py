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
    cases = load_review_cases(
        SAMPLE / "mutations.jsonl",
        candidates_path=SAMPLE / "candidates.jsonl",
        include_clean=False,
        limit=1,
    )
    payload = cases[0].reviewer_payload()
    blob = str(payload)
    assert "ground_truth" not in payload
    assert "mutation_patch" not in payload
    assert "changed_file" not in payload
    assert "case_id" not in payload
    assert "wrong_variable" not in blob
    assert payload["public_id"]
    assert payload["diff"].startswith("diff --git")

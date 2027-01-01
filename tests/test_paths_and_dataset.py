from pathlib import Path

from reviewbench.dataset import read_jsonl, write_jsonl
from reviewbench.models import CandidatePR, ChangedFile
from reviewbench.paths import is_python_source_path, is_test_path


def test_path_classification() -> None:
    assert is_python_source_path("src/click/core.py")
    assert not is_python_source_path("tests/test_core.py")
    assert is_test_path("src/pkg/test_utils.py")
    assert is_test_path("conftest.py")


def test_jsonl_roundtrip(tmp_path: Path) -> None:
    candidate = CandidatePR(
        id="demo/repo#1",
        repo="demo/repo",
        pr_number=1,
        title="Fix clamp",
        html_url="https://example.test/1",
        author="dev",
        merged_at="2024-01-01T00:00:00Z",
        base_ref="main",
        base_sha="aaa",
        head_sha="bbb",
        merge_sha="ccc",
        language="python",
        additions=4,
        deletions=1,
        changed_files_count=1,
        changed_files=[
            ChangedFile(
                path="pkg/mod.py",
                status="modified",
                additions=4,
                deletions=1,
                language="python",
            )
        ],
        diff="diff --git a/pkg/mod.py b/pkg/mod.py\n",
        test_command="python -m pytest -q",
        install_commands=["python -m pip install -e ."],
        ci_status="success",
        ci_sha="ccc",
        ci_source="merge_sha",
    )
    path = tmp_path / "candidates.jsonl"
    write_jsonl(path, [candidate.to_dict()])
    loaded = CandidatePR.from_dict(next(read_jsonl(path)))
    assert loaded.id == "demo/repo#1"
    assert loaded.changed_files[0].path == "pkg/mod.py"
    assert loaded.schema_version == "1.0.0"
    assert loaded.record_type == "candidate_pr"

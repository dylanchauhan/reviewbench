import json
import subprocess
from pathlib import Path

from reviewbench.dataset import read_jsonl, write_jsonl
from reviewbench.validate import validate_mutations


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _make_demo_repo(tmp_path: Path) -> tuple[Path, str, str, Path]:
    repo = tmp_path / "demo"
    repo.mkdir()
    (repo / "calc.py").write_text(
        "def add(a, b):\n    return a + b\n\n\ndef unused():\n    return 1\n",
        encoding="utf-8",
    )
    (repo / "test_calc.py").write_text(
        "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    _git(repo, "init")
    _git(repo, "config", "user.email", "bench@example.test")
    _git(repo, "config", "user.name", "ReviewBench")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    (repo / "calc.py").write_text(
        "def add(a, b):\n    total = a + b\n    return total\n\n\ndef unused():\n    return 1\n",
        encoding="utf-8",
    )
    _git(repo, "add", "calc.py")
    _git(repo, "commit", "-m", "refactor add")
    merge_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    cache = tmp_path / "cache"
    cached_repo = cache / "repos" / "local__demo"
    cached_repo.parent.mkdir(parents=True)
    subprocess.run(["git", "clone", str(repo), str(cached_repo)], check=True, capture_output=True)
    return repo, base_sha, merge_sha, cache


def _mutation(
    *,
    mutation_id: str,
    base_sha: str,
    merge_sha: str,
    line: int,
    original_text: str,
    mutated_text: str,
    operator: str = "change_return",
    test_command: str = "python -m pytest -q",
    install_commands: list[str] | None = None,
) -> dict:
    return {
        "schema_version": "1.0.0",
        "record_type": "mutated_pr",
        "id": mutation_id,
        "candidate_id": "local/demo#1",
        "repo": "local/demo",
        "pr_number": 1,
        "base_sha": base_sha,
        "merge_sha": merge_sha,
        "language": "python",
        "original_diff": "",
        "mutation_patch": "",
        "ground_truth": {
            "bug_id": mutation_id,
            "file": "calc.py",
            "start_line": line,
            "end_line": line,
            "operator": operator,
            "description": f"Changed `{original_text.strip()}`",
            "original_text": original_text,
            "mutated_text": mutated_text,
        },
        "test_command": test_command,
        "install_commands": install_commands or ["python -m pip install pytest"],
    }


def test_validation_keeps_mutations_caught_by_tests(tmp_path: Path) -> None:
    _repo, base_sha, merge_sha, cache = _make_demo_repo(tmp_path)
    mutation = _mutation(
        mutation_id="local/demo#1/change_return-L3",
        base_sha=base_sha,
        merge_sha=merge_sha,
        line=3,
        original_text="    return total",
        mutated_text="    return None",
    )
    mutations_path = tmp_path / "mutations.jsonl"
    write_jsonl(mutations_path, [mutation])

    out_path = tmp_path / "validated.jsonl"
    stats = validate_mutations(
        mutations_path,
        out_path,
        cache_dir=cache,
        timeout_s=60,
        keep_only_validated=True,
    )
    assert stats["mutations_validated"] == 1
    assert stats["operators"]["change_return"]["kill_rate"] == 1.0
    record = next(read_jsonl(out_path))
    assert record["validation"]["kept"] is True
    assert record["validation"]["unmutated"]["passed"] is True
    assert record["validation"]["mutated"]["passed"] is False
    assert "return None" in record["mutated_diff"]
    json.dumps(record)


def test_validation_marks_surviving_mutations(tmp_path: Path) -> None:
    _repo, base_sha, merge_sha, cache = _make_demo_repo(tmp_path)
    mutation = _mutation(
        mutation_id="local/demo#1/change_return-L7",
        base_sha=base_sha,
        merge_sha=merge_sha,
        line=7,
        original_text="    return 1",
        mutated_text="    return 2",
    )
    mutations_path = tmp_path / "mutations.jsonl"
    write_jsonl(mutations_path, [mutation])
    out_path = tmp_path / "results.jsonl"
    stats = validate_mutations(
        mutations_path,
        out_path,
        cache_dir=cache,
        timeout_s=60,
    )
    assert stats["survived"] == 1
    assert stats["mutations_validated"] == 0
    assert stats["dropped"]["survived"] == 1
    record = next(read_jsonl(out_path))
    assert record["validation"]["status"] == "survived"
    assert record["validation"]["kept"] is False


def test_validation_records_install_failure(tmp_path: Path) -> None:
    _repo, base_sha, merge_sha, cache = _make_demo_repo(tmp_path)
    mutation = _mutation(
        mutation_id="local/demo#1/change_return-L3",
        base_sha=base_sha,
        merge_sha=merge_sha,
        line=3,
        original_text="    return total",
        mutated_text="    return None",
        install_commands=["python -c 'raise SystemExit(1)'"],
    )
    mutations_path = tmp_path / "mutations.jsonl"
    write_jsonl(mutations_path, [mutation])
    out_path = tmp_path / "results.jsonl"
    stats = validate_mutations(
        mutations_path,
        out_path,
        cache_dir=cache,
        timeout_s=60,
        install_timeout_s=30,
    )
    assert stats["install_failed"] == 1
    assert stats["dropped"]["install_failed"] == 1
    record = next(read_jsonl(out_path))
    assert record["validation"]["status"] == "install_failed"


def test_validation_records_timeout(tmp_path: Path) -> None:
    _repo, base_sha, merge_sha, cache = _make_demo_repo(tmp_path)
    mutation = _mutation(
        mutation_id="local/demo#1/change_return-L3",
        base_sha=base_sha,
        merge_sha=merge_sha,
        line=3,
        original_text="    return total",
        mutated_text="    return None",
        test_command="python -c 'import time; time.sleep(5)'",
    )
    mutations_path = tmp_path / "mutations.jsonl"
    write_jsonl(mutations_path, [mutation])
    out_path = tmp_path / "results.jsonl"
    stats = validate_mutations(
        mutations_path,
        out_path,
        cache_dir=cache,
        timeout_s=1,
    )
    assert stats["timeout"] == 1
    assert stats["dropped"]["timeout"] == 1
    record = next(read_jsonl(out_path))
    assert record["validation"]["status"] == "timeout"


def test_validation_resume_skips_checkpointed_mutations(tmp_path: Path) -> None:
    _repo, base_sha, merge_sha, cache = _make_demo_repo(tmp_path)
    mutation = _mutation(
        mutation_id="local/demo#1/change_return-L3",
        base_sha=base_sha,
        merge_sha=merge_sha,
        line=3,
        original_text="    return total",
        mutated_text="    return None",
    )
    mutations_path = tmp_path / "mutations.jsonl"
    write_jsonl(mutations_path, [mutation])
    out_path = tmp_path / "validated.jsonl"
    checkpoint = tmp_path / "checkpoint.jsonl"
    first = validate_mutations(
        mutations_path,
        out_path,
        cache_dir=cache,
        timeout_s=60,
        resume=False,
        checkpoint_path=checkpoint,
    )
    assert first["mutations_validated"] == 1
    assert checkpoint.exists()

    # If resume works, validation must not need the checkout again.
    cached_repo = cache / "repos" / "local__demo"
    subprocess.run(["rm", "-rf", str(cached_repo)], check=True)
    second = validate_mutations(
        mutations_path,
        out_path,
        cache_dir=cache,
        timeout_s=60,
        resume=True,
        checkpoint_path=checkpoint,
        keep_only_validated=True,
    )
    assert second["mutations_validated"] == 1
    record = next(read_jsonl(out_path))
    assert record["validation"]["kept"] is True

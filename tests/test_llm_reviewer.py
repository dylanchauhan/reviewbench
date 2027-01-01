import json

from reviewbench.llm_reviewer import LLMReviewer, parse_review_comments
from reviewbench.review_models import ReviewCase
from reviewbench.reviewers import ReviewerError, build_reviewer

CASE = ReviewCase(
    case_id="demo/repo#1/wrong_variable-L11",
    kind="mutated",
    repo="demo/repo",
    pr_number=1,
    title="Fix clamp",
    diff="diff --git a/pkg/mod.py b/pkg/mod.py\n",
    base_sha="aaa",
    merge_sha="bbb",
    candidate_id="demo/repo#1",
)


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_parse_review_comments_from_fenced_json() -> None:
    text = '```json\n{"comments": [{"file": "pkg/mod.py", "line": 4, "message": "bug"}]}\n```'
    comments = parse_review_comments(text)
    assert comments[0].file == "pkg/mod.py"
    assert comments[0].line == 4


def test_llm_reviewer_parses_chat_completion() -> None:
    def opener(request, timeout=90):  # noqa: ANN001
        body = json.loads(request.data.decode("utf-8"))
        prompt = body["messages"][1]["content"]
        assert body["model"] == "gpt-4o-mini"
        assert "ground_truth" not in prompt
        assert "changed_file" not in prompt
        assert "wrong_variable" not in prompt
        assert "mutation_patch" not in prompt
        assert CASE.case_id not in prompt
        assert "mutated" not in prompt
        return _FakeResponse(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "comments": [
                                        {
                                            "file": "pkg/mod.py",
                                            "line": 11,
                                            "message": "y looks wrong",
                                            "severity": "warning",
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
            }
        )

    reviewer = LLMReviewer(
        api_key="test-key",
        base_url="https://example.test/v1",
        model="gpt-4o-mini",
        opener=opener,
    )
    result = reviewer.review(CASE.for_reviewer())
    assert result.error is None
    assert result.comments[0].line == 11
    assert result.usage is not None
    assert result.usage.total_tokens == 18
    assert result.usage.estimated_cost_usd is not None


def test_llm_reviewer_requires_api_key(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.delenv("REVIEWBENCH_LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    try:
        build_reviewer("llm")
    except ReviewerError as exc:
        assert "API key" in str(exc)
    else:
        raise AssertionError("expected ReviewerError")

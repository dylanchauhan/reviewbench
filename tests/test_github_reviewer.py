from reviewbench.github_reviewer import GitHubBotReviewer, scrape_bot_comments
from reviewbench.review_models import ReviewCase
from reviewbench.reviewers import ReviewerError, build_reviewer

CASE = ReviewCase(
    case_id="demo/repo#1/bug",
    kind="mutated",
    repo="demo/repo",
    pr_number=1,
    title="Fix clamp",
    diff="diff --git a/pkg/mod.py b/pkg/mod.py\n",
    base_sha="aaa",
    merge_sha="bbb",
    candidate_id="demo/repo#1",
)


class FakeGitHub:
    def list_review_comments(self, repo: str, number: int) -> list[dict]:
        return [
            {
                "user": {"login": "coderabbitai"},
                "path": "pkg/mod.py",
                "line": 11,
                "body": "This assignment looks wrong.",
            },
            {
                "user": {"login": "someone-else"},
                "path": "pkg/mod.py",
                "line": 12,
                "body": "ignore me",
            },
        ]

    def list_reviews(self, repo: str, number: int) -> list[dict]:
        return []


def test_missing_credentials_raise(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("REVIEWBENCH_SANDBOX_REPO", raising=False)
    monkeypatch.delenv("REVIEWBENCH_GITHUB_REVIEWER", raising=False)
    try:
        build_reviewer("coderabbit")
    except ReviewerError as exc:
        message = str(exc)
        assert "GITHUB_TOKEN" in message
        assert "REVIEWBENCH_SANDBOX_REPO" in message
    else:
        raise AssertionError("expected ReviewerError")


def test_dry_run_does_not_need_network(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("REVIEWBENCH_SANDBOX_REPO", raising=False)
    reviewer = GitHubBotReviewer.from_env(bot_login="coderabbitai", dry_run=True)
    result = reviewer.review(CASE)
    assert result.comments == []
    assert result.error is not None
    assert "dry-run" in result.error


def test_scrape_keeps_only_bot_comments() -> None:
    comments = scrape_bot_comments(FakeGitHub(), "owner/sandbox", 3, "coderabbitai")  # type: ignore[arg-type]
    assert len(comments) == 1
    assert comments[0].file == "pkg/mod.py"
    assert comments[0].line == 11

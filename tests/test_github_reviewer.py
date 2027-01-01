from pathlib import Path

from reviewbench.github_reviewer import (
    CODERABBIT_TRIGGER,
    GitHubBotReviewer,
    sandbox_pr_metadata,
    scrape_bot_comments,
    scrape_inline_bot_comments,
)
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


class FakeCodeRabbitGitHub:
    def __init__(self) -> None:
        self.created: dict | None = None
        self.posted: list[str] = []
        self.closed: list[int] = []
        self.triggered = False

    def create_pull(self, repo: str, *, title: str, head: str, base: str, body: str) -> dict:
        self.created = {
            "repo": repo,
            "title": title,
            "head": head,
            "base": base,
            "body": body,
            "number": 7,
        }
        return {"number": 7}

    def find_open_pull(self, repo: str, *, head: str, base: str) -> dict | None:
        return None

    def create_issue_comment(self, repo: str, number: int, body: str) -> dict:
        self.posted.append(body)
        if body.strip() == CODERABBIT_TRIGGER:
            self.triggered = True
        return {"id": 1, "body": body}

    def list_issue_comments(self, repo: str, number: int) -> list[dict]:
        comments = [
            {
                "user": {"login": "coderabbitai[bot]"},
                "body": "Review skipped: automatic reviews are disabled.",
            }
        ]
        if self.triggered:
            comments.append({"user": {"login": "owner"}, "body": CODERABBIT_TRIGGER})
        return comments

    def list_reviews(self, repo: str, number: int) -> list[dict]:
        if not self.triggered:
            return []
        return [
            {
                "user": {"login": "coderabbitai[bot]"},
                "state": "COMMENTED",
                "body": "Actionable comments posted: 1",
            }
        ]

    def list_review_comments(self, repo: str, number: int) -> list[dict]:
        if not self.triggered:
            return []
        return [
            {
                "user": {"login": "coderabbitai[bot]"},
                "path": "pkg/mod.py",
                "line": 11,
                "original_line": 11,
                "body": "This index is off by one.",
            },
            {
                "user": {"login": "someone-else"},
                "path": "pkg/mod.py",
                "line": 12,
                "body": "ignore me",
            },
        ]

    def close_pull(self, repo: str, number: int) -> dict:
        self.closed.append(number)
        return {"number": number, "state": "closed"}

    def ref_exists(self, repo: str, branch: str) -> bool:
        return True


class TimeoutCodeRabbitGitHub(FakeCodeRabbitGitHub):
    def list_reviews(self, repo: str, number: int) -> list[dict]:
        return []

    def list_review_comments(self, repo: str, number: int) -> list[dict]:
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
    assert CODERABBIT_TRIGGER in result.error


def test_scrape_keeps_only_bot_comments() -> None:
    comments = scrape_bot_comments(FakeGitHub(), "owner/sandbox", 3, "coderabbitai")  # type: ignore[arg-type]
    assert len(comments) == 1
    assert comments[0].file == "pkg/mod.py"
    assert comments[0].line == 11


def test_sandbox_pr_metadata_is_neutral() -> None:
    meta = sandbox_pr_metadata(CASE.public_id)
    blob = " ".join(meta.values()).lower()
    for word in ("mutation", "mutated", "bug", "clean", "reviewbench"):
        assert word not in blob
    assert CASE.public_id in meta["title"]
    assert meta["base_branch"].startswith("base-")
    assert meta["head_branch"].startswith("head-")
    public = " ".join(meta.values())
    assert CASE.repo not in public
    assert f"#{CASE.pr_number}" not in public
    assert "github.com" not in public.lower()
    assert "pull/" not in public.lower()


def test_coderabbit_posts_trigger_and_scrapes_inline_comments() -> None:
    client = FakeCodeRabbitGitHub()
    prepared: list[dict] = []

    def fake_prepare(case, **kwargs):  # noqa: ANN001
        prepared.append({"public_id": case.public_id, **kwargs})

    clock = {"now": 0.0}

    def monotonic() -> float:
        return clock["now"]

    def sleep(seconds: float) -> None:
        clock["now"] += max(seconds, 0.1)

    reviewer = GitHubBotReviewer(
        client=client,  # type: ignore[arg-type]
        sandbox_repo="owner/sandbox",
        bot_login="coderabbitai",
        cache_dir=Path("/tmp/unused"),
        wait_s=30,
        poll_s=1,
        sleep=sleep,
        monotonic=monotonic,
        prepare_branches=fake_prepare,
    )
    visible = CASE.for_reviewer()
    result = reviewer.review(visible)
    assert result.error is None
    assert result.latency_s >= 0
    assert client.posted == [CODERABBIT_TRIGGER]
    assert client.closed == [7]
    assert client.created is not None
    public_blob = " ".join(
        str(client.created[key]) for key in ("title", "head", "base", "body")
    ).lower()
    for word in ("mutation", "mutated", "bug", "clean", "reviewbench"):
        assert word not in public_blob
    assert visible.public_id in client.created["title"]
    assert prepared[0]["base_branch"] == f"base-{visible.public_id}"
    comments = result.comments
    assert len(comments) == 1
    assert comments[0].file == "pkg/mod.py"
    assert comments[0].line == 11
    assert "off by one" in comments[0].message


def test_coderabbit_timeout_is_an_error() -> None:
    client = TimeoutCodeRabbitGitHub()
    clock = {"now": 0.0}

    reviewer = GitHubBotReviewer(
        client=client,  # type: ignore[arg-type]
        sandbox_repo="owner/sandbox",
        bot_login="coderabbitai",
        cache_dir=Path("/tmp/unused"),
        wait_s=2,
        poll_s=1,
        sleep=lambda seconds: clock.__setitem__("now", clock["now"] + max(seconds, 0.1)),
        monotonic=lambda: clock["now"],
        prepare_branches=lambda *args, **kwargs: None,
    )
    result = reviewer.review(CASE.for_reviewer())
    assert result.comments == []
    assert result.error is not None
    assert "Timed out" in result.error
    assert client.posted == [CODERABBIT_TRIGGER]
    assert client.closed == [7]


def test_inline_scrape_uses_original_line_when_needed() -> None:
    class Once:
        def list_review_comments(self, repo: str, number: int) -> list[dict]:
            return [
                {
                    "user": {"login": "coderabbitai[bot]"},
                    "path": "pkg/mod.py",
                    "line": None,
                    "original_line": 19,
                    "body": "stale line",
                }
            ]

    comments = scrape_inline_bot_comments(Once(), "owner/sandbox", 1, "coderabbitai")  # type: ignore[arg-type]
    assert comments[0].line == 19


class FlakyCreatePullGitHub(FakeCodeRabbitGitHub):
    def __init__(self, *, fail_times: int) -> None:
        super().__init__()
        self.fail_times = fail_times
        self.create_calls = 0

    def create_pull(self, repo: str, *, title: str, head: str, base: str, body: str) -> dict:
        from reviewbench.github_client import GitHubError

        self.create_calls += 1
        if self.create_calls <= self.fail_times:
            raise GitHubError("GitHub API 422 for pulls: head branch not visible yet")
        return super().create_pull(repo, title=title, head=head, base=base, body=body)


def _live_reviewer(client: FakeCodeRabbitGitHub) -> GitHubBotReviewer:
    clock = {"now": 0.0}
    return GitHubBotReviewer(
        client=client,  # type: ignore[arg-type]
        sandbox_repo="owner/sandbox",
        bot_login="coderabbitai",
        cache_dir=Path("/tmp/unused"),
        wait_s=30,
        poll_s=1,
        sleep=lambda seconds: clock.__setitem__("now", clock["now"] + max(seconds, 0.1)),
        monotonic=lambda: clock["now"],
        prepare_branches=lambda *args, **kwargs: None,
    )


def test_create_pull_retries_after_transient_failure() -> None:
    client = FlakyCreatePullGitHub(fail_times=1)
    result = _live_reviewer(client).review(CASE.for_reviewer())
    assert result.error is None
    assert client.created is not None
    assert client.create_calls >= 2
    assert client.closed == [7]


def test_create_pull_failure_is_recorded_as_error() -> None:
    client = FlakyCreatePullGitHub(fail_times=99)
    result = _live_reviewer(client).review(CASE.for_reviewer())
    assert result.comments == []
    assert result.error is not None
    assert "Could not open sandbox PR" in result.error
    assert client.created is None
    assert client.closed == []


def test_missing_remote_branch_is_an_error() -> None:
    client = FakeCodeRabbitGitHub()
    client.ref_exists = lambda repo, branch: False  # type: ignore[method-assign]
    result = _live_reviewer(client).review(CASE.for_reviewer())
    assert result.error is not None
    assert "not visible" in result.error
    assert client.created is None

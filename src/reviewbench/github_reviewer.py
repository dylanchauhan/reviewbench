"""GitHub-integrated reviewers such as CodeRabbit and Copilot code review.

The live path reconstructs each case as a pull request in a sandbox repository
the owner controls, waits for the bot, and scrapes review comments through the
GitHub API. When credentials or the sandbox are missing, construction fails
with a message that names the required environment variables.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from pathlib import Path

from reviewbench.github_client import GitHubClient, GitHubError
from reviewbench.review_models import ReviewCase, ReviewComment, ReviewResult
from reviewbench.reviewers import ReviewerError

LOGGER = logging.getLogger(__name__)

REQUIRED_ENV = (
    "GITHUB_TOKEN",
    "REVIEWBENCH_SANDBOX_REPO",
)

BOT_ALIASES = {
    "coderabbit": ("coderabbitai", "coderabbitai[bot]"),
    "copilot": (
        "copilot-pull-request-reviewer",
        "copilot",
        "github-copilot[bot]",
        "copilot-swe-agent[bot]",
    ),
}


class GitHubBotReviewer:
    """Open a sandbox PR for each case and collect the bot's review comments."""

    def __init__(
        self,
        *,
        client: GitHubClient | None,
        sandbox_repo: str,
        bot_login: str,
        cache_dir: Path,
        wait_s: int = 180,
        poll_s: int = 10,
        dry_run: bool = False,
        token: str = "",
    ) -> None:
        self.client = client
        self.sandbox_repo = sandbox_repo
        self.bot_login = bot_login
        self.cache_dir = cache_dir
        self.wait_s = wait_s
        self.poll_s = poll_s
        self.dry_run = dry_run
        self.token = token
        self.name = f"github:{bot_login}"

    @classmethod
    def from_env(
        cls,
        *,
        bot_login: str | None = None,
        dry_run: bool = False,
        cache_dir: Path | None = None,
    ) -> GitHubBotReviewer:
        token = os.environ.get("GITHUB_TOKEN", "")
        sandbox = os.environ.get("REVIEWBENCH_SANDBOX_REPO", "")
        login = bot_login or os.environ.get("REVIEWBENCH_GITHUB_REVIEWER", "")
        missing = missing_github_credentials(token=token, sandbox=sandbox, bot_login=login)
        if missing and not dry_run:
            raise ReviewerError(
                "GitHub-integrated reviewers need credentials. Missing: "
                + ", ".join(missing)
                + ". Set GITHUB_TOKEN with repo access to a sandbox you own, "
                "REVIEWBENCH_SANDBOX_REPO=owner/name, and "
                "REVIEWBENCH_GITHUB_REVIEWER to the bot login "
                "(coderabbitai or copilot-pull-request-reviewer)."
            )
        client = GitHubClient(token=token) if token and not dry_run else None
        return cls(
            client=client,
            sandbox_repo=sandbox or "OWNER/SANDBOX",
            bot_login=login or "coderabbitai",
            cache_dir=cache_dir or Path(".reviewbench-cache/github-reviewer"),
            wait_s=int(os.environ.get("REVIEWBENCH_GITHUB_WAIT_S", "180")),
            dry_run=dry_run or bool(missing),
            token=token,
        )

    def review(self, case: ReviewCase) -> ReviewResult:
        started = time.monotonic()
        if self.dry_run or self.client is None:
            plan = sandbox_plan(case, self.sandbox_repo, self.bot_login)
            return ReviewResult(
                case_id=case.case_id,
                reviewer=self.name,
                comments=[],
                kind=case.kind,
                repo=case.repo,
                candidate_id=case.candidate_id,
                latency_s=round(time.monotonic() - started, 4),
                error="dry-run: " + plan,
            )
        try:
            comments = self._review_live(case)
            return ReviewResult(
                case_id=case.case_id,
                reviewer=self.name,
                comments=comments,
                kind=case.kind,
                repo=case.repo,
                candidate_id=case.candidate_id,
                latency_s=round(time.monotonic() - started, 4),
            )
        except Exception as exc:  # noqa: BLE001
            return ReviewResult(
                case_id=case.case_id,
                reviewer=self.name,
                comments=[],
                kind=case.kind,
                repo=case.repo,
                candidate_id=case.candidate_id,
                latency_s=round(time.monotonic() - started, 4),
                error=str(exc),
            )

    def _review_live(self, case: ReviewCase) -> list[ReviewComment]:
        assert self.client is not None
        repo_dir = _ensure_source_clone(case.repo, self.cache_dir)
        slug = _slug(case.public_id)
        base_branch = f"rb-base-{slug}"
        head_branch = f"rb-head-{slug}"
        _prepare_case_branches(repo_dir, case, base_branch, head_branch)
        remote = _sandbox_remote(self.sandbox_repo, self.token)
        _git(repo_dir, ["push", "--force", remote, f"{base_branch}:{base_branch}"])
        _git(repo_dir, ["push", "--force", remote, f"{head_branch}:{head_branch}"])
        pull = self.client.create_pull(
            self.sandbox_repo,
            title=f"[ReviewBench] {case.repo}#{case.pr_number} {case.public_id}",
            head=head_branch,
            base=base_branch,
            body=(
                "Automated ReviewBench case. This pull request reconstructs a "
                "diff so a GitHub review bot can comment on it.\n"
            ),
        )
        number = int(pull["number"])
        try:
            raw_comments = self._wait_for_bot(number)
        finally:
            try:
                self.client.close_pull(self.sandbox_repo, number)
            except GitHubError:
                LOGGER.warning("Could not close sandbox PR %s#%s", self.sandbox_repo, number)
        return raw_comments

    def _wait_for_bot(self, number: int) -> list[ReviewComment]:
        assert self.client is not None
        deadline = time.monotonic() + self.wait_s
        collected: list[ReviewComment] = []
        while time.monotonic() < deadline:
            collected = scrape_bot_comments(
                self.client, self.sandbox_repo, number, self.bot_login
            )
            if collected:
                return collected
            time.sleep(self.poll_s)
        return collected


def missing_github_credentials(*, token: str, sandbox: str, bot_login: str) -> list[str]:
    missing: list[str] = []
    if not token:
        missing.append("GITHUB_TOKEN")
    if not sandbox:
        missing.append("REVIEWBENCH_SANDBOX_REPO")
    if not bot_login:
        missing.append("REVIEWBENCH_GITHUB_REVIEWER")
    return missing


def sandbox_plan(case: ReviewCase, sandbox_repo: str, bot_login: str) -> str:
    return (
        f"clone {case.repo}, apply case diff onto {case.base_sha}, push base/head "
        f"branches to {sandbox_repo}, open a PR, wait for {bot_login}, scrape comments"
    )


def scrape_bot_comments(
    client: GitHubClient, repo: str, number: int, bot_login: str
) -> list[ReviewComment]:
    aliases = _aliases_for(bot_login)
    comments: list[ReviewComment] = []
    for item in client.list_review_comments(repo, number):
        login = ((item.get("user") or {}).get("login") or "").lower()
        if login not in aliases:
            continue
        comments.append(
            ReviewComment(
                file=str(item.get("path") or ""),
                line=item.get("line") or item.get("original_line"),
                message=str(item.get("body") or ""),
                severity=None,
            )
        )
    if comments:
        return comments
    for review in client.list_reviews(repo, number):
        login = ((review.get("user") or {}).get("login") or "").lower()
        if login not in aliases:
            continue
        body = str(review.get("body") or "").strip()
        if body:
            comments.append(ReviewComment(file="", message=body, line=None))
    return comments


def _aliases_for(bot_login: str) -> set[str]:
    lowered = bot_login.lower()
    aliases = {lowered, f"{lowered}[bot]"}
    for names in BOT_ALIASES.values():
        if lowered in {name.lower() for name in names} or lowered in BOT_ALIASES:
            aliases.update(name.lower() for name in names)
    if lowered in BOT_ALIASES:
        aliases.update(name.lower() for name in BOT_ALIASES[lowered])
    return aliases


def _ensure_source_clone(repo: str, cache_dir: Path) -> Path:
    repo_dir = (cache_dir / "repos" / repo.replace("/", "__")).resolve()
    if not (repo_dir / ".git").exists():
        repo_dir.parent.mkdir(parents=True, exist_ok=True)
        _run(["git", "clone", f"https://github.com/{repo}.git", str(repo_dir)], cwd=repo_dir.parent)
    return repo_dir


def _prepare_case_branches(
    repo_dir: Path, case: ReviewCase, base_branch: str, head_branch: str
) -> None:
    _git(repo_dir, ["fetch", "origin", case.base_sha])
    _git(repo_dir, ["checkout", "--force", case.base_sha])
    _git(repo_dir, ["branch", "-f", base_branch, "HEAD"])
    _git(repo_dir, ["checkout", "-B", head_branch, case.base_sha])
    _git(repo_dir, ["clean", "-fdx"])
    patch_path = repo_dir / ".reviewbench-case.diff"
    patch_path.write_text(case.diff, encoding="utf-8")
    applied = subprocess.run(
        ["git", "apply", "--whitespace=nowarn", str(patch_path)],
        cwd=repo_dir,
        text=True,
        capture_output=True,
        check=False,
    )
    patch_path.unlink(missing_ok=True)
    if applied.returncode != 0:
        raise RuntimeError(f"Could not apply case diff for {case.case_id}: {applied.stderr}")
    _git(repo_dir, ["add", "-A"])
    env = os.environ.copy()
    env.setdefault("GIT_AUTHOR_NAME", "ReviewBench")
    env.setdefault("GIT_AUTHOR_EMAIL", "reviewbench@example.invalid")
    env.setdefault("GIT_COMMITTER_NAME", "ReviewBench")
    env.setdefault("GIT_COMMITTER_EMAIL", "reviewbench@example.invalid")
    _run(
        ["git", "commit", "--allow-empty", "-m", f"ReviewBench case {case.public_id}"],
        cwd=repo_dir,
        env=env,
    )


def _sandbox_remote(sandbox_repo: str, token: str) -> str:
    return f"https://x-access-token:{token}@github.com/{sandbox_repo}.git"


def _slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-")
    return slug[:80] or "case"


def _git(repo_dir: Path, args: list[str]) -> None:
    _run(["git", *args], cwd=repo_dir)


def _run(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> None:
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"Command failed ({completed.returncode}): {command}\n"
            f"{completed.stdout}\n{completed.stderr}"
        )

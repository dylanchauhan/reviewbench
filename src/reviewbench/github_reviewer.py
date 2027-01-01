"""GitHub-integrated reviewers such as CodeRabbit and Copilot code review.

The live path reconstructs each case as a pull request in a sandbox repository
the owner controls, waits for the bot, and scrapes review comments through the
GitHub API. When credentials or the sandbox are missing, construction fails
with a message that names the required environment variables.

CodeRabbit's free OSS plan does not review a new PR until someone comments
`@coderabbitai review`. The adapter posts that trigger, then waits for a
COMMENTED review and scrapes inline comments.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from collections.abc import Callable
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

CODERABBIT_TRIGGER = "@coderabbitai review"
CODERABBIT_SKIP_MARKERS = (
    "review skipped",
    "review was skipped",
    "automatic reviews are disabled",
)
FORBIDDEN_PUBLIC_WORDS = (
    "mutation",
    "mutated",
    "bug",
    "clean",
    "reviewbench",
    "ground_truth",
    "ground-truth",
)
DEFAULT_WAIT_S = 180
CODERABBIT_WAIT_S = 420
TRIGGER_GRACE_S = 45


class GitHubBotReviewer:
    """Open a sandbox PR for each case and collect the bot's review comments."""

    def __init__(
        self,
        *,
        client: GitHubClient | None,
        sandbox_repo: str,
        bot_login: str,
        cache_dir: Path,
        wait_s: int = DEFAULT_WAIT_S,
        poll_s: int = 10,
        dry_run: bool = False,
        token: str = "",
        sleep: Callable[[float], None] | None = None,
        monotonic: Callable[[], float] | None = None,
        prepare_branches: Callable[..., None] | None = None,
    ) -> None:
        self.client = client
        self.sandbox_repo = sandbox_repo
        self.bot_login = bot_login
        self.cache_dir = cache_dir
        self.wait_s = wait_s
        self.poll_s = poll_s
        self.dry_run = dry_run
        self.token = token
        self.sleep = sleep or time.sleep
        self.monotonic = monotonic or time.monotonic
        self.prepare_branches = prepare_branches or _prepare_and_push_case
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
                + ". Set GITHUB_TOKEN with repo write access to the sandbox, "
                "REVIEWBENCH_SANDBOX_REPO=owner/name, and "
                "REVIEWBENCH_GITHUB_REVIEWER to the bot login "
                "(coderabbitai or copilot-pull-request-reviewer)."
            )
        client = GitHubClient(token=token) if token and not dry_run else None
        default_wait = (
            CODERABBIT_WAIT_S if _is_coderabbit(login or "coderabbitai") else DEFAULT_WAIT_S
        )
        return cls(
            client=client,
            sandbox_repo=sandbox or "OWNER/SANDBOX",
            bot_login=login or "coderabbitai",
            cache_dir=cache_dir or Path(".reviewbench-cache/github-reviewer"),
            wait_s=int(os.environ.get("REVIEWBENCH_GITHUB_WAIT_S", str(default_wait))),
            poll_s=int(os.environ.get("REVIEWBENCH_GITHUB_POLL_S", "10")),
            dry_run=dry_run or bool(missing),
            token=token,
        )

    def review(self, case: ReviewCase) -> ReviewResult:
        started = self.monotonic()
        if self.dry_run or self.client is None:
            plan = sandbox_plan(case, self.sandbox_repo, self.bot_login)
            return ReviewResult(
                case_id=case.case_id,
                reviewer=self.name,
                comments=[],
                kind=case.kind,
                repo=case.repo,
                candidate_id=case.candidate_id,
                latency_s=round(self.monotonic() - started, 4),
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
                latency_s=round(self.monotonic() - started, 4),
            )
        except Exception as exc:  # noqa: BLE001
            LOGGER.error(
                "GitHub review failed for %s on %s: %s",
                case.public_id,
                self.sandbox_repo,
                exc,
            )
            return ReviewResult(
                case_id=case.case_id,
                reviewer=self.name,
                comments=[],
                kind=case.kind,
                repo=case.repo,
                candidate_id=case.candidate_id,
                latency_s=round(self.monotonic() - started, 4),
                error=str(exc),
            )

    def _review_live(self, case: ReviewCase) -> list[ReviewComment]:
        assert self.client is not None
        meta = sandbox_pr_metadata(case.public_id)
        _assert_neutral_public_text(meta)
        self.prepare_branches(
            case,
            cache_dir=self.cache_dir,
            sandbox_repo=self.sandbox_repo,
            token=self.token,
            base_branch=meta["base_branch"],
            head_branch=meta["head_branch"],
            commit_message=meta["commit_message"],
        )
        _wait_for_remote_branches(
            self.client,
            self.sandbox_repo,
            [meta["base_branch"], meta["head_branch"]],
            sleep=self.sleep,
            monotonic=self.monotonic,
        )
        pull = _open_or_reuse_pull(
            self.client,
            self.sandbox_repo,
            title=meta["title"],
            head=meta["head_branch"],
            base=meta["base_branch"],
            body=meta["body"],
            sleep=self.sleep,
        )
        number = int(pull["number"])
        LOGGER.info(
            "Opened sandbox PR %s#%s for %s (%s -> %s)",
            self.sandbox_repo,
            number,
            case.public_id,
            meta["head_branch"],
            meta["base_branch"],
        )
        try:
            if _is_coderabbit(self.bot_login):
                return self._wait_for_coderabbit(number)
            return self._wait_for_bot_comments(number)
        finally:
            try:
                self.client.close_pull(self.sandbox_repo, number)
            except GitHubError:
                LOGGER.warning("Could not close sandbox PR %s#%s", self.sandbox_repo, number)

    def _wait_for_coderabbit(self, number: int) -> list[ReviewComment]:
        assert self.client is not None
        deadline = self.monotonic() + self.wait_s
        opened = self.monotonic()
        triggered = False
        while self.monotonic() < deadline:
            if _bot_review_submitted(self.client, self.sandbox_repo, number, self.bot_login):
                return scrape_inline_bot_comments(
                    self.client, self.sandbox_repo, number, self.bot_login
                )
            if not triggered:
                skipped = _coderabbit_skipped(
                    self.client, self.sandbox_repo, number, self.bot_login
                )
                waited = self.monotonic() - opened
                if skipped or waited >= TRIGGER_GRACE_S:
                    self.client.create_issue_comment(
                        self.sandbox_repo, number, CODERABBIT_TRIGGER
                    )
                    triggered = True
                    LOGGER.info("Posted %s on %s#%s", CODERABBIT_TRIGGER, self.sandbox_repo, number)
            self.sleep(self.poll_s)
        raise TimeoutError(
            f"Timed out after {self.wait_s}s waiting for {self.bot_login} to review "
            f"{self.sandbox_repo}#{number}"
        )

    def _wait_for_bot_comments(self, number: int) -> list[ReviewComment]:
        assert self.client is not None
        deadline = self.monotonic() + self.wait_s
        collected: list[ReviewComment] = []
        while self.monotonic() < deadline:
            collected = scrape_bot_comments(
                self.client, self.sandbox_repo, number, self.bot_login
            )
            if collected:
                return collected
            if _bot_review_submitted(self.client, self.sandbox_repo, number, self.bot_login):
                return collected
            self.sleep(self.poll_s)
        raise TimeoutError(
            f"Timed out after {self.wait_s}s waiting for {self.bot_login} to review "
            f"{self.sandbox_repo}#{number}"
        )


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
    trigger = ""
    if _is_coderabbit(bot_login):
        trigger = f", comment `{CODERABBIT_TRIGGER}`,"
    return (
        f"clone {case.repo}, apply case diff onto {case.base_sha}, push public_id "
        f"branches to {sandbox_repo}, open a neutral PR{trigger} wait for {bot_login}, "
        "scrape inline comments"
    )


def sandbox_pr_metadata(public_id: str) -> dict[str, str]:
    """Neutral sandbox labels derived only from the opaque public id."""
    slug = _slug(public_id)
    return {
        "base_branch": f"base-{slug}",
        "head_branch": f"head-{slug}",
        "title": f"Changes {slug}",
        "body": "Please review the changes in this pull request.\n",
        "commit_message": f"Update {slug}",
    }


def scrape_inline_bot_comments(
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
    return comments


def scrape_bot_comments(
    client: GitHubClient, repo: str, number: int, bot_login: str
) -> list[ReviewComment]:
    comments = scrape_inline_bot_comments(client, repo, number, bot_login)
    if comments:
        return comments
    aliases = _aliases_for(bot_login)
    for review in client.list_reviews(repo, number):
        login = ((review.get("user") or {}).get("login") or "").lower()
        if login not in aliases:
            continue
        body = str(review.get("body") or "").strip()
        if body:
            comments.append(ReviewComment(file="", message=body, line=None))
    return comments


def _wait_for_remote_branches(
    client: GitHubClient,
    repo: str,
    branches: list[str],
    *,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
    timeout_s: float = 30.0,
) -> None:
    ref_exists = getattr(client, "ref_exists", None)
    if not callable(ref_exists):
        return
    deadline = monotonic() + timeout_s
    missing = list(branches)
    while missing and monotonic() < deadline:
        missing = [branch for branch in branches if not ref_exists(repo, branch)]
        if missing:
            sleep(1)
    if missing:
        raise RuntimeError(
            f"Sandbox branches not visible on {repo} after push: {', '.join(missing)}"
        )


def _open_or_reuse_pull(
    client: GitHubClient,
    repo: str,
    *,
    title: str,
    head: str,
    base: str,
    body: str,
    sleep: Callable[[float], None] | None = None,
    attempts: int = 5,
) -> dict:
    sleeper = sleep or time.sleep
    owner = repo.split("/", 1)[0]
    heads = [head, f"{owner}:{head}"]
    last_error: Exception | None = None
    for attempt in range(attempts):
        for candidate_head in heads:
            try:
                pull = client.create_pull(
                    repo, title=title, head=candidate_head, base=base, body=body
                )
                if not isinstance(pull, dict) or pull.get("number") is None:
                    raise RuntimeError(f"GitHub create pull returned no PR number: {pull!r}")
                return pull
            except GitHubError as exc:
                last_error = exc
                existing = client.find_open_pull(repo, head=head, base=base)
                if existing is not None:
                    LOGGER.info("Reusing open sandbox PR %s#%s", repo, existing.get("number"))
                    return existing
                LOGGER.warning(
                    "Create pull failed for %s head=%s base=%s (attempt %s/%s): %s",
                    repo,
                    candidate_head,
                    base,
                    attempt + 1,
                    attempts,
                    exc,
                )
        if attempt + 1 < attempts:
            sleeper(2**attempt)
    raise RuntimeError(
        f"Could not open sandbox PR on {repo} for {head} -> {base}: {last_error}"
    )


def _bot_review_submitted(
    client: GitHubClient, repo: str, number: int, bot_login: str
) -> bool:
    aliases = _aliases_for(bot_login)
    for review in client.list_reviews(repo, number):
        login = ((review.get("user") or {}).get("login") or "").lower()
        if login in aliases:
            return True
    return False


def _coderabbit_skipped(
    client: GitHubClient, repo: str, number: int, bot_login: str
) -> bool:
    aliases = _aliases_for(bot_login)
    for item in client.list_issue_comments(repo, number):
        login = ((item.get("user") or {}).get("login") or "").lower()
        if login not in aliases:
            continue
        body = str(item.get("body") or "").lower()
        if any(marker in body for marker in CODERABBIT_SKIP_MARKERS):
            return True
    return False


def _is_coderabbit(bot_login: str) -> bool:
    lowered = (bot_login or "").lower()
    aliases = {name.lower() for name in BOT_ALIASES["coderabbit"]}
    return lowered in aliases or lowered == "coderabbit"


def _aliases_for(bot_login: str) -> set[str]:
    lowered = bot_login.lower()
    aliases = {lowered, f"{lowered}[bot]"}
    for names in BOT_ALIASES.values():
        if lowered in {name.lower() for name in names} or lowered in BOT_ALIASES:
            aliases.update(name.lower() for name in names)
    if lowered in BOT_ALIASES:
        aliases.update(name.lower() for name in BOT_ALIASES[lowered])
    return aliases


def _assert_neutral_public_text(meta: dict[str, str]) -> None:
    blob = " ".join(meta.values()).lower()
    for word in FORBIDDEN_PUBLIC_WORDS:
        if word in blob:
            raise RuntimeError(f"Sandbox PR metadata leaked the word {word!r}")


def _prepare_and_push_case(
    case: ReviewCase,
    *,
    cache_dir: Path,
    sandbox_repo: str,
    token: str,
    base_branch: str,
    head_branch: str,
    commit_message: str,
) -> None:
    repo_dir = _ensure_source_clone(case.repo, cache_dir)
    _prepare_case_branches(repo_dir, case, base_branch, head_branch, commit_message)
    remote = _sandbox_remote(sandbox_repo, token)
    _git(repo_dir, ["push", "--force", remote, f"{base_branch}:{base_branch}"])
    _git(repo_dir, ["push", "--force", remote, f"{head_branch}:{head_branch}"])


def _ensure_source_clone(repo: str, cache_dir: Path) -> Path:
    repo_dir = (cache_dir / "repos" / repo.replace("/", "__")).resolve()
    if not (repo_dir / ".git").exists():
        repo_dir.parent.mkdir(parents=True, exist_ok=True)
        _run(["git", "clone", f"https://github.com/{repo}.git", str(repo_dir)], cwd=repo_dir.parent)
    return repo_dir


def _prepare_case_branches(
    repo_dir: Path,
    case: ReviewCase,
    base_branch: str,
    head_branch: str,
    commit_message: str,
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
        raise RuntimeError(f"Could not apply case diff for {case.public_id}: {applied.stderr}")
    _git(repo_dir, ["add", "-A"])
    env = os.environ.copy()
    env.setdefault("GIT_AUTHOR_NAME", "Contributor")
    env.setdefault("GIT_AUTHOR_EMAIL", "contributor@example.invalid")
    env.setdefault("GIT_COMMITTER_NAME", "Contributor")
    env.setdefault("GIT_COMMITTER_EMAIL", "contributor@example.invalid")
    _run(
        ["git", "commit", "--allow-empty", "-m", commit_message],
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
        redacted = [_redact_secret(part) for part in command]
        raise RuntimeError(
            f"Command failed ({completed.returncode}): {redacted}\n"
            f"{completed.stdout}\n{completed.stderr}"
        )


def _redact_secret(value: str) -> str:
    if "x-access-token:" in value:
        return "https://x-access-token:[REDACTED]@github.com/..."
    return value

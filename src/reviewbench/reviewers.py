"""Pluggable reviewer interface and adapter registry."""

from __future__ import annotations

from typing import Protocol

from reviewbench.review_models import ReviewCase, ReviewResult


class ReviewerError(RuntimeError):
    """A reviewer could not run, usually because credentials are missing."""


class Reviewer(Protocol):
    """A system that reviews one pull-request diff.

    Implementations must not read ground-truth labels. The harness only
    passes `ReviewCase.reviewer_payload()` fields through `ReviewCase`.
    """

    name: str

    def review(self, case: ReviewCase) -> ReviewResult:
        """Return structured comments for one case."""


def build_reviewer(kind: str, **kwargs: object) -> Reviewer:
    """Construct a reviewer by CLI name."""
    normalized = kind.strip().lower()
    if normalized in {"fake", "heuristic", "silent"}:
        from reviewbench.fake_reviewer import FakeReviewer

        mode = "silent" if normalized == "silent" else str(kwargs.get("fake_mode") or "heuristic")
        if normalized == "heuristic":
            mode = "heuristic"
        return FakeReviewer(mode=mode)
    if normalized in {"llm", "openai", "xai"}:
        from reviewbench.llm_reviewer import LLMReviewer

        return LLMReviewer.from_env(
            model=kwargs.get("model") if isinstance(kwargs.get("model"), str) else None,
            base_url=kwargs.get("base_url") if isinstance(kwargs.get("base_url"), str) else None,
        )
    if normalized in {"import", "file", "json"}:
        from reviewbench.import_reviewer import ImportReviewer

        path = kwargs.get("import_path")
        if path is None:
            raise ReviewerError(
                "The import reviewer needs --import-path pointing at JSON or JSONL."
            )
        return ImportReviewer.from_path(path)  # type: ignore[arg-type]
    if normalized in {"github", "github-bot", "coderabbit", "copilot"}:
        from reviewbench.github_reviewer import GitHubBotReviewer

        bot = kwargs.get("bot_login")
        if normalized == "coderabbit" and not bot:
            bot = "coderabbitai"
        if normalized == "copilot" and not bot:
            bot = "copilot-pull-request-reviewer"
        return GitHubBotReviewer.from_env(
            bot_login=str(bot) if bot else None,
            dry_run=bool(kwargs.get("dry_run")),
        )
    raise ReviewerError(
        f"Unknown reviewer {kind!r}. Use fake, llm, import, github, coderabbit, or copilot."
    )

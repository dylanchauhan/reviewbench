"""Plain-LLM reviewer against any OpenAI-compatible chat completions API."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any

from reviewbench.review_models import ReviewCase, ReviewComment, ReviewResult, TokenUsage
from reviewbench.reviewers import ReviewerError

JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", re.DOTALL)

# Approximate list prices in USD per 1M tokens. Used only for cost tracking.
PRICE_PER_MILLION: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "grok-2": (2.00, 10.00),
    "grok-3": (3.00, 15.00),
    "grok-3-mini": (0.30, 0.50),
    "grok-4": (3.00, 15.00),
}

SYSTEM_PROMPT = """You are a careful code reviewer. You will receive a unified diff
for one pull request. Find real bugs introduced by the change: logic errors,
wrong variables, off-by-one mistakes, swapped arguments, dropped checks, and
similar defects.

Return ONLY a JSON object with this shape:
{"comments": [{"file": "path.py", "line": 12, "message": "...", "severity": "error"}]}

Rules:
- `file` is the path in the new tree, without a/ or b/ prefixes.
- `line` is the new-file line number on the right-hand side of the diff.
- `severity` is one of info, warning, error.
- If you find no bugs, return {"comments": []}.
- Do not wrap the JSON in markdown.
"""


class LLMReviewer:
    """Prompt a chat model with the diff and parse structured comments."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout_s: int = 90,
        opener: Any | None = None,
    ) -> None:
        if not api_key:
            raise ReviewerError(
                "No LLM API key found. Set REVIEWBENCH_LLM_API_KEY, OPENAI_API_KEY, or XAI_API_KEY."
            )
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s
        self.opener = opener
        self.name = f"llm:{model}"

    @classmethod
    def from_env(
        cls,
        *,
        model: str | None = None,
        base_url: str | None = None,
    ) -> LLMReviewer:
        api_key = (
            os.environ.get("REVIEWBENCH_LLM_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
            or os.environ.get("XAI_API_KEY")
            or ""
        )
        resolved_base = base_url or os.environ.get("REVIEWBENCH_LLM_BASE_URL")
        if not resolved_base:
            resolved_base = os.environ.get("OPENAI_BASE_URL") or _default_base_url()
        resolved_model = model or os.environ.get("REVIEWBENCH_LLM_MODEL") or "gpt-4o-mini"
        return cls(api_key=api_key, base_url=resolved_base, model=resolved_model)

    def review(self, case: ReviewCase) -> ReviewResult:
        started = time.monotonic()
        try:
            payload = self._complete(case)
            content = _message_content(payload)
            comments = parse_review_comments(content)
            usage = usage_from_payload(payload, self.model, case.diff, content)
            return ReviewResult(
                case_id=case.case_id,
                reviewer=self.name,
                comments=comments,
                kind=case.kind,
                repo=case.repo,
                candidate_id=case.candidate_id,
                latency_s=round(time.monotonic() - started, 4),
                usage=usage,
                raw_response=content,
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

    def complete_json(self, system: str, user: str) -> tuple[str, TokenUsage]:
        """Shared chat call used by the optional LLM judge."""
        payload = self._chat(system, user)
        content = _message_content(payload)
        usage = usage_from_payload(payload, self.model, user, content)
        return content, usage

    def _complete(self, case: ReviewCase) -> dict[str, Any]:
        user = (
            f"Repository: {case.repo}\n"
            f"Pull request: #{case.pr_number}\n"
            f"Title: {case.title}\n\n"
            f"Diff:\n{case.diff}"
        )
        return self._chat(SYSTEM_PROMPT, user)

    def _chat(self, system: str, user: str) -> dict[str, Any]:
        body = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            if self.opener is not None:
                with self.opener(request, timeout=self.timeout_s) as response:
                    return json.loads(response.read().decode("utf-8"))
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise ReviewerError(f"LLM API {exc.code}: {detail}") from exc


def parse_review_comments(text: str) -> list[ReviewComment]:
    data = _extract_json(text)
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("comments") or data.get("review_comments") or []
    else:
        raise ReviewerError("LLM response was not a JSON object or array")
    comments: list[ReviewComment] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        comment = ReviewComment.from_dict(item)
        if comment.file and comment.message:
            comments.append(comment)
    return comments


def usage_from_payload(
    payload: dict[str, Any], model: str, prompt: str, completion: str
) -> TokenUsage:
    usage = payload.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or _estimate_tokens(prompt))
    completion_tokens = int(usage.get("completion_tokens") or _estimate_tokens(completion))
    total = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
    return TokenUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total,
        estimated_cost_usd=estimate_cost(model, prompt_tokens, completion_tokens),
    )


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float | None:
    prices = PRICE_PER_MILLION.get(model)
    if prices is None:
        for key, value in PRICE_PER_MILLION.items():
            if model.startswith(key):
                prices = value
                break
    if prices is None:
        return None
    prompt_price, completion_price = prices
    cost = (prompt_tokens * prompt_price + completion_tokens * completion_price) / 1_000_000
    return round(cost, 6)


def _message_content(payload: dict[str, Any]) -> str:
    choices = payload.get("choices") or []
    if not choices:
        raise ReviewerError("LLM response had no choices")
    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, list):
        parts = [part.get("text", "") for part in content if isinstance(part, dict)]
        return "".join(parts)
    if not isinstance(content, str):
        raise ReviewerError("LLM response content was empty")
    return content


def _extract_json(text: str) -> Any:
    stripped = text.strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    fence = JSON_FENCE_RE.search(stripped)
    if fence:
        return json.loads(fence.group(1))
    start_obj = stripped.find("{")
    start_arr = stripped.find("[")
    starts = [index for index in (start_obj, start_arr) if index >= 0]
    if not starts:
        raise ReviewerError("Could not find JSON in the LLM response")
    start = min(starts)
    snippet = stripped[start:]
    decoder = json.JSONDecoder()
    data, _ = decoder.raw_decode(snippet)
    return data


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _default_base_url() -> str:
    has_xai = bool(os.environ.get("XAI_API_KEY"))
    has_openai = bool(os.environ.get("OPENAI_API_KEY") or os.environ.get("REVIEWBENCH_LLM_API_KEY"))
    if has_xai and not has_openai:
        return "https://api.x.ai/v1"
    return "https://api.openai.com/v1"

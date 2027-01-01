"""Optional LLM judge: does a location-matched comment describe the bug?"""

from __future__ import annotations

import json

from reviewbench.llm_reviewer import LLMReviewer, _extract_json
from reviewbench.models import GroundTruth
from reviewbench.review_models import ReviewComment

JUDGE_SYSTEM = """You decide whether a code-review comment describes a known bug.
Return ONLY JSON: {"describes_bug": true} or {"describes_bug": false}.
A comment describes the bug when it identifies the same defect, even if the
wording differs. Style nits and unrelated remarks do not count.
"""


def make_llm_judge(reviewer: LLMReviewer | None = None):
    client = reviewer or LLMReviewer.from_env()

    def judge(comment: ReviewComment, truth: GroundTruth) -> bool:
        user = (
            f"Bug description: {truth.description}\n"
            f"File: {truth.file}\n"
            f"Lines: {truth.start_line}-{truth.end_line}\n"
            f"Original: {truth.original_text}\n"
            f"Mutated: {truth.mutated_text}\n\n"
            f"Review comment on {comment.file}:{comment.line}:\n{comment.message}\n"
        )
        content, _usage = client.complete_json(JUDGE_SYSTEM, user)
        data = _extract_json(content)
        if isinstance(data, dict):
            return bool(data.get("describes_bug"))
        if isinstance(data, str):
            return data.strip().lower() in {"yes", "true"}
        try:
            parsed = json.loads(content)
            return bool(parsed.get("describes_bug"))
        except json.JSONDecodeError:
            return "true" in content.lower() and "false" not in content.lower()

    return judge

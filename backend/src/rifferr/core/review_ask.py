"""Questions on a choice review (F-REVIEW-ASK): one question, one plain-text answer.

A question never changes the review. Its answer is stored with the review so a reload
shows it again, and removed when the review is decided, skipped, rejected or cancelled.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, JsonValue

#: The AI task that answers a reviewer's question about one album (REVIEW-ASK-2).
ASK_TASK: Final = "review.ask"
#: Longest question a reviewer can send (REVIEW-ASK-1).
QUESTION_MAX: Final = 500
#: Questions kept per review; storing another drops the oldest (REVIEW-ASK-5).
QUESTIONS_KEPT: Final = 10


class ChoiceQuestion(BaseModel):
    """One stored question with its answer, or the redacted error when the request
    failed (REVIEW-ASK-3, -4, -6)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    question: str
    answer: str | None = None
    error: str | None = None
    at: datetime
    provider: str | None = None
    model: str | None = None
    prompt_version: int | None = None
    usage: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    cached: bool = False

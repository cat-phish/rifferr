"""Ask a question on a choice review (F-REVIEW-ASK): one question, one plain-text answer.

The server builds the request from the stored review, never from album data the UI sends
(REVIEW-ASK-6). Answers are stored with the review and change nothing else: no choice,
custom value, tag, run or lane (REVIEW-ASK-3).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from fastapi import APIRouter
from pydantic import Field, JsonValue
from pydantic import ValidationError as PydanticValidationError

from rifferr.ai.runner import AITaskError, usage_json
from rifferr.ai.service import AIService
from rifferr.ai.tasks.review_ask import ReviewAskInput
from rifferr.api.errors import ERROR_RESPONSES, ApiError, not_found
from rifferr.api.models import _Model  # pyright: ignore[reportPrivateUsage]
from rifferr.api.state import ServerState, State
from rifferr.appdb import AppChoiceReviews
from rifferr.appdb_questions import AppChoiceQuestions
from rifferr.core.choices import ChoiceReview
from rifferr.core.ids import new_ulid
from rifferr.core.profile import Profile
from rifferr.core.review_ask import ASK_TASK, QUESTION_MAX, ChoiceQuestion
from rifferr.search_names import profile_patterns, search_name

router = APIRouter(prefix="/api", tags=["review"])


class AskBody(_Model):
    question: str = Field(max_length=QUESTION_MAX)


def _service(state: ServerState) -> AIService:
    if state.ai is None:
        raise ApiError(503, "ai_unavailable", "the AI service is not running")
    return state.ai


def ask_input(
    state: ServerState, choice_id: str, question: str, *, profile: str | None = None
) -> tuple[ChoiceReview, ReviewAskInput]:
    """The waiting review and the request input for ``question`` (REVIEW-ASK-2, -6).
    Refuses an unknown review (or one of another ``profile``), a resolved one, and one
    without ``with.ai``, all before any provider is contacted."""
    review = AppChoiceReviews(state.db).get(choice_id)
    if review is None or (profile is not None and review.profile != profile):
        raise not_found(f"choice review '{choice_id}'")
    if review.state != "pending":
        raise ApiError(409, "already_resolved", f"choice review {review.id} is {review.state}")
    if review.ai_input is None:
        raise ApiError(
            400,
            "no_ai",
            "this choice step has no ai block, or AI wasn't configured when it opened",
        )
    try:
        inp = ReviewAskInput(**review.ai_input.model_dump(), question=question)
    except PydanticValidationError as exc:
        msg = exc.errors(include_url=False)[0]["msg"]
        raise ApiError(400, "invalid_input", f"question: {msg}") from None
    return review, inp


def preview_input(state: ServerState, profile: str, raw: dict[str, JsonValue]) -> ReviewAskInput:
    """``POST /api/ai/preview`` input for ``review.ask``: ``{choice_id, question}``."""
    choice_id, question = raw.get("choice_id"), raw.get("question")
    if not isinstance(choice_id, str) or not isinstance(question, str):
        raise ApiError(400, "invalid_input", "input needs choice_id and question (text)")
    return ask_input(state, choice_id, question, profile=profile)[1]


@router.post("/choices/{review_id}/ask", response_model=ChoiceQuestion, responses=ERROR_RESPONSES)
async def ask(review_id: str, body: AskBody, state: State) -> ChoiceQuestion:
    """Ask the AI one question about the review's album (REVIEW-ASK-1 to -6). A provider
    failure is stored and returned with its redacted error; nothing is cached for it."""
    service = _service(state)
    review, inp = ask_input(state, review_id, body.question)
    task = service.task(ASK_TASK)
    if task is None:
        raise ApiError(503, "ai_unavailable", f"AI task '{ASK_TASK}' is not installed")
    q = {"id": new_ulid(), "question": inp.question, "at": datetime.now(UTC)}
    try:
        result = await service.runtime(review.profile).run_task(
            task, inp, provider=inp.provider, target=review.album_id
        )
        stored = ChoiceQuestion(
            **q,
            answer=result.value,
            provider=result.provider,
            model=result.model,
            prompt_version=result.prompt_version,
            usage=usage_json(result.usage),
            cached=result.cached,
        )
    except AITaskError as exc:
        stored = ChoiceQuestion(**q, error=exc.message)
    if not AppChoiceQuestions(state.db).add(review.id, stored):
        raise ApiError(409, "already_resolved", f"choice review {review.id} was decided meanwhile")
    return stored


def served_choice(
    state: ServerState,
    review: ChoiceReview,
    cache: dict[str, tuple[Profile, list[str]] | None],
    questions: list[ChoiceQuestion] | None = None,
) -> ChoiceReview:
    """The review as served: link lists and search name from the profile now
    (SEARCH-LINKS-6, -14, REVIEW-POLISH-4), and its stored questions (REVIEW-ASK-5). A list
    gone since, or a profile that no longer loads, is left out."""
    found = profile_patterns(state.config_root, review.profile, cache)
    groups = found[0].choices.link_groups(review.link_lists) if found else []
    search = search_name(review.album, found[1]) if found and review.album else review.album
    if questions is None:
        questions = AppChoiceQuestions(state.db).list(review.id)
    update = {"search_link_groups": groups, "search_album": search, "questions": questions}
    return review.model_copy(update=update)


def served_choices(
    state: ServerState,
    reviews: Sequence[ChoiceReview],
    cache: dict[str, tuple[Profile, list[str]] | None],
) -> list[ChoiceReview]:
    """``served_choice`` for a batch of reviews, loading their questions in one query."""
    by_id = AppChoiceQuestions(state.db).by_review([r.id for r in reviews])
    return [served_choice(state, r, cache, by_id.get(r.id, [])) for r in reviews]

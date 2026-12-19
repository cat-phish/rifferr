"""Shared AI routes: preview and bulk-job status/cancel (C-AI-CORE AI-CORE-18, -19).

Each AI feature starts its own bulk jobs from its own route; these routes only show what
a task would send, and follow or cancel a running job. Mutating-endpoint rules (JSON
only, Origin check) apply through the security middleware.
"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter
from pydantic import Field, JsonValue
from pydantic import ValidationError as PydanticValidationError

from rifferr.ai.base import AITaskResult
from rifferr.ai.jobs import AIJob, Work
from rifferr.ai.runner import AIPreview, AITaskError, usage_json
from rifferr.ai.service import AIService
from rifferr.ai.tasks.workflow_review import (
    MAX_REVIEW_CHARS,
    REVIEW_TASK,
    SafetyFindingIn,
    WorkflowReview,
    WorkflowReviewInput,
    review_size,
)
from rifferr.api.errors import ERROR_RESPONSES, ApiError, not_found
from rifferr.api.models import _Model  # pyright: ignore[reportPrivateUsage]
from rifferr.api.routes.review_ask import preview_input
from rifferr.api.routes.workflows import (
    Checked,
    check,
    find_workflow,
    get_profile,
    validate_result,
)
from rifferr.api.state import ServerState, State, publish_profile_event
from rifferr.appdb import AppChoiceReviews, ChoiceBusyError, ChoiceResolvedError
from rifferr.appdb_reviews import AppWorkflowReviews, StoredWorkflowReview
from rifferr.core.ai import AINotConfiguredError
from rifferr.core.choices import (
    GROUP_ASK_MAX,
    GROUP_REQUEST_MAX,
    SUGGEST_GROUP_TASK,
    SUGGEST_TASK,
    ChoiceAI,
    ChoiceGroupSuggestInput,
    ChoiceReview,
    ChoiceSuggestInput,
)
from rifferr.core.review_ask import ASK_TASK
from rifferr.core.workflow import expand
from rifferr.profile_store import profile_dir
from rifferr.review_inputs import review_inputs

router = APIRouter(prefix="/api", tags=["ai"])


class AIPreviewBody(_Model):
    profile: str = Field(max_length=200)
    task: str = Field(max_length=200)
    input: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    provider: str | None = Field(default=None, max_length=64)


class AIJobStatus(_Model):
    job: str
    task: str
    state: str
    total: int
    done: int
    failed: int
    skipped: int
    usage: dict[str, JsonValue]
    errors: dict[str, str]


def ai_service(state: ServerState) -> AIService:
    if state.ai is None:
        raise ApiError(503, "ai_unavailable", "the AI service is not running")
    return state.ai


def _status(job: AIJob) -> AIJobStatus:
    summary: dict[str, Any] = job.summary()
    return AIJobStatus(**summary, errors=dict(job.errors))


@router.post("/ai/preview", response_model=AIPreview, responses=ERROR_RESPONSES)
async def preview(body: AIPreviewBody, state: State) -> AIPreview:
    """Exactly what an AI task would send for ``input``; contacts no one (AI-CORE-18)."""
    service = ai_service(state)
    get_profile(state, body.profile)  # 404 / 422 for unknown or broken profiles
    task = service.task(body.task)
    if task is None:
        raise not_found(f"AI task '{body.task}'")
    try:  # review.ask: the server resolves the album data from the review (REVIEW-ASK-6)
        inp = (
            preview_input(state, body.profile, body.input)
            if body.task == ASK_TASK
            else task.input_model.model_validate(body.input)
        )
    except PydanticValidationError as exc:
        first = exc.errors(include_url=False)[0]
        where = ".".join(str(x) for x in first["loc"])
        raise ApiError(400, "invalid_input", f"input.{where}: {first['msg']}") from None
    try:
        return service.runtime(body.profile).preview(task, inp, provider=body.provider)
    except AITaskError as exc:
        raise ApiError(400, "ai_unavailable", exc.message) from None


@router.get("/ai/jobs/{job_id}", response_model=AIJobStatus, responses=ERROR_RESPONSES)
async def get_job(job_id: str, state: State) -> AIJobStatus:
    job = ai_service(state).jobs.get(job_id)
    if job is None:
        raise not_found(f"AI job '{job_id}'")
    return _status(job)


@router.post(
    "/ai/jobs/{job_id}/cancel",
    status_code=202,
    response_model=AIJobStatus,
    responses=ERROR_RESPONSES,
)
async def cancel_job(job_id: str, state: State) -> AIJobStatus:
    """Stop starting new requests; running ones finish or time out (AI-CORE-19)."""
    job = ai_service(state).jobs.cancel(job_id)
    if job is None:
        raise not_found(f"AI job '{job_id}'")
    return _status(job)


# -- choice suggestions (F-AI-SUGGEST) -------------------------------------------------


class ChoiceSuggestBody(_Model):
    refresh: bool = Field(default=False, description="Ask again without the cache")


class ChoiceSuggestBulkBody(_Model):
    """Which waiting choice reviews to ask about: ``ids``, or all of a profile (one step)."""

    ids: list[str] | None = Field(default=None, max_length=1000)
    profile: str | None = Field(default=None, max_length=200)
    step_id: str | None = Field(default=None, max_length=200)
    refresh: bool = False


class ChoiceSuggestGroupBody(_Model):
    """The ticked albums of one group card (CHOICE-MEMORY-8)."""

    ids: list[str] = Field(min_length=1, max_length=GROUP_ASK_MAX)
    refresh: bool = False


class ChoiceSuggestStarted(_Model):
    job: str | None
    total: int


class ChoiceSuggestEstimate(_Model):
    """What a bulk request would cost, before anything is sent (AI-CORE-19)."""

    total: int
    cached: int
    input_tokens: int
    max_output_tokens: int
    cost_max: Decimal | None = None
    currency: str | None = None


def _choices(state: ServerState) -> AppChoiceReviews:
    return AppChoiceReviews(state.db)


def _ready(review: ChoiceReview) -> ChoiceSuggestInput:
    if review.state != "pending":
        raise ApiError(409, "already_resolved", f"choice review {review.id} is {review.state}")
    if review.ai_input is None:
        raise ApiError(
            400,
            "no_ai",
            "this choice step has no ai block, or AI wasn't configured when it opened",
        )
    return review.ai_input


async def suggest_for(
    state: ServerState, review: ChoiceReview, *, refresh: bool
) -> AITaskResult[Any]:
    """Ask the AI about one review and store the answer (AI-SUGGEST-9, -10). Raises
    ``AITaskError``; a failure is stored on the review as its note."""
    service = ai_service(state)
    inp = _ready(review)
    task = service.task(SUGGEST_TASK)
    if task is None:
        raise AITaskError(f"AI task '{SUGGEST_TASK}' is not installed")
    store = _choices(state)
    try:
        result = await service.runtime(review.profile).run_task(
            task, inp, provider=inp.provider, refresh=refresh, target=review.album_id
        )
    except AITaskError as exc:
        kept = review.ai.suggestions if review.ai else []
        store.store_ai(review.id, ChoiceAI(suggestions=kept, error=exc.message, at=_now()))
        _announce(state, review, 0, exc.message)
        raise
    ai = ChoiceAI(
        suggestions=list(result.value),
        provider=result.provider,
        model=result.model,
        prompt_version=result.prompt_version,
        usage=usage_json(result.usage),
        cached=result.cached,
        at=_now(),
    )
    store.store_ai(review.id, ai)
    _announce(state, review, len(ai.suggestions), None)
    return result


def _now() -> datetime:
    return datetime.now(UTC)


def _announce(state: ServerState, review: ChoiceReview, count: int, error: str | None) -> None:
    data: dict[str, JsonValue] = {
        "review_id": review.id,
        "album_id": review.album_id,
        "run_id": review.run_id,
        "count": count,
        "error": error,
    }
    publish_profile_event(state, review.profile, "choice.ai_suggested", data)


def _store_errors(exc: Exception, review_id: str) -> ApiError:
    if isinstance(exc, KeyError):
        return not_found(f"choice review '{review_id}'")
    if isinstance(exc, ChoiceResolvedError):
        return ApiError(409, "already_resolved", str(exc))
    if isinstance(exc, ChoiceBusyError):
        return ApiError(409, "busy", str(exc))
    raise exc


@router.post(
    "/choices/{review_id}/ai-suggest", response_model=ChoiceReview, responses=ERROR_RESPONSES
)
async def suggest_one(review_id: str, body: ChoiceSuggestBody, state: State) -> ChoiceReview:
    """Ask the AI for suggestions on one waiting choice review (AI-SUGGEST-10). Nothing is
    decided: the suggestions wait for the person (AI-SUGGEST-15)."""
    review = _choices(state).get(review_id)
    if review is None:
        raise not_found(f"choice review '{review_id}'")
    try:
        await suggest_for(state, review, refresh=body.refresh)
    except AITaskError as exc:
        raise ApiError(502, "ai_failed", exc.message) from None
    except (KeyError, ChoiceResolvedError, ChoiceBusyError) as exc:
        raise _store_errors(exc, review_id) from None
    found = _choices(state).get(review_id)
    assert found is not None
    return found


def _targets(state: ServerState, body: ChoiceSuggestBulkBody) -> list[ChoiceReview]:
    store = _choices(state)
    if body.ids is not None:
        found = [r for r in (store.get(i) for i in body.ids) if r is not None]
    elif body.profile is not None:
        found = store.pending(profile=body.profile)
    else:
        raise ApiError(400, "bad_request", "give ids or a profile")
    return [
        r
        for r in found
        if r.state == "pending"
        and r.ai_input is not None
        and (body.step_id is None or r.step_id == body.step_id)
        and (body.refresh or r.ai is None or not r.ai.suggestions)
    ]


@router.post(
    "/choices/ai-suggest/estimate",
    response_model=ChoiceSuggestEstimate,
    responses=ERROR_RESPONSES,
)
async def suggest_estimate(body: ChoiceSuggestBulkBody, state: State) -> ChoiceSuggestEstimate:
    """The count and estimated tokens (and cost when priced) for a bulk request, for the
    confirmation (AI-CORE-19, AI-SUGGEST-14). Sends nothing."""
    service = ai_service(state)
    task = service.task(SUGGEST_TASK)
    if task is None:
        raise ApiError(400, "ai_unavailable", f"AI task '{SUGGEST_TASK}' is not installed")
    out = ChoiceSuggestEstimate(total=0, cached=0, input_tokens=0, max_output_tokens=0)
    for review in _targets(state, body):
        assert review.ai_input is not None
        try:
            p = service.runtime(review.profile).preview(
                task, review.ai_input, provider=review.ai_input.provider
            )
        except AITaskError as exc:
            raise ApiError(400, "ai_unavailable", exc.message) from None
        out.total += 1
        if p.cached and not body.refresh:
            out.cached += 1
            continue
        out.input_tokens += p.estimated_input_tokens
        out.max_output_tokens += p.max_output_tokens
        if p.estimated_cost_max is not None:
            out.cost_max = (out.cost_max or Decimal(0)) + p.estimated_cost_max
            out.currency = p.currency
    return out


@router.post(
    "/choices/ai-suggest",
    status_code=202,
    response_model=ChoiceSuggestStarted,
    responses=ERROR_RESPONSES,
)
async def suggest_bulk(body: ChoiceSuggestBulkBody, state: State) -> ChoiceSuggestStarted:
    """Start an AI job over waiting choice reviews (AI-SUGGEST-11). Reviews that already
    have suggestions are skipped unless ``refresh``. Progress: ``ai.job.progress`` and each
    review's ``choice.ai_suggested``."""
    service = ai_service(state)
    targets = _targets(state, body)
    if not targets:
        return ChoiceSuggestStarted(job=None, total=0)
    profiles = {r.profile for r in targets}
    if len(profiles) != 1:
        raise ApiError(400, "bad_request", "ask about one profile's reviews at a time")
    profile = profiles.pop()
    concurrency = service.runtime(profile).settings.concurrency

    def work(review: ChoiceReview) -> Work:
        async def run() -> AITaskResult[Any]:
            current = _choices(state).get(review.id) or review
            return await suggest_for(state, current, refresh=body.refresh)

        return run

    job = service.jobs.start(
        profile, SUGGEST_TASK, [(r.id, work(r)) for r in targets], concurrency=concurrency
    )
    return ChoiceSuggestStarted(job=job.id, total=job.total)


async def suggest_group_for(
    state: ServerState, reviews: list[ChoiceReview], *, refresh: bool
) -> AITaskResult[Any]:
    """Ask about up to GROUP_REQUEST_MAX reviews of one group in one request, and store each
    album's answer on its review, marked as asked for the group (CHOICE-MEMORY-8)."""
    service = ai_service(state)
    task = service.task(SUGGEST_GROUP_TASK)
    if task is None:
        raise AITaskError(f"AI task '{SUGGEST_GROUP_TASK}' is not installed")
    first = reviews[0]
    inp = ChoiceGroupSuggestInput(
        group_by=first.group_by,
        group_value=first.group_value,
        albums=[_ready(r) for r in reviews],
    )
    store = _choices(state)
    try:
        result = await service.runtime(first.profile).run_task(
            task, inp, provider=inp.albums[0].provider, refresh=refresh, target=first.album_id
        )
    except AITaskError as exc:
        for r in reviews:
            kept = r.ai.suggestions if r.ai else []
            with contextlib.suppress(KeyError, ChoiceResolvedError, ChoiceBusyError):
                store.store_ai(r.id, ChoiceAI(suggestions=kept, error=exc.message, at=_now()))
            _announce(state, r, 0, exc.message)
        raise
    answers: list[Any] = list(result.value)
    for r, suggestions in zip(reviews, answers, strict=True):
        ai = ChoiceAI(
            suggestions=list(suggestions),
            provider=result.provider,
            model=result.model,
            prompt_version=result.prompt_version,
            usage=usage_json(result.usage),
            cached=result.cached,
            group=True,
            at=_now(),
        )
        with contextlib.suppress(KeyError, ChoiceResolvedError, ChoiceBusyError):
            store.store_ai(r.id, ai)  # one decided meanwhile keeps its decision
        _announce(state, r, len(ai.suggestions), None)
    return result


@router.post(
    "/choices/ai-suggest-group",
    status_code=202,
    response_model=ChoiceSuggestStarted,
    responses=ERROR_RESPONSES,
)
async def suggest_group(body: ChoiceSuggestGroupBody, state: State) -> ChoiceSuggestStarted:
    """Ask the AI about a group card's ticked albums (CHOICE-MEMORY-8): up to 50 waiting
    reviews of one step, from any runs, in requests of at most 25. Nothing is decided and
    nothing is preselected (AI-SUGGEST-15). Progress as for ``/choices/ai-suggest``."""
    service = ai_service(state)
    store = _choices(state)
    found = [r for r in (store.get(i) for i in dict.fromkeys(body.ids)) if r is not None]
    targets = [r for r in found if r.state == "pending" and r.ai_input is not None]
    if not targets:
        return ChoiceSuggestStarted(job=None, total=0)
    if len({(r.profile, r.step_id) for r in targets}) != 1:
        raise ApiError(400, "bad_request", "ask about one step's reviews at a time")
    profile = targets[0].profile
    chunks = [targets[i : i + GROUP_REQUEST_MAX] for i in range(0, len(targets), GROUP_REQUEST_MAX)]

    def work(chunk: list[ChoiceReview]) -> Work:
        async def run() -> AITaskResult[Any]:
            current = [store.get(r.id) or r for r in chunk]
            return await suggest_group_for(state, current, refresh=body.refresh)

        return run

    job = service.jobs.start(
        profile,
        SUGGEST_GROUP_TASK,
        [(c[0].id, work(c)) for c in chunks],
        concurrency=service.runtime(profile).settings.concurrency,
    )
    return ChoiceSuggestStarted(job=job.id, total=job.total)


# -- workflow safety review (F-AI-SAFETY-REVIEW) ---------------------------------------


class AIReviewBody(_Model):
    sha256: str = Field(max_length=64, description="Hash of the content shown to the user")


class AIWorkflowReview(_Model):
    sha256: str
    provider: str
    model: str
    current: bool = Field(
        description="False when the workflow, a file it calls or a script it names changed "
        "since the review (AI-SAFETY-REVIEW-14)"
    )
    created_at: datetime
    review: WorkflowReview
    rejections: list[str]


class AIReviewStatus(_Model):
    """Whether the profile can ask, and the cached review for this hash if any
    (AI-SAFETY-REVIEW-6, -9). Never contacts a provider."""

    configured: bool
    review: AIWorkflowReview | None = None


def _review_input(
    state: ServerState, profile: str, name: str, sha256: str
) -> tuple[WorkflowReviewInput, str]:
    """The current file as the task input, and the fingerprint of everything sent
    (AI-SAFETY-REVIEW-14); 409 if it isn't the reviewed content."""
    p = get_profile(state, profile)
    c: Checked = check(state, p, name, find_workflow(state, profile, name), {})
    if c.sha256 != sha256:
        raise ApiError(
            409, "hash_mismatch", "the workflow changed since it was shown; review it again"
        )
    if c.workflow is None:
        raise ApiError(422, "validation_failed", "the workflow doesn't load; fix it first")
    findings = validate_result(state, p, c).safety
    inputs = review_inputs(profile_dir(state.config_root, profile), c.sha256, c.workflow, c.calls)
    ids = [s.id for s in c.workflow.steps]
    if c.calls is not None:
        for f in c.calls.files.values():
            if f.workflow is not None:
                ids += [s.id for s in f.workflow.steps]
        ids += [s.id for s in expand(c.workflow, c.calls).steps]
    inp = WorkflowReviewInput(
        name=name,
        text=c.text,
        called=inputs.called,
        scripts=inputs.scripts,
        unsent_scripts=inputs.unsent_scripts,
        findings=[SafetyFindingIn(**f.model_dump()) for f in findings],
        step_ids=list(dict.fromkeys(ids)),
    )
    if review_size(inp) > MAX_REVIEW_CHARS:  # AI-SAFETY-REVIEW-12: refused before sending
        raise ApiError(
            413,
            "too_large",
            f"the workflow and the files it calls are larger than "
            f"{MAX_REVIEW_CHARS // 1024} KiB of text, too much to send for a review",
        )
    return inp, inputs.key


def current_inputs_key(state: ServerState, profile: str, name: str, sha256: str) -> str | None:
    """The fingerprint of what a review of this content would be sent now, or ``None`` when
    the file no longer has this hash or doesn't load."""
    p = get_profile(state, profile)
    c = check(state, p, name, find_workflow(state, profile, name), {})
    if c.sha256 != sha256 or c.workflow is None:
        return None
    folder = profile_dir(state.config_root, profile)
    return review_inputs(folder, c.sha256, c.workflow, c.calls).key


def _review_task(service: AIService) -> Any:
    task = service.task(REVIEW_TASK)
    if task is None:
        raise ApiError(503, "ai_unavailable", f"AI task '{REVIEW_TASK}' is not installed")
    return task


def _review_out(r: StoredWorkflowReview, *, current: bool) -> AIWorkflowReview:
    return AIWorkflowReview(
        sha256=r.sha256,
        current=current,
        provider=r.provider,
        model=r.model,
        created_at=datetime.fromisoformat(r.created_at),
        review=WorkflowReview.model_validate(r.review),
        rejections=r.rejections,
    )


def _configured(state: ServerState, profile: str) -> bool:
    try:
        get_profile(state, profile).ai.provider(None)
    except AINotConfiguredError:
        return False
    return True


@router.get("/workflows/{name}/ai-review", response_model=AIReviewStatus, responses=ERROR_RESPONSES)
async def get_review(name: str, profile: str, sha256: str, state: State) -> AIReviewStatus:
    """The stored review for this content, if any (AI-SAFETY-REVIEW-6). Read from its own
    table, not the AI cache, so it doesn't expire. Contacts no one."""
    find_workflow(state, profile, name)  # 404 for an unknown workflow
    stored = AppWorkflowReviews(state.db).get(profile, sha256)
    out = None
    if stored is not None:
        key = current_inputs_key(state, profile, name, sha256)
        out = _review_out(stored, current=key is not None and key == stored.inputs_sha256)
    return AIReviewStatus(
        configured=state.ai is not None and _configured(state, profile), review=out
    )


@router.post(
    "/workflows/{name}/ai-review/preview", response_model=AIPreview, responses=ERROR_RESPONSES
)
async def preview_review(name: str, profile: str, body: AIReviewBody, state: State) -> AIPreview:
    """Exactly what the review would send (AI-SAFETY-REVIEW-5, AI-CORE-18)."""
    service = ai_service(state)
    inp, _ = _review_input(state, profile, name, body.sha256)
    try:
        return service.runtime(profile).preview(_review_task(service), inp)
    except AITaskError as exc:
        raise ApiError(400, "ai_unavailable", exc.message) from None


@router.post(
    "/workflows/{name}/ai-review", response_model=AIWorkflowReview, responses=ERROR_RESPONSES
)
async def run_review(name: str, profile: str, body: AIReviewBody, state: State) -> AIWorkflowReview:
    """Ask the AI to explain this content (AI-SAFETY-REVIEW-4). Advisory only: nothing
    here touches trust (AI-SAFETY-REVIEW-8)."""
    service = ai_service(state)
    inp, key = _review_input(state, profile, name, body.sha256)
    try:
        result = await service.runtime(profile).run_task(
            _review_task(service), inp, target=f"{name}@{body.sha256}"
        )
    except AITaskError as exc:
        raise ApiError(502, "ai_failed", exc.message) from None
    stored = StoredWorkflowReview(
        profile=profile,
        sha256=body.sha256,
        workflow=name,
        provider=result.provider,
        model=result.model,
        review=result.value.model_dump(mode="json"),
        rejections=[f"{r.value}: {r.reason}" for r in result.rejected],
        created_at=_now().isoformat(),
        inputs_sha256=key,
    )
    AppWorkflowReviews(state.db).put(stored)
    return _review_out(stored, current=True)

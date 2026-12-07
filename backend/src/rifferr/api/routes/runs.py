from __future__ import annotations

import contextlib
import functools
import json
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, cast

from fastapi import APIRouter, Header, Query
from fastapi.responses import StreamingResponse
from pydantic import JsonValue

from rifferr.api import sse
from rifferr.api.errors import ERROR_RESPONSES, ApiError, not_found
from rifferr.api.models import (
    Accepted,
    CancelAllBody,
    CancelAllResult,
    LaneHold,
    LaneOut,
    PipelineFailed,
    PipelineLane,
    PipelineOut,
    PipelineRetried,
    PipelineRetryBody,
    PipelineStart,
    Retried,
    RetryBody,
    RetryCheck,
    RetryCurrent,
    RetrySkipped,
    RunCreate,
    RunCreated,
    RunDetail,
    RunSummary,
    SendBackBody,
    StepState,
    StepStatusOut,
)
from rifferr.api.routes.workflows import Checked, check, error_out, find_workflow, get_profile
from rifferr.api.state import ServerState, State
from rifferr.appdb import AppChangeSets, AppJournal, AppLanes, Job
from rifferr.core.profile import merged_vars
from rifferr.core.workflow import CalledStep, WorkflowLoadError, expand, load_workflow
from rifferr.core.workflow.interpolation import (
    InterpolationContext,
    InterpolationError,
    interpolate,
)
from rifferr.engine.lanes import Lane, counts, failed_step
from rifferr.engine.steps import is_run_level, retries_by_album
from rifferr.engine.undo import run_entries
from rifferr.trust import workflow_hash
from rifferr.worker.gates import RetryError, SendBackError, back_targets, last_error
from rifferr.workflow_calls import called_hashes, stored_calls

router = APIRouter(prefix="/api", tags=["runs"])

SSE_RESPONSE: dict[int | str, dict[str, Any]] = {
    200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}, "description": "SSE"}
}
TERMINAL = {"succeeded", "failed", "cancelled"}


def _confine_manual_input(wf: Any, profile_vars: Any, value: str) -> None:
    """SEC-07: when the workflow names a watch folder (or webhook ``within``), a manual
    input must lie inside it or equal it."""
    on = getattr(wf, "on", None)
    if on is None:
        return
    raw = on.webhook.within if on.webhook is not None and on.webhook.within else None
    if raw is None and on.watch is not None:
        raw = on.watch.path
    if raw is None:
        return
    try:
        ctx = InterpolationContext(vars=merged_vars(profile_vars, wf.vars), profile={"name": ""})
        root = Path(interpolate(raw, ctx)).resolve()
    except (InterpolationError, OSError, ValueError):
        return  # the trigger can't arm either; nothing to confine against
    real = Path(value).resolve()
    if real != root and not real.is_relative_to(root):
        raise ApiError(
            400, "input_outside_watch", f"input must be inside the workflow's folder {root}"
        )


def _default_input(wf: Any, profile_vars: Any) -> str | None:
    """The workflow's ``input:`` interpolated with the profile's variables, or ``None``."""
    raw = getattr(wf, "input", None)
    if not raw:
        return None
    try:
        ctx = InterpolationContext(vars=merged_vars(profile_vars, wf.vars), profile={"name": ""})
        return str(Path(interpolate(raw, ctx)))
    except (InterpolationError, OSError, ValueError):
        return None


@router.post("/runs", status_code=201, response_model=RunCreated, responses=ERROR_RESPONSES)
async def create_run(body: RunCreate, state: State) -> RunCreated:
    """Validate and queue a run (API-5). Trust is decided by the supervisor from the hash."""
    profile = get_profile(state, body.profile)
    path = find_workflow(state, body.profile, body.workflow)
    c = check(state, profile, body.workflow, path, body.vars, for_start=True)
    if body.sha256 is not None and c.sha256 != body.sha256:
        raise ApiError(409, "hash_mismatch", "the workflow changed since it was shown; reload it")
    if c.errors:
        details = cast(JsonValue, [e.model_dump() for e in error_out(c.errors)])
        raise ApiError(422, "validation_failed", "the workflow has errors", details)
    if body.input is not None and not Path(body.input).is_absolute():
        raise ApiError(400, "bad_request", "input must be an absolute path")
    if body.input is not None:
        _confine_manual_input(c.workflow, profile.vars, body.input)  # SEC-07
    run_id = await state.supervisor.submit_run(
        body.profile,
        c.text,
        source_name=str(path),
        run_vars=body.vars,
        workflow=body.workflow,
        trigger="manual",
        run_input=body.input,
        called=c.calls.texts() if c.calls is not None else None,
    )
    # TRIGGERS-21, -27: record the resolved input (the workflow's default ``input:`` when
    # the form left it blank) so triggers see the run and never overlap it.
    recorded = body.input or _default_input(c.workflow, profile.vars)
    if state.triggers is not None and recorded:
        await state.triggers.remember_manual_async(body.profile, body.workflow, recorded, run_id)
    return RunCreated(id=run_id)


@router.get("/runs", response_model=list[RunSummary])
async def list_runs(
    state: State,
    profile: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    workflow: Annotated[
        str | None, Query(max_length=200, description="Only this workflow's runs")
    ] = None,
) -> list[RunSummary]:
    """Newest first; one workflow's with ``workflow`` (UI-REFRESH-23)."""
    jobs = state.db.list_runs(profile, limit, workflow)
    counts = AppLanes(state.db).counts(job.run for job in jobs)
    return [summary(job, counts.get(job.run)) for job in jobs]


@router.get("/pipeline", response_model=PipelineOut)
async def get_pipeline(
    state: State,
    profile: Annotated[str | None, Query()] = None,
    workflow: Annotated[
        str | None, Query(max_length=200, description="Only this workflow's albums")
    ] = None,
) -> PipelineOut:
    """Every live album and the step it is at, plus runs with no lanes yet (UI-REFRESH-24),
    and the albums that failed (UI-REFRESH-27)."""
    lanes, starting = AppLanes(state.db).live(profile, workflow)
    failed = AppLanes(state.db).failed(profile, workflow)
    jobs: dict[str, Job | None] = {}
    return PipelineOut(
        failed=[failed_entry(state, run_id, lane, at, jobs) for run_id, lane, at in failed],
        lanes=[
            PipelineLane(
                run_id=run_id,
                key=lane.key,
                label=lane.label,
                state=lane.state,
                position=lane.position,
                holds=[LaneHold(kind=h.kind, ref=h.ref) for h in lane.holds],
                steps=dict(lane.steps),
                updated_at=at,
            )
            for run_id, lane, at in lanes
        ],
        starting=[
            PipelineStart(
                run_id=job.run, state=job.state, input=job.input, created_at=job.created_at
            )
            for job in starting
        ],
    )


def failed_entry(
    state: ServerState, run_id: str, lane: Lane, at: datetime, jobs: dict[str, Job | None]
) -> PipelineFailed:
    """UI-REFRESH-27: the lane's failed step and that step's last error in the run, and
    whether it can be retried (LANE-RETRY-1, -5)."""
    step = failed_step(lane)
    error = last_error(state.db, run_id, step, lane.key) if step is not None else None
    if run_id not in jobs:
        jobs[run_id] = state.db.job_for_run(run_id)
    job = jobs[run_id]
    problem = retry_problem(state, job, lane) if job is not None else "the run is gone"
    import_input = None
    if problem is not None and run_level_failure(state, job, lane) and job and job.input:
        import_input = job.input if Path(job.input).is_dir() else None
    return PipelineFailed(
        run_id=run_id,
        key=lane.key,
        label=lane.label,
        step=step,
        error=error,
        failed_at=at,
        retryable=problem is None,
        reason=problem,
        import_input=import_input,
    )


@router.post(
    "/pipeline/retry", status_code=202, response_model=PipelineRetried, responses=ERROR_RESPONSES
)
async def retry_at_step(body: PipelineRetryBody, state: State) -> PipelineRetried:
    """Retry every retryable failed album the Pipeline lists at one step (LANE-RETRY-8).
    One album that can't be retried never fails the rest: it is listed as skipped."""
    by_run: dict[str, list[Lane]] = {}
    skipped: list[RetrySkipped] = []
    for run_id, lane, _ in AppLanes(state.db).failed(body.profile, body.workflow):
        if failed_step(lane) != body.step_id:
            continue
        job = state.db.job_for_run(run_id)
        problem = retry_problem(state, job, lane) if job is not None else "the run is gone"
        if problem is None and job is not None and body.workflow_text == "current":
            problem = current_check(state, job, body.step_id)[0].reason
        if problem is not None:
            skipped.append(
                RetrySkipped(run_id=run_id, album=lane.key, label=lane.label, reason=problem)
            )
            continue
        by_run.setdefault(run_id, []).append(lane)
    runs: list[str] = []
    albums: list[str] = []
    for run_id, run_lanes in by_run.items():
        job = state.db.job_for_run(run_id)
        assert job is not None
        current = (
            current_source(state, job, body.step_id) if body.workflow_text == "current" else None
        )
        try:
            await state.supervisor.retry(
                run_id, [lane.key for lane in run_lanes], by="user", note=body.note, current=current
            )
        except (RetryError, KeyError) as exc:
            skipped.extend(
                RetrySkipped(run_id=run_id, album=lane.key, label=lane.label, reason=str(exc))
                for lane in run_lanes
            )
            continue
        runs.append(run_id)
        albums.extend(lane.key for lane in run_lanes)
    return PipelineRetried(runs=runs, albums=albums, skipped=skipped)


@router.get("/runs/unfinished-count", response_model=int, responses=ERROR_RESPONSES)
async def unfinished_count(
    state: State,
    profile: str,
    workflow: Annotated[str | None, Query(max_length=200)] = None,
) -> int:
    """Count the runs that Cancel all would act on (API-7a)."""
    get_profile(state, profile)
    return len(state.db.unfinished_runs(profile, workflow))


@router.get("/runs/{run_id}", response_model=RunDetail, responses=ERROR_RESPONSES)
async def get_run(run_id: str, state: State) -> RunDetail:
    job = state.db.job_for_run(run_id)
    if job is None:
        raise not_found(f"run {run_id}")
    undoable = len(run_entries(AppJournal(state.db), run_id))
    stored = AppLanes(state.db).load(run_id).values()
    lanes = [lane_out(lane) for lane in stored]
    return RunDetail(
        **summary(job, counts(stored)).model_dump(),
        steps=steps(state, job),
        undoable=undoable,
        lanes=lanes,
    )


@router.post(
    "/runs/cancel-all",
    status_code=202,
    response_model=CancelAllResult,
    responses=ERROR_RESPONSES,
)
async def cancel_all(body: CancelAllBody, state: State) -> CancelAllResult:
    """Cancel every queued, running or waiting run of a profile, or of one workflow
    (API-7a). Finished runs are left alone."""
    get_profile(state, body.profile)
    ids = state.db.unfinished_runs(body.profile, body.workflow)
    for run_id in ids:
        with contextlib.suppress(KeyError):  # finished meanwhile
            await state.supervisor.cancel(run_id)
    return CancelAllResult(cancelled=ids)


@router.post(
    "/runs/{run_id}/cancel", status_code=202, response_model=Accepted, responses=ERROR_RESPONSES
)
async def cancel_run(run_id: str, state: State) -> Accepted:
    """Request cancellation (API-7, RUN-8). No effect on a finished run."""
    try:
        await state.supervisor.cancel(run_id)
    except KeyError:
        raise not_found(f"run {run_id}") from None
    return Accepted(id=run_id)


@router.post(
    "/runs/{run_id}/lanes/{album_id}/back", response_model=LaneOut, responses=ERROR_RESPONSES
)
async def send_back(run_id: str, album_id: str, body: SendBackBody, state: State) -> LaneOut:
    """Send a waiting album back to an earlier review gate it passed (C-LANES LANES-17,
    REVIEW-QUEUE-22): its pending ChangeSets are rejected and the gate opens again for
    it. What was already applied stays."""
    job = state.db.job_for_run(run_id)
    lane = AppLanes(state.db).load(run_id).get(album_id) if job is not None else None
    if job is None or lane is None:
        raise not_found(f"album {album_id} in run {run_id}")
    allowed = back_targets(step_order(job), lane, held_step(state, lane))
    if body.to_step not in allowed:
        raise ApiError(
            400, "bad_request", f"{body.to_step} isn't an earlier review gate this album passed"
        )
    try:
        await state.supervisor.send_back(run_id, album_id, body.to_step)
    except SendBackError as exc:
        raise ApiError(409, "not_waiting", str(exc)) from None
    except ValueError as exc:
        raise ApiError(409, "not_waiting", str(exc)) from None
    sent = AppLanes(state.db).load(run_id)[album_id]
    return lane_out(sent)


@router.get("/runs/{run_id}/retry-check", response_model=RetryCheck, responses=ERROR_RESPONSES)
async def retry_check(
    run_id: str, state: State, album: Annotated[str, Query(max_length=500)]
) -> RetryCheck:
    """Whether a failed album can be retried, and with the current workflow file
    (LANE-RETRY-6, -2a)."""
    job, lane = _job_lane(state, run_id, album)
    step = failed_step(lane)
    problem = retry_problem(state, job, lane)
    current = (
        current_check(state, job, step)[0]
        if step is not None
        else RetryCurrent(changed=False, allowed=False, reason=problem)
    )
    return RetryCheck(
        retryable=problem is None,
        reason=problem,
        step=step,
        error=last_error(state.db, run_id, step, album) if step is not None else None,
        current=current,
    )


@router.post(
    "/runs/{run_id}/lanes/{album_id}/retry",
    status_code=202,
    response_model=Retried,
    responses=ERROR_RESPONSES,
)
async def retry_lane(run_id: str, album_id: str, body: RetryBody, state: State) -> Retried:
    """Retry a failed album from the step it failed at (LANE-RETRY-1): its run is
    queued again and only that album runs the step again."""
    job, lane = _job_lane(state, run_id, album_id)
    problem = retry_problem(state, job, lane)
    if problem is not None:
        raise ApiError(409, "not_retryable", problem)
    step = failed_step(lane)
    assert step is not None
    current = None
    if body.workflow == "current":
        checked, _ = current_check(state, job, step)
        if not checked.allowed:
            raise ApiError(409, "not_retryable", checked.reason or "can't use the current workflow")
        current = current_source(state, job, step)
    try:
        steps = await state.supervisor.retry(
            run_id, [album_id], by="user", note=body.note, current=current
        )
    except KeyError:
        raise not_found(f"album {album_id} in run {run_id}") from None
    except RetryError as exc:
        raise ApiError(409, "not_retryable", str(exc)) from None
    return Retried(run_id=run_id, steps=steps)


@router.get(
    "/runs/{run_id}/events",
    response_class=StreamingResponse,
    responses={**SSE_RESPONSE, 404: ERROR_RESPONSES[404]},
)
async def run_events(
    run_id: str,
    state: State,
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    if state.db.job_for_run(run_id) is None:
        raise not_found(f"run {run_id}")
    try:
        after = max(int(last_event_id or 0), 0)
    except ValueError:
        raise ApiError(400, "bad_request", "Last-Event-ID must be an event seq") from None
    return StreamingResponse(
        sse.run_events(state, run_id, after),
        media_type="text/event-stream",
        headers=sse.STREAM_HEADERS,
    )


@router.get("/events", response_class=StreamingResponse, responses=SSE_RESPONSE)
async def all_events(state: State) -> StreamingResponse:
    """run.started / run.finished across all runs (API-9), plus the review-level and
    ``changeset.*`` events of runs (REVIEW-QUEUE-10)."""
    return StreamingResponse(
        sse.all_run_events(state), media_type="text/event-stream", headers=sse.STREAM_HEADERS
    )


# -- helpers --------------------------------------------------------------------


def summary(job: Job, lane_counts: dict[str, int] | None = None) -> RunSummary:
    return RunSummary(
        id=job.run,
        profile=job.profile,
        workflow=job.workflow,
        workflow_hash=job.workflow_hash,
        state=job.state,
        trusted=job.payload.get("trusted") is True,
        error=job.error,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        trigger=cast(Any, job.trigger or "manual"),
        input=job.input,
        called_hashes=called_hashes(job.payload),
        lane_counts=lane_counts or {},
    )


def _run_steps(job: Job) -> list[Any]:
    """The run's steps from its stored workflow text, called workflows expanded."""
    called = job.payload.get("called")
    return list(_parse_run_steps(str(job.payload.get("source", "")), json.dumps(called)))


@functools.lru_cache(maxsize=64)
def _parse_run_steps(source: str, called: str) -> tuple[Any, ...]:
    # cached: a bulk check of 100+ albums would parse the same text once per album (B-176)
    try:
        wf, doc = load_workflow(source, "<run>")
    except WorkflowLoadError:
        return ()
    return tuple(expand(wf, stored_calls(wf, doc, {"called": json.loads(called)})).steps)


def _job_lane(state: ServerState, run_id: str, album: str) -> tuple[Job, Lane]:
    job = state.db.job_for_run(run_id)
    lane = AppLanes(state.db).load(run_id).get(album) if job is not None else None
    if job is None or lane is None:
        raise not_found(f"album {album} in run {run_id}")
    return job, lane


def run_level_failure(state: ServerState, job: Job | None, lane: Lane) -> bool:
    """LANE-RETRY-5: the lane failed in a step that runs once for the whole run (or it
    has no album yet), so it can't be retried by album."""
    if lane.pending:
        return True
    step = failed_step(lane)
    spec = next((s for s in _run_steps(job) if s.id == step), None) if job else None
    if spec is None:
        return False
    try:
        step_type = state.registry.step_type(spec.uses)
    except KeyError:
        return False
    return is_run_level(step_type, spec.with_) and not retries_by_album(step_type)  # -5a


def retry_problem(state: ServerState, job: Job | None, lane: Lane) -> str | None:
    """Why the lane can't be retried from its failed step, or None (LANE-RETRY-1, -5)."""
    if job is None:
        return "the run is gone"
    step = failed_step(lane)
    if step is None:
        return f"album {lane.label} is {lane.state}, not failed"
    if job.state not in ("failed", "succeeded"):
        return f"the run is {job.state}"
    if run_level_failure(state, job, lane):
        return f"{step} runs once for the whole run; import the input again"
    if step not in {s.id for s in _run_steps(job)}:
        return f"the run has no step {step}"
    return None


def _current(state: ServerState, job: Job) -> Checked | None:
    if job.workflow is None:
        return None
    try:
        profile = get_profile(state, job.profile)
        path = find_workflow(state, job.profile, job.workflow)
    except ApiError:
        return None
    run_vars = job.payload.get("vars")
    known = {str(k): str(v) for k, v in run_vars.items()} if isinstance(run_vars, dict) else {}
    return check(state, profile, job.workflow, path, known, for_start=True)


#: ``_current`` per (profile, workflow, run vars), for one request's many albums.
CurrentCache = dict[tuple[str, str, str], "Checked | None"]


def current_check(
    state: ServerState,
    job: Job,
    step: str,
    *,
    others: Iterable[str] = (),
    cache: CurrentCache | None = None,
) -> tuple[RetryCurrent, Checked | None]:
    """LANE-RETRY-2a: whether the workflow file as it is now can run the retry; also
    for a reopen at ``step`` while the run's other open lanes sit at ``others``
    (UNDO-STEP-17)."""
    if cache is None:
        c = _current(state, job)
    else:
        key = (job.profile, job.workflow or "", json.dumps(job.payload.get("vars"), default=str))
        if key not in cache:
            cache[key] = _current(state, job)
        c = cache[key]
    if c is None or (c.workflow is None and not c.errors):
        return RetryCurrent(changed=False, allowed=False, reason="the workflow file is gone"), None
    stored_called = called_hashes(job.payload)
    now_called = {p: workflow_hash(t) for p, t in (c.calls.texts() if c.calls else {}).items()}
    changed = c.sha256 != job.workflow_hash or stored_called != now_called

    def no(reason: str) -> tuple[RetryCurrent, Checked | None]:
        return RetryCurrent(changed=changed, allowed=False, reason=reason), c

    if not changed:
        return no("the workflow file hasn't changed since the run started")
    if c.errors or c.workflow is None:
        return no("the workflow file has errors")
    if not c.trusted(state):
        return no("the current workflow isn't trusted")
    stored = {s.id: s.uses for s in _run_steps(job)}
    wf = expand(c.workflow, c.calls) if c.calls is not None else c.workflow
    now = {s.id: s.uses for s in wf.steps}
    for s in dict.fromkeys([step, *others]):
        if s not in now:
            return no(f"the current workflow has no step {s}")
        if now[s] != stored.get(s):
            return no(f"step {s} is now {now[s]}, not {stored.get(s)}")
    return RetryCurrent(changed=True, allowed=True), c


def current_source(state: ServerState, job: Job, step: str) -> tuple[str, dict[str, str]]:
    """The current workflow text and the texts it calls, checked by ``current_check``."""
    checked, c = current_check(state, job, step)
    if not checked.allowed or c is None:
        raise RetryError(checked.reason or "can't use the current workflow")
    return c.text, c.calls.texts() if c.calls is not None else {}


def step_order(job: Job) -> list[tuple[str, str]]:
    """The run's steps as (id, uses), in order (LANES-17)."""
    return [(s.id, s.uses) for s in _run_steps(job)]


def held_step(state: ServerState, lane: Lane) -> str | None:
    """The step of the first ChangeSet holding a lane, else its position (LANES-17)."""
    store = AppChangeSets(state.db)
    for hold in lane.holds:
        stored = store.get(hold.ref) if hold.kind == "changeset" else None
        if stored is not None:
            return stored.changeset.step_id
    return lane.position


def lane_out(lane: Lane) -> LaneOut:
    return LaneOut(
        key=lane.key,
        label=lane.label,
        state=lane.state,
        position=lane.position,
        holds=[LaneHold(kind=h.kind, ref=h.ref) for h in lane.holds],
        steps=dict(lane.steps),
    )


def steps(state: ServerState, job: Job) -> list[StepState]:
    """Step list from the stored workflow text, statuses folded from events (API-6)."""
    run_steps = _run_steps(job)
    if not run_steps:
        return []
    out = {
        s.id: StepState(
            id=s.id,
            uses=s.uses,
            status="pending",
            call_path=list(s.call_path) if isinstance(s, CalledStep) else [],
            workflow=s.workflow if isinstance(s, CalledStep) else None,
            workflow_name=s.workflow_name if isinstance(s, CalledStep) else None,
        )
        for s in run_steps
    }
    for event in state.db.events_since(
        job.run, 0, types=("run.step.started", "review.resolved", "run.step.finished")
    ):
        step = out.get(event.step_id or "")
        if step is None:
            continue
        if event.type == "run.step.started":
            step.status = "running"
            step.passes += 1
        elif event.type == "review.resolved":
            # The decision shows on the gate step (REVIEW-7).
            for key in ("decision", "decided_by", "decided_at", "note"):
                value = event.data.get(key)
                if isinstance(value, str):
                    step.outputs[key] = value
        elif event.type == "run.step.finished":
            step.status = cast(StepStatusOut, event.data.get("status", "failed"))
            error = event.data.get("error")
            step.error = error if isinstance(error, str) else None
            outputs = event.data.get("outputs")
            step.outputs = cast(dict[str, JsonValue], outputs) if isinstance(outputs, dict) else {}
    if job.state in TERMINAL:
        for step in out.values():
            if step.status in ("pending", "running"):
                step.status = "skipped" if step.status == "pending" else "cancelled"
    return list(out.values())

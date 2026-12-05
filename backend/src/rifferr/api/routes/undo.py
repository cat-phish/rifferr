"""F-UNDO-STEP: send an album back to an earlier step with its changes from there on
undone, and take back recent review decisions (UNDO-STEP-1 .. -8)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from rifferr.api.errors import ERROR_RESPONSES, ApiError, not_found
from rifferr.api.models import JobQueued
from rifferr.api.routes.runs import _job_lane, _run_steps  # pyright: ignore[reportPrivateUsage]
from rifferr.api.routes.workflows import get_profile
from rifferr.api.state import ServerState, State
from rifferr.appdb import AppDecisions, AppLanes, DecisionKind, DecisionLogEntry, Job
from rifferr.engine.lanes import Lane
from rifferr.engine.steps import changes_outside_journal, is_run_level

router = APIRouter(prefix="/api", tags=["undo"])
DECIDER = "ui"
#: Decisions this close together, of one kind, step and label, are one group decision.
GROUP_SECONDS = 10.0


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReopenStep(_Model):
    id: str
    start_over: bool = Field(description="The first step after the import (UNDO-STEP-5)")
    not_undone: list[str] = Field(
        default_factory=list[str],
        description="Steps from this one on whose effects undo can't revert; they run again"
        " (UNDO-STEP-16)",
    )


class ReopenTargets(_Model):
    """Where an album can be sent back to (UNDO-STEP-4, -5), oldest step first."""

    steps: list[ReopenStep]
    problem: str | None = Field(default=None, description="Why it can't be reopened now")


class ReopenBody(_Model):
    to_step: str = Field(min_length=1)
    force: list[str] = Field(
        default_factory=list[str], description="Changed files to move back anyway"
    )


class DecisionOut(_Model):
    """One decision, or one group decision, of the decisions log (UNDO-STEP-6)."""

    id: str
    ids: list[str] = Field(description="The logged decisions it stands for")
    kind: DecisionKind
    step_id: str
    label: str
    albums: list[str] = Field(description="Album labels")
    by: str | None
    at: datetime
    undoable: bool
    why: str | None = None


class DecisionUndone(_Model):
    jobs: list[str]
    failed: list[str] = Field(default_factory=list[str], description="Album: reason")


#: _steps by the stored workflow text and called workflows they come from: a bulk check of
#: 100+ albums would otherwise parse the same text once per album and step (minutes).
_STEPS_CACHE: dict[str, list[tuple[str, bool, bool]]] = {}
_STEPS_CACHE_MAX = 64


def _steps(state: ServerState, job: Job) -> list[tuple[str, bool, bool]]:
    """The run's steps as (id, runs once for the whole run, undo can't revert it)."""
    key = hashlib.sha256(
        json.dumps(
            [job.payload.get("source"), job.payload.get("called")], sort_keys=True, default=str
        ).encode()
    ).hexdigest()
    cached = _STEPS_CACHE.get(key)
    if cached is None:
        cached = _parse_steps(state, job)
        if len(_STEPS_CACHE) >= _STEPS_CACHE_MAX:
            _STEPS_CACHE.pop(next(iter(_STEPS_CACHE)))
        _STEPS_CACHE[key] = cached
    return cached


def _parse_steps(state: ServerState, job: Job) -> list[tuple[str, bool, bool]]:
    out: list[tuple[str, bool, bool]] = []
    for spec in _run_steps(job):
        try:
            step_type = state.registry.step_type(spec.uses)
        except KeyError:
            out.append((spec.id, False, True))  # unknown: assume the worst
            continue
        out.append(
            (
                spec.id,
                is_run_level(step_type, spec.with_),
                changes_outside_journal(step_type, spec.with_),
            )
        )
    return out


def not_undone(state: ServerState, job: Job, to_step: str) -> list[str]:
    """Steps from ``to_step`` on that undo can't revert (UNDO-STEP-16)."""
    steps = _steps(state, job)
    ids = [sid for sid, _, _ in steps]
    if to_step not in ids:
        return []
    return [sid for sid, _, outside in steps[ids.index(to_step) :] if outside]


def reopen_steps(state: ServerState, job: Job, lane: Lane) -> list[str]:
    """Steps ``lane`` may reopen at: per-album steps it reached, in run order."""
    return [sid for sid, whole, _ in _steps(state, job) if not whole and sid in lane.steps]


def reopen_problem(job: Job, lane: Lane) -> str | None:
    if job.state in ("queued", "running"):
        return f"the run is {job.state}; wait until it pauses or finishes"
    if job.state not in ("waiting_review", "succeeded", "failed"):
        return f"the run is {job.state}"
    if lane.state not in ("waiting", "done", "rejected"):
        return f"the album is {lane.state}" + (
            " (retry it instead)" if lane.state == "failed" else ""
        )
    return None


def _later(state: ServerState, job: Job, to_step: str) -> list[str]:
    ids = [sid for sid, _, _ in _steps(state, job)]
    return ids[ids.index(to_step) :]


@router.get(
    "/runs/{run_id}/lanes/{album_id}/reopen",
    response_model=ReopenTargets,
    responses=ERROR_RESPONSES,
)
async def reopen_targets(run_id: str, album_id: str, state: State) -> ReopenTargets:
    """The steps the album can be sent back to (UNDO-STEP-4, -5)."""
    job, lane = _job_lane(state, run_id, album_id)
    steps = reopen_steps(state, job, lane)
    return ReopenTargets(
        steps=[
            ReopenStep(id=s, start_over=i == 0, not_undone=not_undone(state, job, s))
            for i, s in enumerate(steps)
        ],
        problem=reopen_problem(job, lane),
    )


async def _reopen(
    state: ServerState,
    run_id: str,
    album_id: str,
    to_step: str,
    force: list[str],
    decision_id: str | None = None,
) -> str:
    job, lane = _job_lane(state, run_id, album_id)
    problem = reopen_problem(job, lane)
    if problem is not None:
        raise ApiError(409, "not_reopenable", problem)
    if to_step not in reopen_steps(state, job, lane):
        raise ApiError(400, "bad_request", f"{to_step} isn't a step this album can go back to")
    try:
        return await state.supervisor.reopen(
            run_id,
            album_id,
            to_step,
            _later(state, job, to_step),
            by=DECIDER,
            force=force,
            decision_id=decision_id,
        )
    except ValueError as exc:
        raise ApiError(409, "not_reopenable", str(exc)) from None


@router.post(
    "/runs/{run_id}/lanes/{album_id}/reopen",
    status_code=202,
    response_model=JobQueued,
    responses=ERROR_RESPONSES,
)
async def reopen(run_id: str, album_id: str, body: ReopenBody, state: State) -> JobQueued:
    """Undo the album's changes from ``to_step`` on, then send it back there
    (UNDO-STEP-1 .. -3). The job goes before every other queued job (UNDO-STEP-10)."""
    return JobQueued(job_id=await _reopen(state, run_id, album_id, body.to_step, body.force))


def _groups(entries: list[DecisionLogEntry]) -> list[list[DecisionLogEntry]]:
    """Newest first; a group decision (one per album, F-CHOICE-GROUPS) becomes one."""
    out: list[list[DecisionLogEntry]] = []
    for e in entries:
        last = out[-1][-1] if out else None
        if (
            last is not None
            and (e.kind, e.step_id, e.label, e.by) == (last.kind, last.step_id, last.label, last.by)
            and abs((last.at - e.at).total_seconds()) <= GROUP_SECONDS
        ):
            out[-1].append(e)
        else:
            out.append([e])
    return out


def _why_not(state: ServerState, group: list[DecisionLogEntry]) -> str | None:
    first = group[0]
    if first.kind == "import":
        return "an import: use Undo this run"  # UNDO-STEP-8
    if any(e.reopened_at is not None for e in group):
        return "already undone"
    if not any(e.album_ids for e in group):
        return "no album to send back"
    for e in group:
        job = state.db.job_for_run(e.run_id)
        if job is None:
            return "the run is gone"
        if job.state in ("queued", "running"):
            return f"the run is {job.state}; try again once it pauses"
    return None


def _labels(state: ServerState, group: list[DecisionLogEntry]) -> list[str]:
    out: list[str] = []
    for e in group:
        lanes = AppLanes(state.db).load(e.run_id)
        out += [lanes[a].label if a in lanes else a for a in e.album_ids]
    return out


@router.get("/decisions", response_model=list[DecisionOut], responses=ERROR_RESPONSES)
async def decisions(
    profile: str, state: State, limit: Annotated[int, Query(ge=1, le=50)] = 10
) -> list[DecisionOut]:
    """The latest review decisions, newest first, group decisions as one (UNDO-STEP-6)."""
    get_profile(state, profile)
    entries = AppDecisions(state.db).latest(profile, limit * 20)
    out: list[DecisionOut] = []
    for group in _groups(entries)[:limit]:
        why = _why_not(state, group)
        first = group[0]
        out.append(
            DecisionOut(
                id=first.id,
                ids=[e.id for e in group],
                kind=first.kind,
                step_id=first.step_id,
                label=first.label,
                albums=_labels(state, group),
                by=first.by,
                at=first.at,
                undoable=why is None,
                why=why,
            )
        )
    return out


class AlbumRef(_Model):
    run_id: str
    album_id: str


class BulkReopenBody(_Model):
    """UNDO-STEP-11: ``to_step``, or ``start_over`` (each album's own first step)."""

    albums: list[AlbumRef] = Field(min_length=1, max_length=500)
    to_step: str | None = None
    start_over: bool = False


class SkippedAlbum(_Model):
    run_id: str
    album_id: str
    label: str
    reason: str


class BulkReopenOut(_Model):
    jobs: list[str]
    skipped: list[SkippedAlbum]


class BulkCheckBody(_Model):
    albums: list[AlbumRef] = Field(min_length=1, max_length=500)


class BulkCheckOut(_Model):
    """The steps every album that can be reopened passed, in run order, and the albums
    that can't be reopened now (UNDO-STEP-12 .. -14)."""

    steps: list[str]
    blocked: list[SkippedAlbum]
    not_undone: dict[str, list[str]] = Field(
        default_factory=dict[str, list[str]],
        description="Per offered step: later steps undo can't revert, of any album's run;"
        " ``start_over`` for each album's own first step (UNDO-STEP-16)",
    )


def _album_steps(state: ServerState, ref: AlbumRef) -> tuple[list[str], str, str | None]:
    """(reopen steps, label, problem) of one album; unknown albums have a problem."""
    job = state.db.job_for_run(ref.run_id)
    lane = AppLanes(state.db).load(ref.run_id).get(ref.album_id) if job else None
    if job is None or lane is None:
        return [], ref.album_id, "not found"
    return reopen_steps(state, job, lane), lane.label, reopen_problem(job, lane)


@router.post("/reopen/check", response_model=BulkCheckOut, responses=ERROR_RESPONSES)
async def bulk_check(body: BulkCheckBody, state: State) -> BulkCheckOut:
    """What a bulk reopen of these albums can offer (UNDO-STEP-12 .. -14). Reads only."""
    common: list[str] | None = None
    blocked: list[SkippedAlbum] = []
    jobs: dict[str, Job] = {}
    firsts: set[tuple[str, str]] = set()
    for ref in body.albums:
        steps, label, problem = _album_steps(state, ref)
        if problem is not None:
            blocked.append(SkippedAlbum(**ref.model_dump(), label=label, reason=problem))
            continue
        common = steps if common is None else [s for s in common if s in steps]
        job = state.db.job_for_run(ref.run_id)
        if job is not None:
            jobs[ref.run_id] = job
            if steps:
                firsts.add((ref.run_id, steps[0]))

    def union(pairs: Iterable[tuple[Job, str]]) -> list[str]:
        return list(dict.fromkeys(s for job, to in pairs for s in not_undone(state, job, to)))

    outside = {s: union((job, s) for job in jobs.values()) for s in common or []}
    outside["start_over"] = union((jobs[run], to) for run, to in firsts)
    return BulkCheckOut(steps=common or [], blocked=blocked, not_undone=outside)


@router.post("/reopen", status_code=202, response_model=BulkReopenOut, responses=ERROR_RESPONSES)
async def bulk_reopen(body: BulkReopenBody, state: State) -> BulkReopenOut:
    """Reopen many albums: one job per album, one album's problem never stops the others
    (UNDO-STEP-11)."""
    if (body.to_step is None) == (not body.start_over):
        raise ApiError(400, "bad_request", "give to_step or start_over, not both")
    jobs: list[str] = []
    skipped: list[SkippedAlbum] = []
    for ref in dict.fromkeys((r.run_id, r.album_id) for r in body.albums):
        album = AlbumRef(run_id=ref[0], album_id=ref[1])
        steps, label, problem = _album_steps(state, album)
        to = steps[0] if body.start_over and steps else body.to_step
        if problem is None and to is None:
            problem = "no step to go back to"
        if problem is None and to is not None:
            try:
                jobs.append(await _reopen(state, album.run_id, album.album_id, to, []))
                continue
            except ApiError as exc:
                problem = exc.message
        skipped.append(SkippedAlbum(**album.model_dump(), label=label, reason=problem or ""))
    return BulkReopenOut(jobs=jobs, skipped=skipped)


class UndoDecisionBody(_Model):
    ids: list[str] = Field(min_length=1, max_length=500)


@router.post(
    "/decisions/undo", status_code=202, response_model=DecisionUndone, responses=ERROR_RESPONSES
)
async def undo_decision(body: UndoDecisionBody, state: State) -> DecisionUndone:
    """Take back logged decisions: each album goes back to the decision's step with its
    changes from there on undone (UNDO-STEP-7)."""
    store = AppDecisions(state.db)
    found = [store.get(i) for i in body.ids]
    entries = [e for e in found if e is not None]
    if not entries:
        raise not_found("those decisions")
    why = _why_not(state, entries)
    if why is not None:
        raise ApiError(409, "not_undoable", why)
    jobs: list[str] = []
    failed: list[str] = []
    for e in entries:
        for album in e.album_ids:
            try:
                jobs.append(await _reopen(state, e.run_id, album, e.step_id, [], e.id))
            except ApiError as exc:
                failed.append(f"{album}: {exc.message}")
    return DecisionUndone(jobs=jobs, failed=failed)

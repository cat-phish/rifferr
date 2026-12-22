"""Ending lanes rejected at a review gate (REVIEW-8, C-LANES LANES-11), shared by server
and worker.

The server does it directly for ``on_reject: stop`` while the run waits; the worker does
it after undoing the gate's albums for ``on_reject: undo``, or for a run that was busy.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal, cast

from pydantic import JsonValue

from rifferr.appdb import (
    HOLDING_CHANGESETS,
    AppChangeSets,
    AppChoiceReviews,
    AppCleanupDecisions,
    AppCoverReviews,
    AppDB,
    AppImportDecisions,
    AppLanes,
    AppMoveConflicts,
    AppPruneDecisions,
    AppReviewGates,
)
from rifferr.appdb_editions import AppEditionReviews
from rifferr.core.choices import ChoiceReview
from rifferr.core.review import REJECTED_AT_REVIEW, ReviewGate
from rifferr.engine.batch import only_parked, parked_data
from rifferr.engine.lanes import FINAL_LANE_STATES, Lane, failed_step, lane_json
from rifferr.trust import workflow_hash
from rifferr.workflow_calls import called_hashes

#: (event type, step id, data) -> None; puts an event on the run's stream.
EmitRun = Callable[[str, str | None, dict[str, JsonValue]], None]

Settled = Literal["not_waiting", "requeued", "waiting", "finished"]


@dataclass(frozen=True)
class RejectOutcome:
    settled: Settled
    lanes: list[str]
    """The lanes this rejection ended ``rejected``."""


def gate_albums(gate: ReviewGate) -> list[str]:
    return [a.target.id for a in gate.albums]


def reject_gate_lanes(
    db: AppDB, gate: ReviewGate, emit: EmitRun, *, albums: Sequence[str] | None = None
) -> RejectOutcome:
    """End the gate's albums' lanes ``rejected`` and settle the run (LANES-11).

    Their proposed ChangeSets become rejected, and gates only they waited for are
    cancelled. Then the run is requeued when another lane was released meanwhile, stays
    waiting while lanes still wait, or finishes (LANES-7, -9): ``cancelled`` with reason
    ``rejected_at_review`` when every lane was rejected, ``failed`` when any lane failed,
    otherwise ``succeeded``.
    """
    run_id = gate.run_id
    job = db.job_for_run(run_id)
    # "queued": another album's gate let the run go on, and the worker runs this job
    # before the run's, so the lanes aren't in use (REVIEW-POLISH-9).
    if job is None or job.state not in ("waiting_review", "waiting_batch", "queued"):
        return RejectOutcome("not_waiting", [])
    store = AppLanes(db)
    lanes = store.load(run_id)
    if not lanes:
        return RejectOutcome("not_waiting", [])
    chosen = gate_albums(gate) if albums is None else list(albums)  # DASHBOARD-11
    keys = [k for k in chosen if k in lanes and not lanes[k].final]
    rejected = store.set_state(run_id, keys, "rejected", only_from=("waiting", "active"))
    changesets = AppChangeSets(db)
    gates = AppReviewGates(db)
    still_held = {h.ref for lane in lanes.values() if lane.key not in rejected for h in lane.holds}
    for key in rejected:
        lane = lanes[key]
        for hold in lane.holds:
            if hold.kind == "changeset":
                stored = changesets.get(hold.ref)
                if stored is not None and stored.state in ("proposed", "conflicted"):
                    changesets.set_state(hold.ref, "rejected", resolved_by="review")
                    emit(
                        "changeset.rejected",
                        stored.changeset.step_id,
                        {"changeset_id": hold.ref},
                    )
            elif hold.kind == "gate" and hold.ref != gate.id and hold.ref not in still_held:
                gates.cancel(hold.ref)
        lane.state, lane.position, lane.holds = "rejected", None, []
        emit("lane.finished", None, lane_json(lane))
    if rejected:
        AppChoiceReviews(db).drop_pending_variant_renames(run_id, rejected)
        AppEditionReviews(db).drop_renames(run_id, rejected)  # EDITION-RENAMES-6
    if job.state == "queued":  # the run's own job settles it when it resumes
        return RejectOutcome("requeued", rejected)
    return RejectOutcome(settle(db, run_id, emit), rejected)


REVIEW_STEP = "review"


def back_targets(order: Sequence[tuple[str, str]], lane: Lane, before: str | None) -> list[str]:
    """The review gates a lane may be sent back to (C-LANES LANES-17): ``review`` steps
    earlier than ``before`` (the step holding the lane) that the lane already ran,
    nearest first. ``order`` is the run's steps as (id, uses)."""
    ids = [sid for sid, _ in order]
    bound = ids.index(before) if before in ids else len(ids)
    return [
        sid for sid, uses in reversed(order[:bound]) if uses == REVIEW_STEP and sid in lane.steps
    ]


class SendBackError(ValueError):
    """The lane can't be sent back to that step (LANES-17)."""


def send_lane_back(db: AppDB, run_id: str, key: str, to_step: str, emit: EmitRun) -> Settled:
    """Send a waiting lane back to an earlier review gate (LANES-17): its pending
    ChangeSets become rejected, and the lane resumes at ``to_step``, so the gate opens
    again for this album only. What was already applied stays. The caller checks that
    ``to_step`` is one of ``back_targets``."""
    store = AppLanes(db)
    lane = store.load(run_id).get(key)
    if lane is None:
        raise KeyError(key)
    if lane.state != "waiting":
        raise SendBackError(f"album {lane.label} is {lane.state}, not waiting")
    # A parked lane (F-BATCH-STEPS BATCH-STEPS-16) leaves its batch like a ChangeSet hold.
    other = [h.kind for h in lane.holds if h.kind not in ("changeset", "batch")]
    if other:
        raise SendBackError(f"album {lane.label} also waits on a {other[0]}; decide that first")
    changesets = AppChangeSets(db)
    for hold in lane.holds:
        stored = changesets.get(hold.ref)
        if stored is not None and stored.state in ("proposed", "conflicted"):
            changesets.set_state(hold.ref, "rejected", resolved_by=f"back:{to_step}")
            emit("changeset.rejected", stored.changeset.step_id, {"changeset_id": hold.ref})
    # No holds left: the run's next resume makes the lane active at ``to_step`` (LANES-8).
    lane.position, lane.holds = to_step, []
    store.save(run_id, [lane])
    emit(
        "run.step.log", to_step, {"stream": "info", "line": f"{lane.label}: sent back to {to_step}"}
    )
    return settle(db, run_id, emit)


class ReopenError(ValueError):
    """The lane can't be reopened (F-UNDO-STEP UNDO-STEP-2)."""


#: Holds a reopen closes for its album alone; the others (a gate, an import or cleanup
#: decision) may cover other albums too and are decided first (UNDO-STEP-2).
REOPEN_HOLDS: Final = frozenset({"changeset", "choice", "cover", "move", "batch", "edition"})


def use_workflow(
    db: AppDB,
    profile: str,
    payload: dict[str, JsonValue],
    current: tuple[str, Mapping[str, str]] | None,
) -> str:
    """Put ``current`` (the workflow file's text now and the texts it calls) into a run
    job's ``payload`` (LANE-RETRY-2a, UNDO-STEP-17), or keep its stored text without it.
    Trust is decided again from the hashes, as for a new run. Returns the text's hash."""
    if current is not None:
        source, called = current
        payload["source"] = source
        payload.pop("called", None)
        if called:
            payload["called"] = [
                {"path": path, "source": text, "sha256": workflow_hash(text)}
                for path, text in sorted(called.items())
            ]
    digest = workflow_hash(str(payload.get("source", "")))
    hashes = [digest, *called_hashes(payload).values()]
    payload["trusted"] = all(db.is_trusted(h, profile) for h in hashes)
    return digest


def reopen_lane(
    db: AppDB,
    run_id: str,
    key: str,
    to_step: str,
    emit: EmitRun,
    *,
    payload: dict[str, JsonValue],
    workflow_hash: str,
    old_hash: str | None = None,
) -> None:
    """Put a lane back at ``to_step`` after its changes from there on were undone
    (UNDO-STEP-1): its holds are closed (``resolved_by: reopen:<step>``), and the run
    resumes it (a waiting run) or is queued again (a finished one, as LANE-RETRY-1).
    With ``old_hash`` the run's workflow text becomes ``payload``'s (UNDO-STEP-17)."""
    store = AppLanes(db)
    lane = store.load(run_id).get(key)
    if lane is None:
        raise KeyError(key)
    if lane.state not in ("waiting", "done", "rejected"):
        raise ReopenError(f"album {lane.label} is {lane.state}; only waiting or finished albums")
    other = [h.kind for h in lane.holds if h.kind not in REOPEN_HOLDS]
    if other:
        raise ReopenError(f"album {lane.label} also waits on a {other[0]}; decide that first")
    resolved = f"reopen:{to_step}"
    changesets = AppChangeSets(db)
    for hold in lane.holds:
        if hold.kind == "changeset":
            stored = changesets.get(hold.ref)
            if stored is not None and stored.state in HOLDING_CHANGESETS:
                changesets.set_state(hold.ref, "rejected", resolved_by=resolved)
                emit("changeset.rejected", stored.changeset.step_id, {"changeset_id": hold.ref})
            continue
        pending: Any = {
            "choice": AppChoiceReviews,
            "cover": AppCoverReviews,
            "move": AppMoveConflicts,
            "edition": AppEditionReviews,
        }[hold.kind](db)
        found = pending.get(hold.ref)
        if found is not None and found.state == "pending":
            found.state = "cancelled"
            pending.release(found)
    before = Lane(
        lane.key,
        lane.label,
        lane.state,
        lane.position,
        list(lane.holds),
        dict(lane.steps),
        dict(lane.passes),
    )
    lane.state, lane.position, lane.holds = "waiting", to_step, []
    store.save(run_id, [lane])
    job = db.job_for_run(run_id)
    if job is not None and job.state in ("failed", "succeeded"):
        if not db.reopen(run_id, to_step, payload, workflow_hash):
            store.save(run_id, [before])
            raise ReopenError(f"run {run_id} changed state; try again")
    # "queued": an earlier reopen of this run queued it; reopen jobs go first, so it
    # hasn't started and releases this lane with the others when it resumes (LANES-8).
    elif job is None or job.state not in ("waiting_review", "waiting_batch", "queued"):
        store.save(run_id, [before])
        state = job.state if job else "gone"
        raise ReopenError(f"run {run_id} is {state}; reopen it once it waits or has finished")
    elif old_hash is not None and not db.replace_workflow(run_id, payload, workflow_hash):
        store.save(run_id, [before])
        raise ReopenError(f"run {run_id} changed state; try again")
    if old_hash is not None:
        emit(
            "run.lane.reopened",
            to_step,
            {
                "album": lane.key,
                "label": lane.label,
                "step_id": to_step,
                "workflow": "current",
                "old_hash": old_hash,
                "new_hash": workflow_hash,
            },
        )
    emit(
        "run.step.log", to_step, {"stream": "info", "line": f"{lane.label}: reopened at {to_step}"}
    )
    if job.state in ("waiting_review", "waiting_batch"):
        settle(db, run_id, emit)


class RetryError(ValueError):
    """The lane or run can't be retried (LANE-RETRY-1, -2a, -5)."""


def retry_lanes(
    db: AppDB,
    run_id: str,
    keys: Sequence[str],
    emit: EmitRun,
    *,
    payload: dict[str, JsonValue],
    workflow_hash: str,
    by: str | None,
    note: str | None,
    workflow: Literal["stored", "current"],
    old_hash: str | None,
) -> list[str]:
    """Reopen failed lanes at the step each failed at and queue their run again
    (LANE-RETRY-1). ``payload`` is the run job's payload as the retry runs it (trust,
    and for ``workflow: current`` the new text, -2a). The caller has checked the run's
    state and that no lane failed in a run-level step (-5). Returns the steps, one per key."""
    store = AppLanes(db)
    lanes = store.load(run_id)
    steps: list[str] = []
    for key in keys:
        lane = lanes.get(key)
        if lane is None:
            raise KeyError(key)
        step = failed_step(lane)
        if step is None:
            raise RetryError(f"album {lane.label} is {lane.state}, not failed")
        steps.append(step)
    errors = {k: last_error(db, run_id, step, k) for k, step in zip(keys, steps, strict=True)}
    before = [lanes[k] for k in keys]
    reopened = [
        Lane(lane.key, lane.label, "waiting", step, [], dict(lane.steps), dict(lane.passes))
        for lane, step in zip(before, steps, strict=True)
    ]
    # Lanes first, so the worker that claims the job finds them released (LANES-8).
    store.save(run_id, reopened)
    old = payload.get("retried")
    prior = [str(k) for k in old] if isinstance(old, list) else []
    payload["retried"] = cast(list[JsonValue], sorted({*prior, *keys}))
    if not db.reopen(run_id, steps[0], payload, workflow_hash):
        store.save(run_id, before)
        job = db.job_for_run(run_id)
        raise RetryError(f"run {run_id} is {job.state if job else 'gone'}, not finished")
    for lane, step in zip(before, steps, strict=True):
        data: dict[str, JsonValue] = {
            "album": lane.key,
            "label": lane.label,
            "step_id": step,
            "error": errors[lane.key],
            "workflow": workflow,
            "decided_by": by,
        }
        if note:
            data["note"] = note
        if workflow == "current":
            data["old_hash"], data["new_hash"] = old_hash, workflow_hash
        emit("run.lane.retried", step, data)
        emit("run.step.log", step, {"stream": "info", "line": f"{lane.label}: retried from {step}"})
    return steps


def last_error(db: AppDB, run_id: str, step: str, album: str | None = None) -> str | None:
    """The error of the step's last finished pass in the run that has one (UI-REFRESH-27):
    the album's own target failure when there is one, else the step's error."""
    error: str | None = None
    for event in db.events_since(run_id, 0, types=("run.step.finished",)):
        if event.step_id != step:
            continue
        found = _target_message(event.data.get("failed_targets"), album)
        value = found or event.data.get("error")
        if isinstance(value, str):
            error = value
    return error


def _target_message(failures: object, album: str | None) -> str | None:
    """The failure naming ``album`` (else the only one) of a step's ``failed_targets``."""
    if not isinstance(failures, list):
        return None
    messages = [
        (str(f.get("target")), str(f.get("message")))
        for f in cast(list[object], failures)
        if isinstance(f, dict)
    ]
    own = [m for target, m in messages if target == album]
    return own[-1] if own else messages[0][1] if len(messages) == 1 else None


def close_choice(
    db: AppDB,
    review: ChoiceReview,
    decision: Literal["skip", "reject"],
    *,
    by: str | None,
    note: str | None,
    at: datetime,
    emit: EmitRun,
) -> None:
    """Skip or reject a claimed choice review (TAGS-CHOOSE-6): the album goes on unchanged,
    or, rejected with ``on_reject: stop``, its waiting lane ends; the hold is resolved.
    The caller settles the run. Runs in the server while the run waits, and in the worker
    when the choice was queued while the run was still busy (TAGS-CHOOSE-3a)."""
    run_id = review.run_id
    review.state = "skipped" if decision == "skip" else "rejected"
    review.decided_by = by
    review.decided_at = at
    review.note = note
    AppChoiceReviews(db).release(review)
    lanes = AppLanes(db)
    if decision == "reject" and review.on_reject == "stop":
        moved = lanes.set_state(run_id, [review.album_id], "rejected", only_from=("waiting",))
        for key in moved:
            data = {"key": key, "state": "rejected", "reason": "rejected at a choice review"}
            emit("lane.finished", review.step_id, dict(data))
        AppChoiceReviews(db).drop_pending_variant_renames(run_id, [review.album_id])
        AppEditionReviews(db).drop_renames(run_id, [review.album_id])
    emit(
        "choice.resolved",
        review.step_id,
        {
            "review_id": review.id,
            "album_id": review.album_id,
            "decision": decision,
            "decided_by": by,
        },
    )
    lanes.resolve_hold(run_id, review.id)


def settle(db: AppDB, run_id: str, emit: EmitRun) -> Settled:
    """After lanes of a waiting run ended outside the engine: requeue, keep waiting, or
    finish it (LANES-7, -8, -9)."""
    if db.requeue_if_released(run_id):
        return "requeued"
    lanes = AppLanes(db).load(run_id)
    if any(lane.state in ("waiting", "active") for lane in lanes.values()):
        if only_parked(lanes.values()) and db.set_waiting(run_id, "waiting_batch"):
            emit("run.waiting_batch", None, parked_data(lanes.values()))  # BATCH-STEPS-4
        return "waiting"
    states = {lane.state for lane in lanes.values()}
    assert states <= FINAL_LANE_STATES
    rejected = states == {"rejected"}
    status = "cancelled" if rejected else "failed" if "failed" in states else "succeeded"
    error = REJECTED_AT_REVIEW if rejected else None
    if not db.finish_waiting(run_id, status, error):
        return "not_waiting"
    _close_leftovers(db, run_id, emit)
    data: dict[str, JsonValue] = {"status": status}
    if rejected:
        data["reason"] = REJECTED_AT_REVIEW
    emit("run.finished", None, data)
    return "finished"


def _close_leftovers(db: AppDB, run_id: str, emit: EmitRun) -> None:
    """A finished run leaves nothing pending: proposed ChangeSets are rejected and
    pending gates and import decisions cancelled (CHANGESET-7, REVIEW-10, IMPORT-UI-14)."""
    store = AppChangeSets(db)
    for stored in store.for_run(run_id, "proposed"):
        store.set_state(stored.changeset.id, "rejected", resolved_by="review")
        emit("changeset.rejected", stored.changeset.step_id, {"changeset_id": stored.changeset.id})
    cancel_pending_items(db, run_id)


def cancel_pending_items(db: AppDB, run_id: str) -> None:
    """Nothing waits on a run that has ended, however it ended: its proposed ChangeSets
    are rejected and its pending gates, import decisions, cleanups, prunes, cover reviews,
    choice reviews and move conflicts cancelled, so none is left on screen that can never be decided
    (CHANGESET-7, REVIEW-10, IMPORT-UI-14, FILES-CLEANUP-14, LIBRARY-PRUNE-3,
    COVERS-SEARCH-14, LIBRARY-MOVE-5a)."""
    changesets = AppChangeSets(db)
    for stored in changesets.for_run(run_id, "proposed"):
        changesets.set_state(stored.changeset.id, "rejected", resolved_by="review")
    AppReviewGates(db).cancel_for_run(run_id)
    AppImportDecisions(db).cancel_for_run(run_id)
    AppCleanupDecisions(db).cancel_for_run(run_id)
    AppPruneDecisions(db).cancel_for_run(run_id)
    AppCoverReviews(db).cancel_for_run(run_id)
    choices = AppChoiceReviews(db)
    choices.cancel_for_run(run_id)
    choices.drop_pending_variant_renames(run_id)
    AppMoveConflicts(db).cancel_for_run(run_id)
    editions = AppEditionReviews(db)
    editions.cancel_for_run(run_id)
    editions.drop_renames(run_id)  # EDITION-RENAMES-6: the library copies stay as they are


def cancel_lanes(db: AppDB, run_id: str, emit: EmitRun) -> None:
    """A waiting run was cancelled: its open lanes end ``cancelled`` (LANES-13)."""
    store = AppLanes(db)
    lanes = store.load(run_id)
    open_keys = [k for k, lane in lanes.items() if not lane.final]
    for key in store.set_state(run_id, open_keys, "cancelled", only_from=("waiting", "active")):
        lane = lanes[key]
        lane.state, lane.position, lane.holds = "cancelled", None, []
        emit("lane.finished", None, lane_json(lane))

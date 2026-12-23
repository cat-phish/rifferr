"""The review queue (F-REVIEW-QUEUE): what waits for a decision, the decisions, and
run undo.

Decisions reach the worker as jobs (CHANGESET-13); the server never applies anything.
Current values come from the profile's read-only worker (WORKER-11).
"""

from __future__ import annotations

import contextlib
import json
from typing import Annotated, Any

from fastapi import APIRouter, Query

from rifferr.api import edition_queue
from rifferr.api.errors import ERROR_RESPONSES, ApiError, not_found
from rifferr.api.models import (
    NO_UNDO_BODY,
    BeforeRun,
    BulkField,
    BulkPair,
    BulkReview,
    ChangeSetDetail,
    ChoiceDecided,
    ChoiceDecisionBody,
    ChoiceGroupDecided,
    ChoiceGroupDecisionBody,
    ChoiceGroupResult,
    CleanupDecided,
    CleanupDecisionBody,
    CurrentValues,
    Decision,
    GateDecisionBody,
    GateEditsBody,
    ImportDecisionBody,
    ImportEditionBody,
    ImportLookupBody,
    JobQueued,
    JobsQueued,
    MoveDecided,
    MoveDecisionBody,
    PruneDecided,
    PruneDecisionBody,
    QueueItem,
    RunChange,
    RunChangesPage,
    RunDecision,
    UndoBody,
)
from rifferr.api.readonly import READ_ONLY_RESPONSES, ask
from rifferr.api.routes.review_ask import served_choice, served_choices
from rifferr.api.routes.runs import held_step, step_order
from rifferr.api.state import ServerState, State
from rifferr.appdb import (
    HOLDING_CHANGESETS,
    AppChangeSets,
    AppChoiceReviews,
    AppCleanupDecisions,
    AppCoverReviews,
    AppImportDecisions,
    AppJournal,
    AppLanes,
    AppMoveConflicts,
    AppPruneDecisions,
    AppReviewGates,
    ChoiceBusyError,
    ChoiceResolvedError,
    CleanupBusyError,
    CleanupResolvedError,
    GateAlbumsError,
    GateResolvedError,
    ImportBusyError,
    ImportResolvedError,
    Job,
    MoveBusyError,
    MoveResolvedError,
    PruneBusyError,
    PruneResolvedError,
)
from rifferr.core.changeset import ChangeSet, ChangeSetState
from rifferr.core.choices import CUSTOM, ChoiceReview
from rifferr.core.files import CleanupDecision
from rifferr.core.imports import ImportDecision
from rifferr.core.moves import MoveConflict
from rifferr.core.profile import Profile
from rifferr.core.review import ReviewGate
from rifferr.core.workflow.errors import WorkflowLoadError
from rifferr.core.workflow.loader import load_workflow
from rifferr.engine.changesets import StoredChangeSet, TrackList
from rifferr.engine.choices import ChoiceDecisionError
from rifferr.search_names import profile_patterns, with_search_query
from rifferr.worker.gates import back_targets

router = APIRouter(prefix="/api", tags=["review"])

DECIDER = "ui"
#: A Library-page run step with more proposed ChangeSets is one bulk item (LIBRARY-HUB-16).
BULK_REVIEW_MIN = 50
BULK_SAMPLES = 20
BULK_PAIRS = 20
#: Workflow labels of runs started from the Library page (LIBRARY-HUB-16).
LIBRARY_RUN_PREFIXES = ("library:", "script:")
"""Who decided, for every decision made through the API: there are no user accounts
in M1 (REVIEW-QUEUE-9)."""
CURRENT_TIMEOUT = 30.0
"""Seconds the read-only worker may take for current values (REVIEW-QUEUE-3)."""


@router.get("/review", response_model=list[QueueItem])
async def review_queue(
    state: State,
    profile: Annotated[str | None, Query()] = None,
    run: Annotated[str | None, Query()] = None,
) -> list[QueueItem]:
    """What waits for a decision, oldest first: run ChangeSets that are proposed or
    conflicted, pending review gates (REVIEW-QUEUE-1), pending import decisions
    (IMPORT-UI-7), pending cleanup decisions (FILES-CLEANUP-14), cover reviews
    (COVERS-SEARCH-14), choice reviews (TAGS-CHOOSE-3) and move conflicts
    (LIBRARY-MOVE-5a). ``busy`` marks those a decision job holds (REVIEW-QUEUE-19)."""
    jobs: dict[str, Job | None] = {}

    def job_of(run_id: str) -> Job | None:
        if run_id not in jobs:
            jobs[run_id] = state.db.job_for_run(run_id)
        return jobs[run_id]

    def workflow(run_id: str) -> str | None:
        job = job_of(run_id)
        return job.workflow if job is not None else None

    notices: dict[str, str | None] = {}

    def notice(run_id: str) -> str | None:
        """A Library-page run's description: what accepting also does (LIBRARY-HUB-21a)."""
        if run_id not in notices:
            job = job_of(run_id)
            text = job.payload.get("source") if job is not None else None
            found = None
            if isinstance(text, str) and (workflow(run_id) or "").startswith(LIBRARY_RUN_PREFIXES):
                with contextlib.suppress(WorkflowLoadError):
                    found = load_workflow(text)[0].description
            notices[run_id] = found
        return notices[run_id]

    backs: dict[str, dict[str, tuple[str, str]]] = {}

    def back(run_id: str, cs_id: str) -> tuple[str, str] | None:
        """(gate step, album) a ChangeSet's album can be sent back to (REVIEW-QUEUE-22)."""
        if run_id not in backs:
            job = job_of(run_id)
            found: dict[str, tuple[str, str]] = {}
            if job is not None and job.state == "waiting_review":
                order = step_order(job)
                for lane in AppLanes(state.db).load(run_id).values():
                    if lane.state != "waiting" or any(h.kind != "changeset" for h in lane.holds):
                        continue
                    targets = back_targets(order, lane, held_step(state, lane))
                    for hold in lane.holds if targets else []:
                        # A ChangeSet holding several albums can't send one back.
                        found[hold.ref] = (
                            (targets[0], lane.key) if hold.ref not in found else ("", "")
                        )
            backs[run_id] = found
        hit = backs[run_id].get(cs_id)
        return hit if hit is not None and hit[0] else None

    items: list[QueueItem] = []
    waiting = AppChangeSets(state.db).waiting(profile, run)
    groups: dict[tuple[str, str | None], list[StoredChangeSet]] = {}
    for stored in waiting:
        cs = stored.changeset
        if stored.state == "proposed" and cs.run_id is not None:
            label = workflow(cs.run_id) or ""
            if label.startswith(LIBRARY_RUN_PREFIXES):
                groups.setdefault((cs.run_id, cs.step_id), []).append(stored)
    bulked: set[str] = set()
    for (run_id, step_id), members in groups.items():
        if len(members) <= BULK_REVIEW_MIN:
            continue
        bulked.update(m.changeset.id for m in members)
        first = members[0].changeset
        items.append(
            QueueItem(
                kind="bulk",
                id=f"bulk:{run_id}:{step_id or ''}",
                profile=first.profile,
                run_id=run_id,
                workflow=workflow(run_id),
                step_id=step_id,
                created_at=first.created_at,
                bulk=bulk_review(run_id, step_id, [m.changeset for m in members]),
                notice=notice(run_id),
            )
        )
    for stored in waiting:
        cs = stored.changeset
        assert cs.run_id is not None
        if cs.id in bulked:
            continue
        to = back(cs.run_id, cs.id)
        items.append(
            QueueItem(
                kind="changeset",
                id=cs.id,
                profile=cs.profile,
                run_id=cs.run_id,
                workflow=workflow(cs.run_id),
                step_id=cs.step_id,
                created_at=cs.created_at,
                changeset=cs,
                state=stored.state,
                notice=notice(cs.run_id),
                back_to=to[0] if to else None,
                back_album=to[1] if to else None,
            )
        )
    for gate in AppReviewGates(state.db).pending(profile, run):
        items.append(
            QueueItem(
                kind="gate",
                id=gate.id,
                profile=gate.profile,
                run_id=gate.run_id,
                workflow=workflow(gate.run_id),
                step_id=gate.step_id,
                created_at=gate.created_at,
                gate=gate,
            )
        )
    for decision in AppImportDecisions(state.db).pending(profile=profile, run_id=run):
        items.append(
            QueueItem(
                kind="import",
                id=decision.id,
                profile=decision.profile,
                run_id=decision.run_id,
                workflow=workflow(decision.run_id),
                step_id=decision.step_id,
                created_at=decision.created_at,
                import_decision=decision,
            )
        )
    for cleanup in AppCleanupDecisions(state.db).pending(profile=profile, run_id=run):
        items.append(
            QueueItem(
                kind="cleanup",
                id=cleanup.id,
                profile=cleanup.profile,
                run_id=cleanup.run_id,
                workflow=workflow(cleanup.run_id),
                step_id=cleanup.step_id,
                created_at=cleanup.created_at,
                cleanup_decision=cleanup,
            )
        )
    for prune in AppPruneDecisions(state.db).pending(profile=profile, run_id=run):
        items.append(
            QueueItem(
                kind="prune",
                id=prune.id,
                profile=prune.profile,
                run_id=prune.run_id,
                workflow=workflow(prune.run_id),
                step_id=prune.step_id,
                created_at=prune.created_at,
                prune_decision=prune,
            )
        )
    links: dict[str, tuple[Profile, list[str]] | None] = {}  # one read per profile
    for cover in AppCoverReviews(state.db).pending(profile=profile, run_id=run):
        found = profile_patterns(state.config_root, cover.profile, links)
        items.append(
            QueueItem(
                kind="cover",
                id=cover.id,
                profile=cover.profile,
                run_id=cover.run_id,
                workflow=workflow(cover.run_id),
                step_id=cover.step_id,
                created_at=cover.created_at,
                cover_review=with_search_query(state.config_root, cover, found[1] if found else []),
            )
        )
    pending_choices = AppChoiceReviews(state.db).pending(profile=profile, run_id=run)
    for choice in served_choices(state, pending_choices, links):
        items.append(
            QueueItem(
                kind="choice",
                id=choice.id,
                profile=choice.profile,
                run_id=choice.run_id,
                workflow=workflow(choice.run_id),
                step_id=choice.step_id,
                created_at=choice.created_at,
                choice_review=choice,
            )
        )
    for move in AppMoveConflicts(state.db).pending(profile=profile, run_id=run):
        items.append(
            QueueItem(
                kind="move",
                id=move.id,
                profile=move.profile,
                run_id=move.run_id,
                workflow=workflow(move.run_id),
                step_id=move.step_id,
                created_at=move.created_at,
                move_conflict=move,
            )
        )
    items += edition_queue.queue_items(state, profile, run, workflow)  # F-EDITION-RENAMES
    if items:
        busy = state.db.busy_ids()
        for item in items:
            item.busy = item.id in busy
        items.sort(key=lambda i: (i.created_at, i.id))
    return items


def _stored(state: State, changeset_id: str) -> StoredChangeSet:
    stored = AppChangeSets(state.db).get(changeset_id)
    if stored is None:
        raise not_found(f"ChangeSet {changeset_id}")
    return stored


@router.get("/changesets/{changeset_id}", response_model=ChangeSetDetail, responses=ERROR_RESPONSES)
async def get_changeset(changeset_id: str, state: State) -> ChangeSetDetail:
    """A ChangeSet with its state, decisions and journal entries (REVIEW-QUEUE-2)."""
    stored = _stored(state, changeset_id)
    return ChangeSetDetail(
        changeset=stored.changeset,
        state=stored.state,
        decisions=stored.decisions,
        resolved_by=stored.resolved_by,
        note=AppChangeSets(state.db).note(changeset_id),
        journal_ids=[e.id for e in AppJournal(state.db).for_changeset(changeset_id)],
    )


@router.get(
    "/changesets/{changeset_id}/before", response_model=BeforeRun, responses=ERROR_RESPONSES
)
async def before_run(changeset_id: str, state: State) -> BeforeRun:
    """For a FileChangeSet's album check (LIBRARY-MOVE-18): each field its run changed on
    the album or the run's items, with the value before the first change (from the
    journal), and the files' tags before the import. Reads only the app DB."""
    cs = _stored(state, changeset_id).changeset
    album_id = cs.album.id if cs.album is not None else None
    if cs.run_id is None or album_id is None:
        return BeforeRun(album_id=album_id)
    return _before(state, cs.run_id, album_id)


@router.get(
    "/runs/{run_id}/albums/{album_id}/before",
    response_model=BeforeRun,
    responses=ERROR_RESPONSES,
)
async def album_before_run(run_id: str, album_id: str, state: State) -> BeforeRun:
    """The same for any album of a run, e.g. at an ``edit: true`` gate (REVIEW-13)."""
    return _before(state, run_id, album_id)


def _before(state: ServerState, run_id: str, album_id: str) -> BeforeRun:
    result = BeforeRun(album_id=album_id)
    for entry in AppJournal(state.db).for_run(run_id):
        if entry.state not in ("applied", "partial") or entry.undo_of or entry.undone_by:
            continue
        for effect in entry.effects:
            if effect.target.scope == "album":
                if effect.target.id == album_id:
                    result.album.setdefault(effect.field, effect.before)
            else:
                result.items.setdefault(effect.target.id, {}).setdefault(
                    effect.field, effect.before
                )
    for decision in AppImportDecisions(state.db).for_run(run_id):
        if decision.album_id == album_id:
            result.folder = decision.items
    return result


@router.get(
    "/changesets/{changeset_id}/current",
    response_model=CurrentValues,
    responses=READ_ONLY_RESPONSES,
)
async def current(changeset_id: str, state: State) -> CurrentValues:
    """The current values of the fields the ChangeSet changes, per target; writes
    nothing (REVIEW-QUEUE-3)."""
    cs = _stored(state, changeset_id).changeset
    result = await ask(
        state,
        cs.profile,
        "changes.current",
        cs.model_dump(mode="json"),
        timeout=CURRENT_TIMEOUT,
        timeout_code="query_timeout",
    )
    return CurrentValues.model_validate(result)


@router.get(
    "/changesets/{changeset_id}/tracks",
    response_model=TrackList,
    responses=READ_ONLY_RESPONSES,
)
async def tracks(changeset_id: str, state: State) -> TrackList:
    """The tracks of the ChangeSet's album as they are now, at most 500; writes nothing
    (REVIEW-CONTEXT-7, -8)."""
    cs = _stored(state, changeset_id).changeset
    result = await ask(
        state,
        cs.profile,
        "changes.tracks",
        cs.model_dump(mode="json"),
        timeout=CURRENT_TIMEOUT,
        timeout_code="query_timeout",
    )
    return TrackList.model_validate(result)


def _reviewable(stored: StoredChangeSet) -> None:
    if stored.changeset.run_id is None:
        # Manual ChangeSets apply at once and never wait for review (REVIEW-QUEUE-1).
        raise not_found(f"ChangeSet {stored.changeset.id} in the review queue")
    if stored.state not in HOLDING_CHANGESETS:
        raise ApiError(
            409, "already_resolved", f"ChangeSet {stored.changeset.id} is {stored.state}"
        )


@router.post(
    "/changesets/{changeset_id}/decision",
    status_code=202,
    response_model=JobQueued,
    responses=ERROR_RESPONSES,
)
async def decide(changeset_id: str, body: Decision, state: State) -> JobQueued:
    """Queue a decision job (REVIEW-QUEUE-4, CHANGESET-9, -13)."""
    stored = _stored(state, changeset_id)
    _reviewable(stored)
    accept = body.decision == "accept"
    if accept and stored.state == "conflicted":
        raise ApiError(
            409, "conflicted", f"ChangeSet {changeset_id} conflicted; reject it or propose again"
        )
    try:
        job_id = await state.supervisor.decide(
            changeset_id,
            accept=accept,
            accepted=body.accepted if accept else None,
            by=DECIDER,
            note=body.note,
        )
    except ValueError as exc:
        raise ApiError(400, "bad_request", str(exc)) from None
    return JobQueued(job_id=job_id)


@router.post(
    "/changesets/{changeset_id}/repropose",
    status_code=202,
    response_model=JobQueued,
    responses=ERROR_RESPONSES,
)
async def repropose(changeset_id: str, state: State) -> JobQueued:
    """Propose a conflicted ChangeSet again on the current values (REVIEW-QUEUE-5)."""
    stored = _stored(state, changeset_id)
    _reviewable(stored)
    if stored.state != "conflicted":
        raise ApiError(409, "not_conflicted", f"ChangeSet {changeset_id} is {stored.state}")
    try:
        job_id = await state.supervisor.repropose(changeset_id, by=DECIDER)
    except ValueError as exc:
        raise ApiError(409, "not_conflicted", str(exc)) from None
    return JobQueued(job_id=job_id)


@router.post("/reviews/{gate_id}/decision", response_model=ReviewGate, responses=ERROR_RESPONSES)
async def decide_gate(gate_id: str, body: GateDecisionBody, state: State) -> ReviewGate:
    """Continue or reject a review gate (REVIEW-QUEUE-6, S-REVIEW REVIEW-6 .. -8), or only
    some of its albums (DASHBOARD-11)."""
    try:
        await state.supervisor.decide_gate(
            gate_id, body.decision, by=DECIDER, note=body.note, albums=body.albums
        )
    except KeyError:
        raise not_found(f"review gate {gate_id}") from None
    except GateResolvedError as exc:
        raise ApiError(409, "already_resolved", str(exc)) from None
    except GateAlbumsError as exc:  # DASHBOARD-11
        raise ApiError(400, "bad_request", str(exc)) from None
    except ValueError as exc:
        raise ApiError(409, "not_waiting", str(exc)) from None
    gate = AppReviewGates(state.db).get(gate_id)
    assert gate is not None
    return gate


@router.put("/reviews/{gate_id}/edits", response_model=ReviewGate, responses=ERROR_RESPONSES)
async def hold_gate_edits(gate_id: str, body: GateEditsBody, state: State) -> ReviewGate:
    """Replace the edits held on an ``edit: true`` gate (S-REVIEW REVIEW-14). Nothing is
    written until the album is continued (REVIEW-15)."""
    gates = AppReviewGates(state.db)
    gate = gates.get(gate_id)
    if gate is None:
        raise not_found(f"review gate {gate_id}")
    if not gate.edit:
        raise ApiError(400, "bad_request", "this review gate doesn't allow edits")
    open_albums = set(gate.undecided())
    wrong = sorted({e.album for e in body.edits} - open_albums)
    if wrong:
        raise ApiError(400, "bad_request", f"not undecided albums of the gate: {', '.join(wrong)}")
    try:
        return gates.set_edits(gate_id, body.edits)
    except GateResolvedError as exc:
        raise ApiError(409, "already_resolved", str(exc)) from None


@router.post(
    "/choices/decisions",
    response_model=ChoiceGroupDecided,
    responses=ERROR_RESPONSES,
)
async def decide_choice_group(body: ChoiceGroupDecisionBody, state: State) -> ChoiceGroupDecided:
    """Decide the choice reviews a person ticked on a group card (F-CHOICE-GROUPS
    CHOICE-GROUPS-6 to -8). Each review is decided as if alone, through the same path as
    ``POST /choices/{id}/decision``: one ``choice_apply`` job and ChangeSet per album. An
    album that doesn't offer the chosen option runs that option's actions (from a review
    that offers it) on its own values. With ``learn``, the rules file is updated once."""
    ids = list(dict.fromkeys(body.ids))
    store = AppChoiceReviews(state.db)
    reviews = {i: r for i in ids if (r := store.get(i)) is not None}
    found = list(reviews.values())
    if len({(r.profile, r.step_id) for r in found}) > 1:
        raise ApiError(400, "bad_request", "a group decision takes reviews of one step only")
    if body.decision == "choose" and body.option is None:
        raise ApiError(400, "bad_request", "choose needs an option")
    donor: tuple[str, list[dict[str, Any]]] | None = None
    offers = [o for r in found for o in r.options if o.label == body.option]
    if body.decision == "choose" and body.option != CUSTOM:
        if not offers:
            raise ApiError(400, "bad_request", f"no review offers {body.option!r}")
        donor = (offers[0].label, list(offers[0].actions))
    # Every review is checked before any is decided: deciding one may requeue the run
    # (LANES-8), after which the rest would look undecidable though their lanes still wait.
    early: dict[str, ChoiceGroupResult] = {}
    for review_id in ids:
        review = reviews.get(review_id)
        if review is None:
            early[review_id] = ChoiceGroupResult(id=review_id, result="failed", reason="not found")
        elif review.state != "pending":
            early[review_id] = ChoiceGroupResult(
                id=review_id, result="already_resolved", reason=f"already {review.state}"
            )
        else:
            try:
                state.supervisor.choice_decidable(review)
            except ValueError as exc:
                early[review_id] = ChoiceGroupResult(id=review_id, result="failed", reason=str(exc))
    learner: str | None = None
    union: list[str] = []  # B-234: a fallback bucket is learned like a custom value
    if body.decision == "choose" and (
        body.option == CUSTOM or any(o.key.startswith("f") for o in offers)
    ):
        for r in found:  # each decided album's own unmatched values (CHOICE-GROUPS-8)
            if r.learn is not None and r.id not in early:
                learner = learner or r.id
                union += [v for v in r.learn.unmatched if v not in union]
    results: list[ChoiceGroupResult] = []
    settle: dict[str, str] = {}
    for review_id in ids:
        if review_id in early:
            results.append(early[review_id])
            continue
        review = reviews[review_id]
        option = body.option
        borrowed: tuple[str, list[dict[str, Any]]] | None = None
        if donor is not None:
            own = next((o for o in review.options if o.label == donor[0]), None)
            if own is not None:
                option = own.key
            else:
                borrowed = donor
        try:
            job_id = await state.supervisor.decide_choice(
                review_id,
                body.decision,
                option=option,
                values=body.values,
                note=body.note,
                by=DECIDER,
                borrowed=borrowed,
                grouped_by=review.group_by,
                ai_suggestion=_ai_rank(review, body.ai_label),
                learn=learner is None or learner == review_id,
                learn_unmatched=union if learner == review_id else None,
                checked=True,
                settle_run=False,
            )
        except ChoiceResolvedError as exc:
            results.append(
                ChoiceGroupResult(id=review_id, result="already_resolved", reason=str(exc))
            )
            continue
        except (KeyError, ChoiceBusyError, ChoiceDecisionError, ValueError) as exc:
            reason = "not found" if isinstance(exc, KeyError) else str(exc)
            results.append(ChoiceGroupResult(id=review_id, result="failed", reason=reason))
            continue
        if job_id is None:
            settle[review.run_id] = review.profile
        results.append(
            ChoiceGroupResult(id=review_id, result="queued" if job_id else "decided", job_id=job_id)
        )
    for run_id, profile in settle.items():
        await state.supervisor.settle_run(run_id, profile)
    return ChoiceGroupDecided(results=results)


def _ai_rank(review: ChoiceReview, label: str | None) -> int | None:
    """The rank of the album's own AI suggestion with ``label`` (CHOICE-MEMORY-7)."""
    if label is None or review.ai is None:
        return None
    wanted = label.casefold()
    return next((s.rank for s in review.ai.suggestions if s.label.casefold() == wanted), None)


@router.get("/choices/{review_id}", response_model=ChoiceReview, responses=ERROR_RESPONSES)
async def get_choice(review_id: str, state: State) -> ChoiceReview:
    found = AppChoiceReviews(state.db).get(review_id)
    if found is None:
        raise not_found(f"choice review {review_id}")
    return served_choice(state, found, {})


@router.post(
    "/choices/{review_id}/decision",
    status_code=202,
    response_model=ChoiceDecided,
    responses=ERROR_RESPONSES,
)
async def decide_choice(review_id: str, body: ChoiceDecisionBody, state: State) -> ChoiceDecided:
    """Answer a choice review (S-TAGS-CHOOSE TAGS-CHOOSE-5, -6, -13): ``choose`` queues the
    job that applies the option or the custom values as one ChangeSet; ``skip`` lets the
    album go on unchanged; ``reject`` follows the step's ``on_reject``."""
    try:
        job_id = await state.supervisor.decide_choice(
            review_id,
            body.decision,
            option=body.option,
            values=body.values,
            known_name=body.known_name,
            note=body.note,
            by=DECIDER,
            ai_suggestion=body.ai_suggestion,
            different=body.different,
        )
    except KeyError:
        raise not_found(f"choice review {review_id}") from None
    except ChoiceResolvedError as exc:
        raise ApiError(409, "already_resolved", str(exc)) from None
    except ChoiceBusyError as exc:
        raise ApiError(409, "busy", str(exc)) from None
    except ChoiceDecisionError as exc:
        raise ApiError(400, "bad_request", str(exc)) from None
    except ValueError as exc:
        raise ApiError(409, "not_waiting", str(exc)) from None
    return ChoiceDecided(job_id=job_id)


@router.post(
    "/runs/{run_id}/decisions",
    status_code=202,
    response_model=JobsQueued,
    responses=ERROR_RESPONSES,
)
async def decide_run(run_id: str, body: RunDecision, state: State) -> JobsQueued:
    """Decide proposals except moves that rename library albums (REVIEW-QUEUE-7)."""
    if state.db.job_for_run(run_id) is None:
        raise not_found(f"run {run_id}")
    job_ids: list[str] = []
    for stored in AppChangeSets(state.db).for_run(run_id, "proposed"):
        if stored.changeset.library_renames():
            continue
        try:
            job = await state.supervisor.decide(
                stored.changeset.id, accept=body.decision == "accept", by=DECIDER
            )
            job_ids.append(job)
        except ValueError:  # decided meanwhile
            continue
    return JobsQueued(job_ids=job_ids)


@router.post(
    "/runs/{run_id}/undo", status_code=202, response_model=JobQueued, responses=ERROR_RESPONSES
)
async def undo_run(run_id: str, state: State, body: UndoBody = NO_UNDO_BODY) -> JobQueued:
    """Queue the undo of the run's applied changes, newest first (REVIEW-QUEUE-8,
    JOURNAL-6). The result arrives as ``job.finished`` on the run's stream. ``force``
    names moved files to undo although they changed (LIBRARY-MOVE-15)."""
    force = body.force
    try:
        job_id = await state.supervisor.undo(run_id=run_id, by=DECIDER, force=force)
    except KeyError:
        raise not_found(f"run {run_id}") from None
    except ValueError as exc:
        raise ApiError(409, "not_undoable", str(exc)) from None
    return JobQueued(job_id=job_id)


# -- import decisions (F-IMPORT-UI) ----------------------------------------------------


@router.get("/imports/{decision_id}", response_model=ImportDecision, responses=ERROR_RESPONSES)
async def get_import(decision_id: str, state: State) -> ImportDecision:
    """The full import decision (IMPORT-UI-7)."""
    decision = AppImportDecisions(state.db).get(decision_id)
    if decision is None:
        raise not_found(f"import decision {decision_id}")
    return decision


@router.post(
    "/imports/{decision_id}/decision",
    status_code=202,
    response_model=JobQueued,
    responses=ERROR_RESPONSES,
)
async def decide_import(decision_id: str, body: ImportDecisionBody, state: State) -> JobQueued:
    """Answer an import decision, once; a worker job imports the folder (IMPORT-UI-8,
    -11). The result arrives as ``job.finished`` and ``import.resolved``."""
    try:
        job_id = await state.supervisor.decide_import(
            decision_id,
            body.action,
            candidate_id=body.candidate_id,
            by=DECIDER,
            note=body.note,
            suffixes=body.suffixes,
        )
    except KeyError:
        raise not_found(f"import decision {decision_id}") from None
    except ImportResolvedError as exc:
        raise ApiError(409, "already_resolved", str(exc)) from None
    except ImportBusyError as exc:
        raise ApiError(409, "busy", str(exc)) from None
    except ValueError as exc:
        raise ApiError(400, "bad_request", str(exc)) from None
    return JobQueued(job_id=job_id)


@router.post(
    "/imports/{decision_id}/lookup",
    status_code=202,
    response_model=JobQueued,
    responses=ERROR_RESPONSES,
)
async def lookup_import(decision_id: str, body: ImportLookupBody, state: State) -> JobQueued:
    """Look the folder up again by release ids or by artist and album (IMPORT-UI-9)."""
    try:
        job_id = await state.supervisor.lookup_import(
            decision_id,
            ids=[i.strip() for i in body.ids if i.strip()],
            artist=(body.artist or "").strip() or None,
            album=(body.album or "").strip() or None,
        )
    except KeyError:
        raise not_found(f"import decision {decision_id}") from None
    except ImportResolvedError as exc:
        raise ApiError(409, "already_resolved", str(exc)) from None
    except ImportBusyError as exc:
        raise ApiError(409, "busy", str(exc)) from None
    return JobQueued(job_id=job_id)


@router.post(
    "/imports/{decision_id}/edition",
    status_code=202,
    response_model=JobQueued,
    responses=ERROR_RESPONSES,
)
async def compare_import(decision_id: str, body: ImportEditionBody, state: State) -> JobQueued:
    """Compare a duplicate decision's copies again, by the rules or with the AI
    (EDITION-COMPARE-7). The verdict lands on the decision; ``job.finished`` says when."""
    try:
        job_id = await state.supervisor.compare_import(decision_id, body.source)
    except KeyError:
        raise not_found(f"import decision {decision_id}") from None
    except ImportResolvedError as exc:
        raise ApiError(409, "already_resolved", str(exc)) from None
    except ValueError as exc:
        raise ApiError(409, "not_a_duplicate", str(exc)) from None
    return JobQueued(job_id=job_id)


# -- cleanup decisions (S-FILES-CLEANUP) ----------------------------------------------


@router.get("/cleanups/{decision_id}", response_model=CleanupDecision, responses=ERROR_RESPONSES)
async def get_cleanup(decision_id: str, state: State) -> CleanupDecision:
    """The full cleanup decision: the listing, folder and options (FILES-CLEANUP-14)."""
    decision = AppCleanupDecisions(state.db).get(decision_id)
    if decision is None:
        raise not_found(f"cleanup decision {decision_id}")
    return decision


@router.post(
    "/cleanups/{decision_id}/decision",
    status_code=202,
    response_model=CleanupDecided,
    responses=ERROR_RESPONSES,
)
async def decide_cleanup(
    decision_id: str, body: CleanupDecisionBody, state: State
) -> CleanupDecided:
    """Answer a cleanup decision, once (FILES-CLEANUP-14). ``delete`` queues a worker job
    that cleans the folder (its result arrives as ``job.finished`` and
    ``cleanup.resolved``); ``keep`` deletes nothing and lets the run go on."""
    try:
        job_id = await state.supervisor.decide_cleanup(
            decision_id, body.decision, by=DECIDER, note=body.note
        )
    except KeyError:
        raise not_found(f"cleanup decision {decision_id}") from None
    except CleanupResolvedError as exc:
        raise ApiError(409, "already_resolved", str(exc)) from None
    except CleanupBusyError as exc:
        raise ApiError(409, "busy", str(exc)) from None
    except ValueError as exc:
        raise ApiError(409, "not_waiting", str(exc)) from None
    return CleanupDecided(job_id=job_id)


# -- prune decisions (S-LIBRARY-PRUNE) ----------------------------------------------


@router.post(
    "/prunes/{decision_id}/decision",
    status_code=202,
    response_model=PruneDecided,
    responses=ERROR_RESPONSES,
)
async def decide_prune(decision_id: str, body: PruneDecisionBody, state: State) -> PruneDecided:
    """Answer a prune decision, once (LIBRARY-PRUNE-3). ``accept`` queues a worker job that
    drops the albums' library entries (files are never touched; the result arrives as
    ``job.finished`` and ``prune.resolved``); ``reject`` keeps them and lets the run go on."""
    try:
        job_id = await state.supervisor.decide_prune(
            decision_id, body.decision, by=DECIDER, note=body.note
        )
    except KeyError:
        raise not_found(f"prune decision {decision_id}") from None
    except PruneResolvedError as exc:
        raise ApiError(409, "already_resolved", str(exc)) from None
    except PruneBusyError as exc:
        raise ApiError(409, "busy", str(exc)) from None
    except ValueError as exc:
        raise ApiError(409, "not_waiting", str(exc)) from None
    return PruneDecided(job_id=job_id)


# -- move conflicts (S-LIBRARY-MOVE LIBRARY-MOVE-5a) ------------------------------------


def _move(state: State, conflict_id: str) -> MoveConflict:
    found = AppMoveConflicts(state.db).get(conflict_id)
    if found is None:
        raise not_found(f"move conflict {conflict_id}")
    return found


@router.get("/move-conflicts/{conflict_id}", response_model=MoveConflict, responses=ERROR_RESPONSES)
async def get_move_conflict(conflict_id: str, state: State) -> MoveConflict:
    return _move(state, conflict_id)


@router.post(
    "/move-conflicts/{conflict_id}/decision",
    status_code=202,
    response_model=MoveDecided,
    responses=ERROR_RESPONSES,
)
async def decide_move(conflict_id: str, body: MoveDecisionBody, state: State) -> MoveDecided:
    """``retry`` queues the worker job that renames an offered album first (``rename``) and
    plans the album again; ``fail`` fails the lane. A decided conflict: 409 from the claim."""
    found, rename = _move(state, conflict_id), body.rename
    if rename is not None and found.rename_title(rename) is None:  # EDITION-RENAMES-10
        raise ApiError(409, "not_offered", f"this card can't rename album {rename.album_id}")
    try:
        job_id = await state.supervisor.decide_move(conflict_id, body, by=DECIDER)
    except KeyError:
        raise not_found(f"move conflict {conflict_id}") from None
    except MoveResolvedError as exc:
        raise ApiError(409, "already_resolved", str(exc)) from None
    except MoveBusyError as exc:
        raise ApiError(409, "busy", str(exc)) from None
    except ValueError as exc:
        raise ApiError(409, "not_waiting", str(exc)) from None
    return MoveDecided(job_id=job_id)


def bulk_review(run_id: str, step_id: str | None, changesets: list[ChangeSet]) -> BulkReview:
    """Per-field counts of ``old -> new`` and the first samples (LIBRARY-HUB-16)."""
    pairs: dict[str, dict[str, tuple[BulkPair, int]]] = {}
    counts: dict[str, int] = {}
    for cs in changesets:
        for target in cs.targets:
            for change in target.changes:
                counts[change.field] = counts.get(change.field, 0) + 1
                key = json.dumps([change.op, change.old, change.new], sort_keys=True, default=str)
                seen = pairs.setdefault(change.field, {})
                pair, n = seen.get(
                    key, (BulkPair(op=change.op, old=change.old, new=change.new, count=0), 0)
                )
                seen[key] = (pair, n + 1)
    fields = [
        BulkField(
            field=field,
            count=counts[field],
            pairs=[
                pair.model_copy(update={"count": n})
                for pair, n in sorted(seen.values(), key=lambda pn: -pn[1])[:BULK_PAIRS]
            ],
        )
        for field, seen in sorted(pairs.items(), key=lambda fs: -counts[fs[0]])
    ]
    return BulkReview(
        run_id=run_id,
        step_id=step_id,
        total=len(changesets),
        fields=fields,
        samples=changesets[:BULK_SAMPLES],
    )


@router.get("/runs/{run_id}/changes", response_model=RunChangesPage, responses=ERROR_RESPONSES)
async def run_changes(
    run_id: str,
    state: State,
    step: Annotated[str | None, Query()] = None,
    change_state: Annotated[ChangeSetState | None, Query(alias="state")] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> RunChangesPage:
    """A page of the run's ChangeSets, oldest first, read from the app database only
    (LIBRARY-HUB-16)."""
    if state.db.job_for_run(run_id) is None:
        raise not_found(f"run {run_id}")
    total, page = AppChangeSets(state.db).for_run_page(
        run_id, state=change_state, step_id=step, offset=offset, limit=limit
    )
    busy = state.db.busy_ids() if page else set[str]()
    return RunChangesPage(
        total=total,
        offset=offset,
        items=[
            RunChange(changeset=s.changeset, state=s.state, busy=s.changeset.id in busy)
            for s in page
        ],
    )

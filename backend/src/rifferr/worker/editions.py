"""Edition verdicts for duplicate import decisions (F-EDITION-COMPARE) and the jobs of
run-scoped Edition reviews (F-EDITION-RENAMES).

Gathers one ``EditionFacts`` per copy, read-only and bounded (EDITION-COMPARE-4), and runs
the pure ``compare`` with the profile's rules (EDITION-COMPARE-6). Compare again and Ask AI
(EDITION-COMPARE-7, -8) are shared by both kinds. An Edition review's decision journals
the run album's new title and keeps the library copies' new titles as pending renames
(EDITION-RENAMES-5, -6).
"""

from __future__ import annotations

import logging
import posixpath
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from pydantic import JsonValue, TypeAdapter, ValidationError

from rifferr.appdb import AppDB, AppLanes, Job, JobState
from rifferr.appdb_editions import AppEditionReviews
from rifferr.backends.base import LibraryBackend
from rifferr.backends.edition_facts import fact_counts, folder_contents
from rifferr.core.changeset import (
    ChangeSet,
    ChangeSetAI,
    ChangeSource,
    FieldChange,
    TargetChange,
    TargetRef,
)
from rifferr.core.edition_reviews import (
    TITLE,
    EditionChoiceError,
    EditionRename,
    EditionReview,
    from_ai,
    planned_titles,
    prefill,
)
from rifferr.core.editions import (
    EDITION_TASK,
    NEW,
    EditionAI,
    EditionFacts,
    EditionRules,
    EditionRulesError,
    EditionVerdict,
    ai_input,
    compare,
    with_ai,
)
from rifferr.core.folder_facts import FolderFact
from rifferr.core.ids import new_ulid
from rifferr.core.imports import ImportDecision
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot, FieldValue, label
from rifferr.core.workflow import WorkflowLoadError, expand, load_workflow
from rifferr.edition_rules import load_rules
from rifferr.engine.changesets import EmitChange, new_changeset
from rifferr.worker.ai import WorkerAI
from rifferr.worker.gates import settle
from rifferr.workflow_calls import stored_calls

log = logging.getLogger(__name__)

Gathered = tuple[EditionRules, list[EditionFacts]]


def _new_facts(
    decision: ImportDecision, rules: EditionRules, specs: Mapping[str, FolderFact]
) -> EditionFacts:
    files, logs, notes = folder_contents(decision.path, rules)
    fields: dict[str, FieldValue] = {}
    if decision.candidates:  # the match the duplicate was found for
        c = decision.candidates[0]
        found: dict[str, FieldValue] = {
            "albumartist": c.artist,
            "album": c.album,
            "year": c.year,
            "label": c.label,
            "catalognum": c.catalognum,
            "media": c.media,
            "country": c.country,
        }
        fields = {k: v for k, v in found.items() if v not in (None, "")}
    items: list[dict[str, FieldValue]] = [
        {**i.tags, "format": i.format, "length": i.length} for i in decision.items
    ]
    if "album" not in fields and items and isinstance(items[0].get("album"), str):
        fields["album"] = items[0]["album"]
    name = posixpath.basename(decision.path.rstrip("/")) or decision.path
    return EditionFacts(
        facts=fact_counts(rules, specs, [i.path for i in decision.items]),
        copy=NEW,
        label=name,
        folder=name,
        fields=fields,
        items=items,
        files=files,
        logs=logs,
        notes=notes,
    )


def gather(
    decision: ImportDecision,
    profile_dir: Path,
    rules_path: str,
    backend: LibraryBackend,
) -> Gathered | EditionVerdict:
    """The rules and one ``EditionFacts`` per copy, the new folder first; a rules problem
    comes back as a verdict with ``error`` (EDITION-COMPARE-4, -6)."""
    specs = backend.folder_fact_specs()
    try:
        rules = load_rules(profile_dir, rules_path, specs)
    except EditionRulesError as exc:
        return EditionVerdict(error=str(exc))
    copies = [
        _new_facts(decision, rules, specs),
        *(backend.edition_facts(a, rules) for a in decision.duplicates),
    ]
    return rules, copies


def card_suffixes(edition: EditionVerdict | None) -> dict[str, str]:
    """The suffix boxes a duplicate card shows before anyone types: the rules', then any
    AI answer's (as ``suggestedSuffixes`` in EditionPanel.tsx)."""
    if edition is None:
        return {}
    out = {c.copy_id: c.suffix or "" for c in edition.copies}
    return out | {a.copy_id: a.suffix or "" for a in edition.ai or []}


def review_follows(db: AppDB, decision: ImportDecision) -> bool:
    """Whether the run's stored workflow has a run-scoped ``library.editions`` step after
    the decision's import step (EDITION-RENAMES-4). The workflow file on disk doesn't count:
    the run keeps the copy it started with."""
    run = db.job_for_run(decision.run_id)
    if run is None:
        return False
    try:
        wf, doc = load_workflow(str(run.payload.get("source", "")), "<run>")
    except WorkflowLoadError:
        return False
    steps = expand(wf, stored_calls(wf, doc, run.payload)).steps
    ids = [s.id for s in steps]
    if decision.step_id not in ids:
        return False
    return any(
        s.uses == "library.editions" and s.with_.get("scope") == "run"
        for s in steps[ids.index(decision.step_id) + 1 :]
    )


def verdict(
    decision: ImportDecision,
    profile_dir: Path,
    rules_path: str | None,
    backend: LibraryBackend,
) -> EditionVerdict | None:
    """The rules verdict for a duplicate decision; None without rules. A rules problem is
    the verdict's ``error``, never a failed decision (EDITION-COMPARE-6)."""
    if decision.kind != "duplicate" or not rules_path:
        return None
    found = gather(decision, profile_dir, rules_path, backend)
    if isinstance(found, EditionVerdict):
        return found
    rules, copies = found
    return compare(copies, rules)


# -- Compare again and Ask AI (EDITION-COMPARE-7, -8; EDITION-RENAMES-3) ----------------


async def ask_ai(
    ai: WorkerAI | None,
    copies: list[EditionFacts],
    rules: EditionRules,
    verdict: EditionVerdict,
    target: str,
    emit: EmitChange,
) -> EditionVerdict:
    """The ``edition.compare`` task's answer added to ``verdict``; a failure is the
    verdict's ``ai_error``. ``ai`` is None when no provider is set up."""
    if ai is None:
        return verdict.model_copy(update={"ai_error": "no AI provider is set up"})
    inp = ai_input(copies, rules, verdict).model_dump(mode="json", by_alias=True)
    try:
        answer = await ai.run_task(EDITION_TASK, inp, provider=None, target=target, emit=emit)
        found = [EditionAI.model_validate(a) for a in cast(list[Any], answer.value)]
    except Exception as exc:  # AIUnavailableError, a provider error, a bad answer
        log.info("edition AI for %s: %s", target, exc)
        return verdict.model_copy(update={"ai_error": str(exc) or type(exc).__name__})
    request = ChangeSetAI(task=EDITION_TASK, provider=answer.provider, input=inp)
    return with_ai(verdict, found, request)


async def compare_again(
    gathered: Callable[[], Gathered | EditionVerdict],
    before: EditionVerdict | None,
    source: object,
    ai: WorkerAI | None,
    target: str,
    emit: EmitChange,
) -> tuple[EditionVerdict, list[EditionFacts] | None]:
    """Compare the copies again by the rules, with the AI too when ``source`` is ``ai``;
    otherwise an earlier AI answer is kept. Returns the verdict and the fresh copies."""
    try:
        found = gathered()
    except Exception as exc:
        found = EditionVerdict(error=f"{type(exc).__name__}: {exc}")
    copies = None
    if isinstance(found, EditionVerdict):
        verdict = found
    else:
        rules, copies = found
        verdict = compare(copies, rules)
        if source == "ai":
            verdict = await ask_ai(ai, copies, rules, verdict, target, emit)
        elif before is not None and before.ai is not None:  # the AI answer is kept
            verdict = verdict.model_copy(update={"ai": before.ai, "ai_request": before.ai_request})
    return verdict.model_copy(update={"ai_available": ai is not None}), copies


def gather_review(review: EditionReview, profile_dir: Path, backend: LibraryBackend) -> Gathered:
    """The review's rules and its copies as the library has them now, in the review's
    order; copies gone from the library are left out (the run album must still be there)."""
    rules = load_rules(profile_dir, review.rules, backend.folder_fact_specs())
    ids = [c.copy_id for c in review.copies]
    found = {a.id: a for a in backend.query(Selection(ids=tuple(ids), scope="album"))}
    if review.album_id not in found:
        raise LookupError(f"{review.label} is no longer in the library")
    return rules, [backend.edition_facts(found[i], rules) for i in ids if i in found]


# -- Edition review jobs (EDITION-RENAMES-3, -5, -6) --------------------------------------


@dataclass(frozen=True)
class EditionJobs:
    """What the Edition review jobs need from the profile worker."""

    backend: LibraryBackend
    db: AppDB
    reviews: AppEditionReviews
    lanes: AppLanes
    emitter: Callable[[str | None, str | None], EmitChange]
    apply_now: Callable[[EmitChange, str | None], Callable[[ChangeSet], str | None]]
    finish: Callable[[Job, JobState, str | None, JsonValue], None]
    profile_dir: Callable[[], Path]
    ai: Callable[[], WorkerAI | None]


async def compare_review(w: EditionJobs, job: Job) -> None:
    """Compare again or Ask AI on a pending review. It is advice, so it claims nothing;
    the suffix boxes' prefills follow the new verdict, except where Keep both saved one."""
    review = w.reviews.get(str(job.payload.get("review_id")))
    if review is None or review.state != "pending":
        w.finish(job, "failed", "no pending edition review", None)
        return
    emit = w.emitter(review.run_id, review.step_id)
    verdict, copies = await compare_again(
        lambda: gather_review(review, w.profile_dir(), w.backend),
        review.verdict,
        job.payload.get("source"),
        w.ai(),
        review.id,
        emit,
    )
    review.verdict = verdict
    if copies is not None:
        review.copies, review.suffixes = copies, prefill(verdict) | review.kept
    w.reviews.save(review)
    result: JsonValue = {"sure": verdict.sure, "error": verdict.error, "ai_error": verdict.ai_error}
    w.finish(job, "succeeded", None, result)


_SUFFIXES = TypeAdapter(dict[str, str])
_DECIDED: Mapping[object, Any] = {"apply": "applied", "keep": "kept", "fail": "failed"}


def decide_review(w: EditionJobs, job: Job) -> None:
    """Apply renames, Keep names or Fail album, claimed when it was queued
    (EDITION-RENAMES-5). A failed Apply renames leaves the review pending, unchanged."""
    review = w.reviews.get(str(job.payload.get("review_id")))
    decision = job.payload.get("decision")
    if review is None or review.state != "pending" or decision not in _DECIDED:
        w.finish(job, "failed", "no pending edition review", None)
        return
    by = job.payload.get("by")
    decider = by if isinstance(by, str) else None
    emit = w.emitter(review.run_id, review.step_id)
    if decision == "apply":
        error = _apply(w, review, job.payload.get("suffixes"), emit, decider)
        if error is not None:
            emit("run.step.log", {"stream": "error", "line": f"{review.label}: {error}"})
            w.reviews.set_claim(review.id, None)
            w.finish(job, "failed", error, None)
            return
    review.state = _DECIDED[decision]
    review.decided_by, review.decided_at = decider, datetime.now(UTC)
    w.reviews.release(review)  # the title ChangeSet is journaled; renames saved with it
    if decision == "fail":
        for key in w.lanes.set_state(
            review.run_id, [review.album_id], "failed", only_from=("waiting",)
        ):
            data: dict[str, JsonValue] = {"key": key, "state": "failed"}
            emit("lane.finished", data | {"reason": "failed at an Edition review"})
    resolved: dict[str, JsonValue] = {"review_id": review.id, "album_id": review.album_id}
    emit("edition.resolved", resolved | {"decision": str(decision), "decided_by": decider})
    w.lanes.resolve_hold(review.run_id, review.id)
    w.finish(job, "succeeded", None, {"changeset_id": review.changeset_id})
    run_id = review.run_id
    settle(w.db, run_id, lambda type, step, d: w.emitter(run_id, step)(type, d))


def _apply(
    w: EditionJobs, review: EditionReview, raw: object, emit: EmitChange, by: str | None
) -> str | None:
    """Journal the run album's new title now, and keep the library copies' new titles on
    the review as pending renames for ``move_with`` (EDITION-RENAMES-5, -6). Titles are
    checked against the review's first: a changed one is refused. Applying again after an
    interruption finds the run album renamed already and goes on."""
    try:
        suffixes = review.suffixes if raw is None else _SUFFIXES.validate_python(raw)
        titles = planned_titles(review, suffixes)
    except (ValidationError, EditionChoiceError) as exc:
        return str(exc)
    ids = tuple(c.copy_id for c in review.copies)
    albums = {a.id: a for a in w.backend.query(Selection(ids=ids, scope="album"))}
    stored = {c.copy_id: c.fields.get(TITLE) for c in review.copies}
    for copy, new in titles.items():
        album = albums.get(copy)
        if album is None:
            return f"album {copy} is no longer in the library"
        now = album.fields.get(TITLE)
        if now != stored[copy] and not (copy == review.album_id and now == new):
            return f"{label(album)}: the title changed to {now!r} since the review was made"
    new = titles.get(review.album_id)
    album = albums.get(review.album_id)
    if new is not None and album is not None and album.fields.get(TITLE) != new:
        cs = _title_changeset(
            review, album, new, from_ai(review.verdict, album.id, suffixes[album.id])
        )
        error = w.apply_now(emit, by)(cs)
        if error is not None:
            return f"rename to {new!r}: {error}"
        review.changeset_id = cs.id
    review.renames = [
        EditionRename(
            album_id=copy,
            label=label(albums[copy]),
            old=str(stored[copy] or ""),
            new=title,
            move_step_id=review.move_with,
            ai=from_ai(review.verdict, copy, suffixes[copy]) is not None,
        )
        for copy, title in titles.items()
        if copy != review.album_id
    ]
    return None


def _title_changeset(
    review: EditionReview, album: AlbumSnapshot, title: str, ai_reason: str | None
) -> ChangeSet:
    """The run album's title ChangeSet; an AI suffix keeps its provenance (AI-CORE-18)."""
    change = FieldChange(field=TITLE, op="set", old=album.fields.get(TITLE), new=title)
    return new_changeset(
        [TargetChange(target=TargetRef(scope="album", id=album.id), changes=[change])],
        ai_reason or f"Edition review: {label(album)} -> {title}",
        id=new_ulid(),
        profile=review.profile,
        run_id=review.run_id,
        step_id=review.step_id,
        source=(
            ChangeSource(kind="ai", name=EDITION_TASK)
            if ai_reason is not None
            else ChangeSource(kind="step", name="library.editions")
        ),
        created_at=datetime.now(UTC),
        ai_input=review.verdict.ai_request if ai_reason is not None else None,
    )

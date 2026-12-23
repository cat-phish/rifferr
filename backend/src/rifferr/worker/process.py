"""The worker process: one profile, one backend, one run at a time (F-WORKER).

stdin carries ``WorkerCommand`` lines from the server, stdout carries
``WorkerMessage`` lines back (WORKER-9). The real stdout is moved to a private
file descriptor at start-up and fd 1 is pointed at stderr, so anything else that
prints (steps, beets, plugins) can't corrupt the channel.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import shutil
import sys
import threading
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, cast

import httpx
from pydantic import JsonValue, ValidationError

from rifferr.ai.http import pooled_client
from rifferr.appdb import (
    HOLDING_CHANGESETS,
    AppChangeSets,
    AppChoiceReviews,
    AppCleanupDecisions,
    AppCoverReviews,
    AppDB,
    AppDecisions,
    AppImportDecisions,
    AppJournal,
    AppLanes,
    AppMoveConflicts,
    AppPruneDecisions,
    AppRemovals,
    AppReviewGates,
    ChoiceBusyError,
    ChoiceResolvedError,
    Job,
    JobState,
)
from rifferr.appdb_batch import AppParks
from rifferr.appdb_editions import AppEditionReviews
from rifferr.backends.base import CapabilityError, LibraryBackend, QueryError, TemplateError
from rifferr.backends.loader import load_backend
from rifferr.choice_memory import favourite, load_memory, lookup, record
from rifferr.choice_rules import (
    RulesError,
    chosen_value,
    learn_rules,
    resolve_rules,
    unlearn_rules,
)
from rifferr.core.artist_variants import PendingVariantRename
from rifferr.core.changeset import (
    ChangeSet,
    ChangeSetProposal,
    ChangeSource,
    FieldChange,
    TargetChange,
    TargetRef,
)
from rifferr.core.choices import (
    CUSTOM,
    ChoiceOffer,
    ChoicePreview,
    ChoiceReview,
    LearnSettings,
    VariantChoice,
    VariantEdit,
)
from rifferr.core.covers import ART_FIELD
from rifferr.core.edition_renames import PlannedEditionRename
from rifferr.core.editions import (
    EditionVerdict,
)
from rifferr.core.ids import new_ulid
from rifferr.core.imports import (
    ImportAction,
    ImportApplyError,
    ImportDecision,
    extras_numbering,
    extras_rationale,
    merge_candidates,
)
from rifferr.core.moves import MovePlan, MoveSettings
from rifferr.core.profile import Profile, ProfileError, ProfileLoadError, Redactor
from rifferr.core.review import ReviewGate
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot, label
from rifferr.core.workflow import WorkflowLoadError, expand, load_workflow
from rifferr.credentials import ProfileSecrets, SecretResolver
from rifferr.engine import (
    Engine,
    Event,
    Run,
    RunState,
    RunValidationError,
    SecretAccess,
    StepTypeRegistry,
)
from rifferr.engine.batch import chunk_size
from rifferr.engine.batch_run import BatchEngine, Chunk
from rifferr.engine.changesets import (
    ApplyOutcome,
    EmitChange,
    SnapshotIndex,
    apply_changeset,
    build_changesets,
    current_values,
    file_changeset,
    new_changeset,
    proposed_event,
    reject_changeset,
    repropose_targets,
)
from rifferr.engine.choices import decision_actions
from rifferr.engine.events import profile_stream
from rifferr.engine.executor import format_trace
from rifferr.engine.lanes import lane_json
from rifferr.engine.recovery import recover_pending
from rifferr.engine.steps import NotifyTargets
from rifferr.engine.undo import UndoContext, UndoError, undo_entry, undo_run
from rifferr.notify import ProfileTargets, default_notifier
from rifferr.profile_store import app_db_path, config_root, load_profile
from rifferr.settings import section_hashes
from rifferr.steps import edition_moves, move_renames
from rifferr.steps.cleanup_plan import CleanupError
from rifferr.steps.files_cleanup import apply_reviewed, outcome_counts
from rifferr.steps.library_prune import drop_albums, file_exists
from rifferr.steps.registry import load_step_types
from rifferr.steps.tagscript import proposal as tagscript_proposal
from rifferr.tagscript.evaluator import run_script
from rifferr.tagscript.models import TagScript
from rifferr.trust import workflow_hash
from rifferr.worker import editions, library_renames, variants
from rifferr.worker.ai import WorkerAI
from rifferr.worker.batch_events import BatchEvents
from rifferr.worker.cleanup import busy_folders, watched_folders
from rifferr.worker.gates import (
    ReopenError,
    cancel_pending_items,
    close_choice,
    gate_albums,
    reject_gate_lanes,
    reopen_lane,
    settle,
    use_workflow,
)
from rifferr.worker.history import previous_settings, step_records
from rifferr.worker.import_undo import recover_removals, undo_import
from rifferr.worker.protocol import HEARTBEAT_INTERVAL, WorkerCommand, WorkerMessage, encode
from rifferr.workflow_calls import stored_calls

log = logging.getLogger("rifferr.worker")

Send = Callable[[WorkerMessage], None]
Commands = asyncio.Queue[WorkerCommand | None]


class Channel:
    """Thread-safe writer for worker -> server messages."""

    def __init__(self, out: BinaryIO) -> None:
        self._out = out
        self._lock = threading.Lock()
        self.closed = False

    def send(self, message: WorkerMessage) -> None:
        data = encode(message)
        with self._lock:
            if self.closed:
                return
            try:
                self._out.write(data)
                self._out.flush()
            except (BrokenPipeError, ValueError):
                self.closed = True  # server gone; stdin EOF will stop us


#: ChangeSet states that still hold a suspended run (CHANGESET-7).
HOLDING = frozenset(HOLDING_CHANGESETS)


class _ForwardSink:
    """Engine event sink that hands events to the server, which persists them (WORKER-4)."""

    def __init__(
        self,
        send: Send,
        sent: dict[str, int] | None = None,
        before_send: Callable[[Event], None] | None = None,
    ) -> None:
        self._send = send
        self.sent = sent if sent is not None else {}
        """run id -> last seq sent, for events the server may not have stored yet."""
        self._before_send = before_send

    def append(self, event: Event) -> None:
        if self._before_send is not None:
            self._before_send(event)
        self.sent[event.run_id] = max(self.sent.get(event.run_id, 0), event.seq)
        self._send(WorkerMessage(kind="event", event=event))

    def since(self, run_id: str, seq: int) -> Iterable[Event]:
        return []


class _EditionImports(AppImportDecisions):
    """Import decisions that get their edition verdict as they're stored (EDITION-COMPARE-6)."""

    def __init__(self, db: AppDB, attach: Callable[[ImportDecision], None]) -> None:
        super().__init__(db)
        self._attach = attach

    def add(self, decision: ImportDecision) -> None:
        self._attach(decision)
        super().add(decision)


class Worker:
    def __init__(
        self,
        profile: Profile,
        db: AppDB,
        registry: StepTypeRegistry,
        backend: LibraryBackend,
        send: Send,
        *,
        secrets: SecretAccess | None = None,
        idle_timeout: float | None = None,
        cancel_grace: float = 5.0,
        notify: NotifyTargets | None = None,
    ) -> None:
        self.profile = profile
        self.db = db
        self.registry = registry
        self.backend = backend
        self.send = send
        self.secrets = secrets
        self.notify = notify
        """The profile's notification targets for ``notify`` steps (S-NOTIFY)."""
        self.idle_timeout = idle_timeout
        self.cancel_grace = cancel_grace
        self._engine: Engine | None = None
        self._run: Run | None = None
        self._sent: dict[str, int] = {}
        self.journal = AppJournal(db)
        self.changesets = AppChangeSets(db)
        self.gates = AppReviewGates(db)
        self.lanes = AppLanes(db)
        self.parks = AppParks(db)  # F-BATCH-STEPS
        self.imports = _EditionImports(db, self._attach_edition)
        self.cleanups = AppCleanupDecisions(db)
        self.covers = AppCoverReviews(db)
        self.choices = AppChoiceReviews(db)
        self.moves = AppMoveConflicts(db)
        self.editions = AppEditionReviews(db)  # F-EDITION-RENAMES
        self.prunes = AppPruneDecisions(db)
        self._ai_client: httpx.AsyncClient | None = None

    @property
    def ai_client(self) -> httpx.AsyncClient:
        """One pooled AI client for the worker's life, opened on first use."""
        if self._ai_client is None:
            self._ai_client = pooled_client()
        return self._ai_client

    async def serve(self, commands: Commands) -> None:
        """Run jobs until stopped, the server goes away, or idle too long (WORKER-7)."""
        loop = asyncio.get_running_loop()
        self.send(WorkerMessage(kind="ready"))
        self.recover()
        current: asyncio.Task[None] | None = None
        stopping = False
        idle_since = loop.time()
        get: asyncio.Future[WorkerCommand | None] = asyncio.ensure_future(commands.get())
        try:
            while True:
                if current is None and not stopping:
                    job = self.db.claim_next(self.profile.name)
                    if job is not None:
                        current = asyncio.create_task(self._run_job(job))
                if current is None and stopping:
                    return
                timeout = None
                if current is None and self.idle_timeout is not None:
                    timeout = max(0.0, idle_since + self.idle_timeout - loop.time())
                waiting: set[asyncio.Future[object]] = {get}  # type: ignore[arg-type]
                if current is not None:
                    waiting.add(current)  # type: ignore[arg-type]
                done, _ = await asyncio.wait(
                    waiting, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
                )
                if not done:
                    log.info("idle for %s s, exiting", self.idle_timeout)
                    return
                if current is not None and current in done:
                    current = None
                    idle_since = loop.time()
                if get in done:
                    command = get.result()
                    get = asyncio.ensure_future(commands.get())
                    stopping = self._handle(command) or stopping
        finally:
            get.cancel()
            if current is not None:
                current.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await current
            if self._ai_client is not None:
                await self._ai_client.aclose()
                self._ai_client = None

    def _handle(self, command: WorkerCommand | None) -> bool:
        """Apply a command; return True when the worker must stop."""
        if command is None:  # stdin closed: the server is gone
            self._interrupt_current()
            return True
        if command.profile != self.profile.name:
            self.send(
                WorkerMessage(
                    kind="error",
                    message=f"worker for profile '{self.profile.name}' refused a "
                    f"'{command.kind}' command for profile '{command.profile}'",
                )
            )
            return False
        if command.kind == "stop":  # WORKER-8, -14: finish the step, resume next start
            self._interrupt_current()
            return True
        if (
            command.kind == "cancel_run"
            and self._run is not None
            and command.run_id == self._run.id
        ):
            self._cancel_current()
        return False  # start_run: the loop claims queued jobs itself

    def _interrupt_current(self) -> None:
        if self._engine is not None and self._run is not None:
            self._engine.interrupt(self._run.id)

    def _cancel_current(self) -> None:
        if self._engine is not None and self._run is not None:
            self._engine.cancel(self._run.id)

    def recover(self) -> None:
        """Settle applies a previous worker left pending (JOURNAL-3). Never writes tags."""
        try:
            settled = recover_pending(
                self.profile.name,
                journal=self.journal,
                backend=self.backend,
                store=self.changesets,
                emitter_for=self._changeset_emitter,
                now=lambda: datetime.now(UTC),
            )
        except Exception:  # a broken library must not stop the worker from serving
            log.exception("journal recovery failed")
            return
        for entry in settled:
            note = " (uncertain: needs review)" if entry.uncertain else ""
            log.warning("recovered journal entry %s: %s%s", entry.id, entry.state, note)
        if self.backend.capabilities.remove:
            try:
                for removal in recover_removals(self.db, self.backend, self.profile.name):
                    log.warning("settled interrupted album removal %s", removal)
            except Exception:
                log.exception("album removal recovery failed")

    def _current_settings(self) -> Profile:
        """``profile.yaml`` as it is now, so a run uses settings saved since the worker
        started, such as cover weights (F-COVER-PICKER open question 2). Falls back to
        the profile the worker started with when the file can't be read."""
        try:
            return load_profile(self.profile.root.parent.parent, self.profile.name)
        except (ProfileError, ProfileLoadError, OSError) as exc:
            log.warning(
                "profile %s: using the settings loaded at start: %s", self.profile.name, exc
            )
            return self.profile

    def _next_seq(self, run_id: str) -> int:
        return max(self.db.last_seq(run_id), self._sent.get(run_id, 0)) + 1

    async def _run_job(self, job: Job) -> None:
        if job.kind == "review_decision":
            self._decide(job)
            return
        if job.kind == "undo":
            self._undo(job)
            return
        if job.kind == "reopen":
            self._reopen(job)
            return
        if job.kind == "review_reject":
            self._reject_at_review(job)
            return
        if job.kind == "gate_apply":
            self._apply_gate_edits(job)
            return
        if job.kind == "manual_apply":
            self._apply_manual(job)
            return
        if job.kind == "repropose":
            self._repropose(job)
            return
        if job.kind == "import_decision":
            self._apply_import(job)
            return
        if job.kind == "import_lookup":
            self._lookup_import(job)
            return
        if job.kind == "import_edition":
            await self._edition_import(job)
            return
        if job.kind == "edition_compare":  # F-EDITION-RENAMES
            await editions.compare_review(self._edition_jobs(), job)
            return
        if job.kind == "edition_decision":
            editions.decide_review(self._edition_jobs(), job)
            return
        if job.kind == "cleanup_apply":
            self._apply_cleanup(job)
            return
        if job.kind == "import_undo":
            self._undo_import(job)
            return
        if job.kind == "cover_apply":
            self._apply_cover(job)
            return
        if job.kind == "choice_apply":
            self._apply_choice(job)
            return
        if job.kind == "move_retry":
            self._retry_move(job)
            return
        if job.kind == "prune_apply":
            self._apply_prune(job)
            return
        if job.kind == "library_remove":
            self._remove_albums(job)
            return
        if job.kind == "library_promote":
            self._promote_albums(job)
            return
        if job.kind == "batch":
            await self._run_batch(job)
            return
        payload = job.payload
        resume_after = payload.get("resume_after")
        assert resume_after is None or isinstance(resume_after, str)
        resume_at = payload.get("resume_at")  # interrupted by a shutdown (WORKER-14)
        assert resume_at is None or isinstance(resume_at, str)
        settings = self._current_settings()  # saved settings apply from here (SETTINGS-4)
        engine = self._new_engine(Engine, settings, lambda: job.run)
        try:
            run = self._create_run(engine, job, settings)
        except (WorkflowLoadError, RunValidationError) as exc:
            self._fail_unstarted(job, str(exc))
            return
        except Exception as exc:  # a bug (e.g. in a step's parameter model)
            log.exception("run %s could not be created", job.run)
            self._fail_unstarted(job, f"internal error: {type(exc).__name__}: {exc}")
            return
        self._engine, self._run = engine, run
        try:
            retried = payload.get("retried")  # LANE-RETRY-3
            await engine.execute(
                run,
                resume_after=resume_after,
                resume_at=resume_at,
                retried=[str(k) for k in retried] if isinstance(retried, list) else None,
            )
            # Normally already done by _record_run_state; this covers anything missed.
            if run.state is RunState.queued:
                pass  # interrupted: run.interrupted queued the job again (WORKER-14)
            elif run.state in (RunState.waiting_review, RunState.waiting_batch):
                assert run.suspended_after is not None
                held = (run.holds, run.gates, run.state.value)
                self.db.suspend(job.run, run.suspended_after, *held)  # type: ignore[arg-type]
            else:
                self.db.finish(job.run, run.state.value)  # type: ignore[arg-type]
                cancel_pending_items(self.db, job.run)
        except Exception as exc:  # an engine bug: still end the run cleanly
            log.exception("run %s crashed", run.id)
            # The stack goes with the error, so it outlives the server log (B-079).
            trace = format_trace(exc)
            self.db.finish(job.run, "failed", trace)
            cancel_pending_items(self.db, job.run)
            if not run.finished:
                self._send_finished(run.id, run.last_seq + 1, f"internal error: {exc}\n{trace}")
        finally:
            self._engine = self._run = None

    def _record_run_state(self, event: Event) -> None:
        """Store the job's new state before the server hears about it, so anyone who sees
        ``run.finished`` or ``run.waiting_review`` also sees the job row agree."""
        if event.type == "run.finished":
            status = event.data.get("status")
            if status in ("succeeded", "failed", "cancelled"):
                self.db.finish(event.run_id, status)  # type: ignore[arg-type]
        elif event.type == "run.interrupted":
            at = event.data.get("at")
            if isinstance(at, str):
                self.db.interrupt(event.run_id, at)
        elif event.type in ("run.waiting_review", "run.waiting_batch"):
            after, holds = event.data.get("after"), event.data.get("changesets")
            gates, state = event.data.get("gates") or [], event.type.removeprefix("run.")
            if isinstance(after, str) and isinstance(holds, list) and isinstance(gates, list):
                held = ([str(h) for h in holds], [str(g) for g in gates], state)
                self.db.suspend(event.run_id, after, *held)  # type: ignore[arg-type]

    def _new_engine[E: Engine](
        self, kind: type[E], settings: Profile, new_id: Callable[[], str]
    ) -> E:
        return kind(
            self.registry,
            _ForwardSink(self.send, self._sent, self._record_run_state),
            new_id=new_id,
            cancel_grace=self.cancel_grace,
            journal=self.journal,
            changesets=self.changesets,
            gates=self.gates,
            lanes=self.lanes,
            parks=self.parks,
            imports=self.imports,
            cleanups=self.cleanups,
            covers=self.covers,
            choices=self.choices,
            moves=self.moves,
            editions=self.editions,
            prunes=self.prunes,
            removals=AppRemovals(self.db, self.profile.name),
            ai=WorkerAI(settings, self.db, client=self.ai_client),  # C-AI-CORE, F-AI-SUGGEST
            on_files_applied=self._execute_pending_renames,
        )

    def _create_run(self, engine: Engine, job: Job, settings: Profile) -> Run:
        """The run of a ``run`` job, with the records of steps it already ran (RUN-14)."""
        payload = job.payload
        source = str(payload.get("source", ""))
        source_name = str(payload.get("source_name", "<workflow>"))
        run_vars = payload.get("vars") or {}
        assert isinstance(run_vars, dict)
        resuming = payload.get("resume_after") is not None or payload.get("resume_at") is not None
        history = self.db.events_since(job.run, 0) if resuming else []
        wf, doc = load_workflow(source, source_name)
        run = engine.create_run(
            wf,
            source.encode(),
            profile_name=self.profile.name,
            profile_vars=self.profile.vars,
            backend=self.backend,
            run_vars={str(k): str(v) for k, v in run_vars.items()},
            run_input=str(payload.get("input") or ""),
            trigger=str(payload.get("trigger") or "manual"),
            doc=doc,
            redactor=Redactor([]),
            trusted=payload.get("trusted") is True,
            work_dir=self.profile.root,
            profile_dir=self.profile.root,
            secrets=self.secrets,
            notify=self.notify,
            profile_settings=settings,
            busy=lambda: busy_folders(self.db, self.profile.name, job.run),
            watched=lambda: watched_folders(self.profile),
            imported=lambda path: self._supersede_imports(path, job.run),
            calls=stored_calls(wf, doc, payload),
            last_seq=self._next_seq(job.run) - 1 if resuming else 0,
            settings=section_hashes(settings),
            previous_settings=previous_settings(history),
        )
        if resuming:
            engine.restore_steps(run, step_records(history))
        self.db.set_step_order(job.run, [r.id for r in run.steps])  # BATCH-STEPS-11
        return run

    async def _run_batch(self, job: Job) -> None:
        """One chunk of a batch step across runs (F-BATCH-STEPS BATCH-STEPS-9, -12 to -15), then a
        resume job for each of its runs. The server's start rule queues the next chunk (-8, -9)."""
        p = job.payload
        where = (self.profile.name, str(p["workflow"]), str(p["step_id"]), str(p["params_hash"]))
        if not (parked := self.parks.eligible(where, p)):  # e.g. runs cancelled meanwhile
            return self._finish_job(job, "succeeded", result={"albums": 0})
        try:
            jobs = {x.run_id: self.db.job_for_run(x.run_id) for x in parked}
            first = jobs[parked[0].run_id]
            assert first is not None, f"run {parked[0].run_id} has no job"
            workflow, doc = load_workflow(str(first.payload.get("source", "")), where[1])
            size = chunk_size(
                expand(workflow, stored_calls(workflow, doc, first.payload)), where[2]
            )
            chunk = Chunk(
                id=str(p["batch_id"]),
                number=int(str(p.get("chunk", 1))),
                step_id=where[2],
                params=parked[0].params,
                query=parked[0].query,
                lanes=tuple((x.run_id, x.key) for x in parked[:size]),
            )
            runs = list(dict.fromkeys(r for r, _ in chunk.lanes))
            ids, settings = iter(runs), self._current_settings()
            events = BatchEvents(self._changeset_emitter(None, where[2]), self.db, where)
            events.started(chunk, parked, size)
            engine = self._new_engine(BatchEngine, settings, lambda: next(ids))
            for run_id in runs:
                run_job = jobs[run_id]
                assert run_job is not None, f"run {run_id} has no job"
                self._create_run(engine, run_job, settings)
            for run_id in await engine.run_chunk(chunk, is_live=self.parks.is_live):
                self.db.requeue(run_id)  # LANES-8: the serve loop claims it next (no-op if ended)
            events.finished(chunk, int(str(p.get("done", 0))))  # BATCH-STEPS-19
        except Exception as exc:  # a bug: the albums stay parked for a later chunk
            log.exception("batch %s failed", p.get("batch_id"))
            return self._finish_job(job, "failed", f"internal error: {type(exc).__name__}: {exc}")
        self._finish_job(job, "succeeded", result={"albums": len(chunk.lanes)})

    def _fail_unstarted(self, job: Job, error: str) -> None:
        self.db.finish(job.run, "failed", error)
        self._send_finished(job.run, self._next_seq(job.run), error)

    # -- review decisions (CHANGESET-7, -9, -13) -----------------------------------

    def _decide(self, job: Job) -> None:
        """Apply or reject one ChangeSet, then resume its run once nothing holds it."""
        payload = job.payload
        changeset_id = str(payload.get("changeset_id"))
        stored = self.changesets.get(changeset_id)
        if stored is None:
            self._finish_job(job, "failed", f"no ChangeSet {changeset_id}")
            return
        cs = stored.changeset
        by = payload.get("by")
        resolved_by = by if isinstance(by, str) else None
        accepted_raw = payload.get("accepted")
        accepted = (
            [int(i) for i in accepted_raw if isinstance(i, int)]  # pyright: ignore[reportUnknownVariableType]
            if isinstance(accepted_raw, list)
            else None
        )
        emit = self._changeset_emitter(cs.run_id, cs.step_id)
        try:
            if stored.state not in HOLDING:
                raise ValueError(f"ChangeSet {changeset_id} is already {stored.state}")
            if payload.get("decision") == "reject":
                reject_changeset(
                    changeset_id, store=self.changesets, emit=emit, resolved_by=resolved_by
                )
                if cs.run_id is not None and cs.album is not None:
                    self.choices.drop_pending_variant_renames(
                        cs.run_id, [cs.album.id], move_step_id=cs.step_id
                    )
                    self.editions.drop_renames(cs.run_id, [cs.album.id])  # EDITION-RENAMES-6
            elif stored.state == "conflicted":
                raise ValueError(
                    f"ChangeSet {changeset_id} conflicted; reject it or propose it again"
                )
            else:
                if cs.replan is not None:  # LIBRARY-MOVE-19, -20: move what the album is now
                    cs, problems = self._refresh_move(cs)
                    if problems:
                        raise ValueError("the move conflicts now: " + "; ".join(problems))
                rename_problems = [p for r in cs.variant_renames for p in r.move_problems]
                rename_problems += [p for r in cs.edition_renames for p in r.problems]
                if rename_problems:
                    raise ValueError("can't rename library albums: " + "; ".join(rename_problems))
                cs = library_renames.editions_first(self, cs, emit, resolved_by)
                outcome = apply_changeset(
                    cs,
                    backend=self.backend,
                    journal=self.journal,
                    store=self.changesets,
                    new_id=new_ulid,
                    now=lambda: datetime.now(UTC),
                    emit=emit,
                    accepted=accepted,
                    resolved_by=resolved_by,
                )
                for failure in outcome.entry.write_failures if outcome.entry else []:
                    emit(
                        "run.step.log",
                        {
                            "stream": "error",
                            "line": f"{failure.path}: tags not written: {failure.error}",
                            "target": failure.target.id,
                        },
                    )
                if cs.edition_renames and library_renames.not_moved(outcome.entry):
                    library_renames.roll_back(self, cs, resolved_by)
                if cs.files and outcome.error is not None:  # LIBRARY-MOVE-10, -19
                    self._fail_move_lane(cs, outcome.error)
                    self._finish_job(job, "failed", outcome.error)
                    if cs.run_id is not None:
                        run_id = cs.run_id
                        self.lanes.resolve_hold(run_id, cs.id)
                        settle(
                            self.db,
                            run_id,
                            lambda type, step, d: self._changeset_emitter(run_id, step)(type, d),
                        )
                    return
                if cs.variant_renames and outcome.state == "applied":  # LIBRARY-MOVE-20
                    self._execute_pending_renames(cs, emit, resolved_by)
                    self._replan_waiting(None)
        except Exception as exc:
            log.warning("review decision on %s failed: %s", changeset_id, exc)
            self._finish_job(job, "failed", f"{type(exc).__name__}: {exc}")
            return
        note = payload.get("note")
        if isinstance(note, str):
            self.changesets.set_note(changeset_id, note)
        self._finish_job(job, "succeeded")
        if cs.run_id is not None:
            self._resume_if_released(cs.run_id)

    # -- import decisions (F-IMPORT-UI) -----------------------------------------------

    def _apply_import(self, job: Job) -> None:
        """Import a decided folder, then let its lane go on (IMPORT-UI-11 .. -13)."""
        payload = job.payload
        decision_id = str(payload.get("decision_id"))
        decision = self.imports.get(decision_id)
        if decision is None:
            self._finish_job(job, "failed", f"no import decision {decision_id}")
            return
        emit = self._changeset_emitter(decision.run_id, decision.step_id)
        action = str(payload.get("action"))
        candidate_id = payload.get("candidate_id")
        if decision.kind == "duplicate" and decision.candidates:
            candidate_id = decision.candidates[0].id  # the match the duplicate was found for
        by, note = payload.get("by"), payload.get("note")
        try:
            result = self.backend.import_decided(
                Path(decision.path),
                cast(ImportAction, action),
                fingerprint=decision.fingerprint,
                candidate_id=candidate_id if isinstance(candidate_id, str) else None,
                run_id=decision.run_id,
                options=decision.options,
                set_fields=decision.set_fields,
                source_field=decision.source_field,
            )
        except Exception as exc:  # IMPORT-UI-13: stays pending, with the error
            message = (
                str(exc) if isinstance(exc, ImportApplyError) else f"{type(exc).__name__}: {exc}"
            )
            decision.error = message
            self.imports.release(decision)
            emit(
                "run.step.log",
                {"stream": "error", "line": f"import decision for {decision.path}: {message}"},
            )
            self._finish_job(job, "failed", message)
            return
        if result.questions and not result.imported:  # IMPORT-UI-21: now a duplicate question
            question = result.questions[0]
            decision.kind = question.kind
            decision.fingerprint = question.fingerprint
            decision.items = list(question.items)
            decision.candidates = list(question.candidates)
            decision.duplicates = list(question.duplicates)
            decision.error = None
            # A new question: to the bottom of the queue, not under the pointer that
            # just answered the old one (IMPORT-UI-21; author, 2026-12-03)
            decision.created_at = datetime.now(UTC)
            self._attach_edition(decision)
            self.imports.release(decision)
            emit(
                "run.step.log",
                {"stream": "stdout", "line": f"{decision.path} duplicates an album in the library"},
            )
            self._finish_job(job, "succeeded", result={"kind": question.kind})
            return
        album = result.imported[0] if result.imported else None
        if album is not None and album.id in result.extras:
            self._number_extras(decision, album, result.extras[album.id], by)
        suffixes, propose = payload.get("suffixes"), None
        if action == "keep" and album is not None and isinstance(suffixes, dict):
            given = {str(k): str(v) for k, v in suffixes.items()}
            if editions.review_follows(self.db, decision):  # EDITION-RENAMES-4: it asks later
                # Only boxes the person changed: an untouched suggestion is left to the
                # review's own verdict, so Compare again and Ask AI can still fill it.
                card = editions.card_suffixes(decision.edition)
                decision.suffixes = {
                    album.id if k == "new" else k: v
                    for k, v in given.items()
                    if v != card.get(k, "")
                }
            else:
                propose = given
        self._resolve_import(
            decision,
            cast(ImportAction, action),
            candidate_id=candidate_id if isinstance(candidate_id, str) else None,
            by=by if isinstance(by, str) else None,
            note=note if isinstance(note, str) else None,
            album=album,
        )
        if album is not None and propose is not None:  # EDITION-COMPARE-11
            self._propose_suffixes(decision, album, propose)
        self._finish_job(job, "succeeded", result={"album_id": decision.album_id})
        self._settle(decision.run_id)
        if album is not None:
            self._supersede_imports(decision.path, decision.run_id)

    def _number_extras(
        self, decision: ImportDecision, album: AlbumSnapshot, extra_ids: list[str], by: object
    ) -> None:
        """IMPORT-EXTRAS-2 .. -4: number the files the release doesn't list after its last
        track, applied at once through the journal; the reviewer chose the match."""
        emit = self._changeset_emitter(decision.run_id, decision.step_id)
        targets = extras_numbering(album, extra_ids)
        if not targets:
            return
        snapshots = SnapshotIndex()
        snapshots.add([album])
        built = build_changesets(
            ChangeSetProposal(rationale=extras_rationale(len(extra_ids)), targets=targets),
            current=None,
            snapshots=snapshots,
            make=lambda changes, why: new_changeset(
                changes,
                why,
                id=new_ulid(),
                profile=decision.profile,
                run_id=decision.run_id,
                step_id=decision.step_id,
                source=ChangeSource(kind="step", name="beets.import"),
                created_at=datetime.now(UTC),
            ),
        )
        for cs in built:
            self.changesets.add(cs)
            emit("changeset.proposed", proposed_event(cs))
            outcome = apply_changeset(
                cs,
                backend=self.backend,
                journal=self.journal,
                store=self.changesets,
                new_id=new_ulid,
                now=lambda: datetime.now(UTC),
                emit=emit,
                resolved_by=by if isinstance(by, str) else None,
            )
            if outcome.state != "applied":
                emit(
                    "run.step.log",
                    {
                        "stream": "error",
                        "line": f"numbering the files not on the release was {outcome.state}",
                    },
                )

    def _propose_suffixes(
        self, decision: ImportDecision, new: AlbumSnapshot, suffixes: dict[str, str]
    ) -> None:
        """One album-title ChangeSet per suffix, held for review, never applied here
        (EDITION-COMPARE-11). A suffix the title already ends with is left out."""
        emit = self._changeset_emitter(decision.run_id, decision.step_id)
        edition = decision.edition
        for copy, suffix in suffixes.items():
            if not suffix.strip():
                continue
            if copy == "new":
                album: AlbumSnapshot | None = new
            else:
                found = self.backend.query(Selection(ids=(copy,)))
                album = found[0] if found else None
            if album is None:
                emit(
                    "run.step.log", {"stream": "error", "line": f"album {copy} is gone; no rename"}
                )
                continue
            old = album.fields.get("album")
            title = old if isinstance(old, str) else ""
            if title.endswith(suffix):
                continue
            ai = (
                next(
                    (a for a in (edition.ai or []) if a.copy_id == copy and a.suffix == suffix),
                    None,
                )
                if edition is not None
                else None
            )
            cs = ChangeSet(
                id=new_ulid(),
                profile=decision.profile,
                run_id=decision.run_id,
                step_id=decision.step_id,
                source=ChangeSource(kind="ai", name="edition.compare")
                if ai is not None
                else ChangeSource(kind="manual", name="import-decision"),
                rationale=ai.reason if ai is not None else f"edition suffix{suffix}",
                created_at=datetime.now(UTC),
                ai_input=edition.ai_request if ai is not None and edition is not None else None,
                targets=[
                    TargetChange(
                        target=TargetRef(scope="album", id=album.id),
                        changes=[FieldChange(field="album", old=old, new=title + suffix)],
                    )
                ],
            )
            self.changesets.add(cs)
            emit("changeset.proposed", proposed_event(cs))

    def _attach_edition(self, decision: ImportDecision) -> None:
        """The rules verdict on a duplicate decision (EDITION-COMPARE-6), and the AI asked
        on its own when ``ai.editions.mode`` says so (EDITION-COMPARE-9); never raises."""
        settings = self._current_settings()  # the Settings page saves profile.yaml
        try:
            decision.edition = editions.verdict(
                decision, settings.root, settings.editions.rules, self.backend
            )
        except Exception as exc:
            log.warning("edition verdict for %s failed: %s", decision.path, exc)
            decision.edition = EditionVerdict(error=f"{type(exc).__name__}: {exc}")
        verdict = decision.edition
        if verdict is None or verdict.error is not None:
            return
        decision.edition = verdict.model_copy(update={"ai_available": settings.ai.configured})
        mode = settings.ai.editions.mode
        if settings.ai.configured and (mode == "always" or (mode == "unsure" and not verdict.sure)):
            # A job of its own: the AI never holds the lane (EDITION-COMPARE-9)
            payload: dict[str, JsonValue] = {"decision_id": decision.id, "source": "ai"}
            self.db.submit_job(decision.profile, "import_edition", payload, decision.run_id)

    async def _edition_import(self, job: Job) -> None:
        """Compare a duplicate decision's copies again by the rules, or ask the AI too
        (EDITION-COMPARE-7, -8). A failure is a note on the card, never a failed lane."""
        decision_id = str(job.payload.get("decision_id"))
        decision = self.imports.get(decision_id)
        if decision is None or decision.state != "pending" or decision.kind != "duplicate":
            self._finish_job(job, "failed", f"no pending duplicate decision {decision_id}")
            return
        settings = self._current_settings()
        rules_path = settings.editions.rules
        if not rules_path:
            self._finish_job(job, "failed", "the profile sets no editions.rules")
            return
        verdict, _ = await editions.compare_again(
            lambda: editions.gather(decision, settings.root, rules_path, self.backend),
            decision.edition,
            job.payload.get("source"),
            self._edition_ai(settings),
            decision.id,
            self._changeset_emitter(decision.run_id, decision.step_id),
        )
        fresh = self.imports.get(decision_id)
        if fresh is not None and fresh.state == "pending":
            fresh.edition = verdict
            self.imports.save(fresh)
        self._finish_job(
            job,
            "succeeded",
            result={"sure": verdict.sure, "error": verdict.error, "ai_error": verdict.ai_error},
        )

    def _edition_ai(self, settings: Profile) -> WorkerAI | None:
        return (
            WorkerAI(settings, self.db, client=self.ai_client) if settings.ai.configured else None
        )

    def _edition_jobs(self) -> editions.EditionJobs:
        return editions.EditionJobs(
            self.backend, self.db, self.editions, self.lanes, self._changeset_emitter,
            self._apply_now, self._finish_job, lambda: self._current_settings().root,
            lambda: self._edition_ai(self._current_settings()),
        )  # fmt: skip

    def _resolve_import(
        self,
        decision: ImportDecision,
        action: ImportAction,
        *,
        candidate_id: str | None,
        by: str | None,
        note: str | None,
        album: AlbumSnapshot | None,
    ) -> None:
        """Record a decided import and end or rename its lane (IMPORT-UI-12, -17)."""
        emit = self._changeset_emitter(decision.run_id, decision.step_id)
        decision.state = "skipped" if action == "skip" else "applied"
        decision.action = action
        decision.candidate_id = candidate_id
        decision.error = None
        decision.decided_by = by
        decision.decided_at = datetime.now(UTC)
        decision.note = note
        decision.album_id = album.id if album is not None else None
        self.imports.release(decision)
        data: dict[str, JsonValue] = {"decision_id": decision.id, "action": action}
        if album is not None:
            data["album_id"] = album.id
        emit("import.resolved", data)
        key = decision.lane_key
        if album is None:  # IMPORT-UI-17: a skipped album ends its lane skipped
            lanes = self.lanes.load(decision.run_id)
            for moved in self.lanes.set_state(
                decision.run_id, [key], "skipped", only_from=("waiting", "active")
            ):
                lane = lanes[moved]
                lane.state, lane.position, lane.holds = "skipped", None, []
                emit("lane.finished", lane_json(lane))
        else:
            self.lanes.rename(decision.run_id, key, album.id, label(album))  # LANES-14
            self.lanes.resolve_hold(decision.run_id, decision.id)

    def _settle(self, run_id: str) -> None:
        settle(
            self.db,
            run_id,
            lambda type, step, d: self._changeset_emitter(run_id, step)(type, d),
        )

    def _supersede_imports(self, path: str, run_id: str) -> None:
        """IMPORT-UI-19: ``run_id`` imported the folder ``path``, so other runs' pending,
        unclaimed decisions for that same folder are stale. Skip them."""
        folder = Path(path)
        for old in self.imports.pending(profile=self.profile.name):
            if old.run_id == run_id or Path(old.path) != folder:
                continue
            if self.imports.claimed(old.id):  # a person is answering it right now
                continue
            self._resolve_import(
                old,
                "skip",
                candidate_id=None,
                by="rifferr",
                note=f"superseded: run {run_id} imported this folder",
                album=None,
            )
            self._settle(old.run_id)

    def _apply_cleanup(self, job: Job) -> None:
        """Clean a folder a person (or the timeout) chose Delete for (FILES-CLEANUP-14)."""
        payload = job.payload
        decision_id = str(payload.get("decision_id"))
        decision = self.cleanups.get(decision_id)
        if decision is None:
            self._finish_job(job, "failed", f"no cleanup decision {decision_id}")
            return
        emit = self._changeset_emitter(decision.run_id, decision.step_id)
        by, note = payload.get("by"), payload.get("note")
        try:
            outcome = apply_reviewed(
                decision,
                self.backend,
                busy_folders(self.db, self.profile.name, decision.run_id),
                decision.run_id,
                watched_folders(self.profile),
            )
        except Exception as exc:  # the folder isn't safe any more: nothing was removed
            message = str(exc) if isinstance(exc, CleanupError) else f"{type(exc).__name__}: {exc}"
            emit(
                "run.step.log",
                {"stream": "error", "line": f"cleanup of {decision.path}: {message}"},
            )
            result: dict[str, int] = {"failed": 1}
        else:
            for stream, line in outcome.lines:
                emit("run.step.log", {"stream": stream, "line": line})
            result = {k: int(v) for k, v in outcome_counts(outcome).items()}
        decision.state = "deleted"
        decision.decided_by = by if isinstance(by, str) else None
        decision.decided_at = datetime.now(UTC)
        decision.note = note if isinstance(note, str) else None
        decision.result = result
        self.cleanups.release(decision)
        emit(
            "cleanup.resolved",
            {
                "decision_id": decision.id,
                "decision": "delete",
                "decided_by": decision.decided_by,
                "result": cast(dict[str, JsonValue], dict(result)),
            },
        )
        # FILES-CLEANUP-14: the held lanes go on as after keep; failures are in the log
        # and the decision's result.
        self.lanes.resolve_hold(decision.run_id, decision.id)
        self._finish_job(job, "succeeded", result=cast(dict[str, JsonValue], dict(result)))
        settle(
            self.db,
            decision.run_id,
            lambda type, step, d: self._changeset_emitter(decision.run_id, step)(type, d),
        )

    def _apply_prune(self, job: Job) -> None:
        """Drop the albums a person accepted (LIBRARY-PRUNE-3 .. -6), then let the held
        lane go on."""
        payload = job.payload
        decision_id = str(payload.get("decision_id"))
        decision = self.prunes.get(decision_id)
        if decision is None:
            self._finish_job(job, "failed", f"no prune decision {decision_id}")
            return
        emit = self._changeset_emitter(decision.run_id, decision.step_id)
        by, note = payload.get("by"), payload.get("note")
        try:
            dropped = drop_albums(
                self.backend,
                AppRemovals(self.db, self.profile.name),
                decision.run_id,
                [a.album_id for a in decision.albums],
                file_exists(self.backend.library_dirs()),
            )
        except Exception as exc:  # the library couldn't be read: nothing was dropped
            emit("run.step.log", {"stream": "error", "line": f"prune: {type(exc).__name__}: {exc}"})
            result = {"removed": [], "skipped": [], "failed": [a.album_id for a in decision.albums]}
        else:
            for stream, line in dropped.lines:
                emit("run.step.log", {"stream": stream, "line": line})
            result = {
                "removed": dropped.removed,
                "skipped": dropped.skipped,
                "failed": dropped.failed,
            }
        decision.state = "accepted"
        decision.decided_by = by if isinstance(by, str) else None
        decision.decided_at = datetime.now(UTC)
        decision.note = note if isinstance(note, str) else None
        decision.result = result
        self.prunes.release(decision)
        counts: dict[str, JsonValue] = {k: len(v) for k, v in result.items()}
        emit(
            "prune.resolved",
            {
                "decision_id": decision.id,
                "decision": "accept",
                "decided_by": decision.decided_by,
                "result": counts,
            },
        )
        self.lanes.resolve_hold(decision.run_id, decision.id)
        self._finish_job(job, "succeeded", result=counts)
        settle(
            self.db,
            decision.run_id,
            lambda type, step, d: self._changeset_emitter(decision.run_id, step)(type, d),
        )

    def _apply_cover(self, job: Job) -> None:
        """Apply the reviewed cover through the journal, then resume its lane."""
        payload = job.payload
        review_id = str(payload.get("review_id"))
        review = self.covers.get(review_id)
        if review is None:
            self._finish_job(job, "failed", f"no cover review {review_id}")
            return
        sha = str(payload.get("sha256"))
        by = payload.get("by")
        emit = self._changeset_emitter(review.run_id, review.step_id)
        ref = TargetRef(scope="album", id=review.album_id)
        try:
            (album,) = self.backend.query(Selection(ids=(review.album_id,)))
            old = album.fields.get(ART_FIELD)
            rationale = payload.get("rationale")
            src = payload.get("art_source")
            change = FieldChange(
                field=ART_FIELD, old=old, new=sha, art_source=src if isinstance(src, str) else None
            )
            cs = ChangeSet(
                id=new_ulid(),
                profile=review.profile,
                run_id=review.run_id,
                step_id=review.step_id,
                source=ChangeSource(kind="step", name="covers.search"),
                rationale=rationale if isinstance(rationale, str) else None,
                created_at=datetime.now(UTC),
                targets=[TargetChange(target=ref, changes=[change])],
            )
            self.changesets.add(cs)
            emit("changeset.proposed", proposed_event(cs))
            outcome = apply_changeset(
                cs,
                backend=self.backend,
                journal=self.journal,
                store=self.changesets,
                new_id=new_ulid,
                now=lambda: datetime.now(UTC),
                emit=emit,
                resolved_by=by if isinstance(by, str) else None,
            )
        except Exception as exc:  # the album is gone, or the library refused: still waiting
            log.warning("cover review %s: applying failed: %s", review_id, exc)
            self.covers.set_claim(review_id, None)
            message = f"{type(exc).__name__}: {exc}"
            emit("run.step.log", {"stream": "error", "line": f"{review.label}: cover: {message}"})
            self._finish_job(job, "failed", message)
            return
        if outcome.state != "applied":
            self.covers.set_claim(review_id, None)
            self._finish_job(job, "failed", f"the cover change was {outcome.state}")
            return
        review.state = "chosen"
        review.chosen = sha
        review.decided_by = by if isinstance(by, str) else None
        review.decided_at = datetime.now(UTC)
        self.covers.release(review)
        emit(
            "cover.resolved",
            {
                "review_id": review.id,
                "album_id": review.album_id,
                "decision": "choose",
                "decided_by": review.decided_by,
                "sha256": sha,
                "changeset_id": cs.id,
            },
        )
        self.lanes.resolve_hold(review.run_id, review.id)
        self._finish_job(job, "succeeded", result={"changeset_id": cs.id, "sha256": sha})
        settle(
            self.db,
            review.run_id,
            lambda type, step, d: self._changeset_emitter(review.run_id, step)(type, d),
        )

    def _apply_choice(self, job: Job) -> None:
        """Apply what a person chose at a choice review (TAGS-CHOOSE-5): the option's actions (or
        the custom values) run again on the album's current values and become one ChangeSet, applied
        through the journal at once (the choice was the review); then the album's lane goes on.
        ``learn`` and "This is one artist" also update a rules file (TAGS-CHOOSE-10, -13)."""
        payload = job.payload
        review_id = str(payload.get("review_id"))
        review = self.choices.get(review_id)
        if review is None:
            self._finish_job(job, "failed", f"no choice review {review_id}")
            return
        by = payload.get("by")
        decided_by = by if isinstance(by, str) else None
        note = payload.get("note")
        note = note if isinstance(note, str) and note.strip() else None
        decision = payload.get("decision")
        if decision in ("skip", "reject"):  # queued while the run was busy (TAGS-CHOOSE-3a)

            def emit_run(type: str, step: str | None, d: dict[str, JsonValue]) -> None:
                self._changeset_emitter(review.run_id, step)(type, d)

            close_choice(
                self.db,
                review,
                "skip" if decision == "skip" else "reject",
                by=decided_by,
                note=note,
                at=datetime.now(UTC),
                emit=emit_run,
            )
            self._finish_job(job, "succeeded")
            settle(self.db, review.run_id, emit_run)
            return
        option = payload.get("option")
        raw_values = payload.get("values")
        values = cast(dict[str, Any], raw_values) if isinstance(raw_values, dict) else None
        known_name = payload.get("known_name") is True
        from_ai = _ai_source(review, payload.get("ai_suggestion"))
        emit = self._changeset_emitter(review.run_id, review.step_id)
        changeset_id: str | None = None
        learned: list[str] = []
        borrowed = payload.get("borrowed")
        grouped_by = payload.get("grouped_by")
        grouped = f", grouped by {grouped_by}" if isinstance(grouped_by, str) else ""
        try:
            if isinstance(borrowed, dict):  # CHOICE-GROUPS-6: an option this album lacks
                label = str(borrowed.get("label"))
                raw_actions = borrowed.get("actions")
                actions = (
                    [cast(dict[str, Any], a) for a in raw_actions if isinstance(a, dict)]
                    if isinstance(raw_actions, list)
                    else []
                )
            else:
                label, actions = decision_actions(
                    review,
                    option=option if isinstance(option, str) else None,
                    values=values,
                    known_name=known_name,
                    escape=self.backend.escape_template,
                )
            offer = review.option(option) if isinstance(option, str) else None
            variants.check_choosable(offer)  # ARTIST-VARIANTS-12b
            variant = offer.variant if offer is not None and not known_name else None
            if variant is not None:
                variant = variants.picked(variant, payload.get("different"))
            remembers = (
                review.known_name_value
                if known_name
                else (offer.remembers if offer is not None else None)
            )
            if remembers is not None:  # TAGS-CHOOSE-13
                learned.append(self.backend.add_artist_name(remembers))
            (album,) = self.backend.query(Selection(ids=(review.album_id,)))
            if actions:
                script = TagScript.model_validate({"idempotence": "off", "actions": actions})
                result = run_script(script, album, self.backend)
                if result.error is not None:
                    raise ValueError(str(result.error))
                made = tagscript_proposal(result, review.step_id)
                if made is not None:
                    snapshots = SnapshotIndex()
                    snapshots.add([album])
                    rationale = f"{label} ({from_ai}chosen in review{grouped})" + (
                        f": {note}" if note else ""
                    )  # AI-SUGGEST-6: says when the choice was an AI suggestion
                    built = build_changesets(
                        made.model_copy(update={"rationale": rationale}),
                        current=None,
                        snapshots=snapshots,
                        make=lambda targets, why: new_changeset(
                            targets,
                            why,
                            id=new_ulid(),
                            profile=review.profile,
                            run_id=review.run_id,
                            step_id=review.step_id,
                            source=ChangeSource(kind="step", name="tags.choose"),
                            created_at=datetime.now(UTC),
                        ),
                    )
                    for cs in built:
                        self.changesets.add(cs)
                        emit("changeset.proposed", proposed_event(cs))
                        outcome = apply_changeset(
                            cs,
                            backend=self.backend,
                            journal=self.journal,
                            store=self.changesets,
                            new_id=new_ulid,
                            now=lambda: datetime.now(UTC),
                            emit=emit,
                            resolved_by=decided_by,
                        )
                        if outcome.state != "applied":
                            raise ValueError(f"the change was {outcome.state}")
                        changeset_id = cs.id
            vctx = self._variant_context(review, emit, decided_by)
            edits: list[VariantEdit] = []
            if variant is not None:  # F-ARTIST-VARIANTS
                if variant.kind == "rename":
                    # ARTIST-VARIANTS-12h: defer library renames & memory writes to move_with.
                    existing = self.choices.pending_variant_renames(self.profile.name)
                    duplicate = any(
                        r.id != review.id
                        and (opt := r.option(r.chosen) if r.chosen else None) is not None
                        and opt.variant is not None
                        and opt.variant.kind == "rename"
                        and (opt.variant.field, opt.variant.old, opt.variant.new)
                        == (variant.field, variant.old, variant.new)
                        for r in existing
                    )
                    if duplicate:
                        learned.append(
                            f"rename of {variant.old!r} to {variant.new!r} is already queued "
                            "by another album"
                        )
                    else:
                        review.variant_rename_state = "pending"
                        review.variant_rename_step_id = variant.move_step_id
                        where = variant.move_step_id or "library.move"
                        learned.append(
                            f"queued rename of {len(variant.album_ids)} library album(s) for "
                            f"{where}"
                        )
                else:
                    edits += variants.remember(vctx, variant, self.backend.artist_variant_rules())
                    if variant.kind != "different":
                        edits += variants.carry(vctx, review, variant.old, variant.new)
            elif option == CUSTOM and review.variant_field and review.variant_value:
                typed = (values or {}).get(review.variant_field)
                if isinstance(typed, str) and typed.strip():  # ARTIST-VARIANTS-12e
                    edits += variants.carry(vctx, review, review.variant_value, typed.strip())
            review.variant_edits = edits
            learned += [_edit_line(e) for e in edits]
            unmatched = payload.get("learn_unmatched")
            fallback = offer is not None and offer.key.startswith("f")  # B-234
            learn = review.learn if payload.get("learn") is not False and not known_name else None
            if learn is not None and (option == CUSTOM or fallback or isinstance(unmatched, list)):
                if isinstance(unmatched, list):  # CHOICE-GROUPS-8: the group's union, once
                    learn = learn.model_copy(update={"unmatched": [str(v) for v in unmatched]})
                value = (
                    (values or {}).get(learn.target)
                    if option == CUSTOM
                    else chosen_value(actions, learn.target, label)
                )
                path = resolve_rules(self.profile.root, learn.rules_file)
                lines, review.learned_rules = learn_rules(path, learn, value)
                learned += lines
        except Exception as exc:  # the album is gone, or the library refused: still waiting
            log.warning("choice review %s: applying failed: %s", review_id, exc)
            self.choices.set_claim(review_id, None)
            message = f"{type(exc).__name__}: {exc}"
            emit("run.step.log", {"stream": "error", "line": f"{review.label}: choice: {message}"})
            self._finish_job(job, "failed", message)
            return
        if review.remember is not None and not (offer and offer.no_change):  # CHOICE-SCOPE-2
            remembered = _remember_label(review, label, option, values)
            line = self._remember(review, remembered, +1)
            if line is not None:
                learned.append(line)
                review.remembered = remembered
        review.state = "chosen"
        review.chosen = "known_name" if known_name else str(option)
        review.decided_by = decided_by
        review.decided_at = datetime.now(UTC)
        review.note = note
        review.changeset_id = changeset_id
        review.learned = "; ".join(learned) or None
        self.choices.release(review)
        for line in learned:
            emit("run.step.log", {"stream": "info", "line": f"{review.label}: {line}"})
        emit(
            "choice.resolved",
            {
                "review_id": review.id,
                "album_id": review.album_id,
                "decision": "choose",
                "option": review.chosen,
                "label": label,
                "decided_by": decided_by,
                "changeset_id": changeset_id,
                "learned": review.learned,
            },
        )
        self.lanes.resolve_hold(review.run_id, review.id)
        self._refresh_pending_choices(review, variant=variant, job_id=job.id)
        result_data: dict[str, JsonValue] = {
            "changeset_id": changeset_id,
            "learned": review.learned,
        }
        self._finish_job(job, "succeeded", result=result_data)
        settle(
            self.db,
            review.run_id,
            lambda type, step, d: self._changeset_emitter(review.run_id, step)(type, d),
        )

    def _refresh_pending_choices(
        self, decided: ChoiceReview, *, variant: VariantChoice | None, job_id: str
    ) -> None:
        """Live-refresh other unclaimed pending choice reviews in the same profile when a decision
        records memory or resolves an artist variant (CHOICE-MEMORY-5a, ARTIST-VARIANTS-12h)."""
        if decided.remember is not None and decided.remembered is not None:
            self._refresh_pending_memory(decided)
        if variant is not None:
            self._refresh_pending_variants(decided, variant, job_id)

    def _refresh_pending_memory(self, decided: ChoiceReview) -> None:
        """CHOICE-MEMORY-5a: update other unclaimed pending reviews for the same remember
        file & value with the new counts, total, and preselected favourite."""
        rem = decided.remember
        assert rem is not None
        try:
            path = resolve_rules(self.profile.root, rem.file, must_exist=False)
            memory = load_memory(path)
        except (RulesError, OSError):
            return
        for other in self.choices.pending_unclaimed(self.profile.name):
            if other.id == decided.id or other.remember is None:
                continue
            if (
                other.remember.file != rem.file
                or other.remember.value.casefold() != rem.value.casefold()
            ):
                continue
            counts = dict(lookup(memory, other.remember.value))
            # Include read-only fallback counts from any pending rename on `other`'s lane.
            for pr in self.choices.pending_variant_renames(
                self.profile.name, run_id=other.run_id, album_id=other.album_id
            ):
                po = pr.option(pr.chosen) if pr.chosen else None
                pv = po.variant if po is not None else None
                if (
                    pv is not None
                    and pv.kind == "rename"
                    and pv.field == other.remember.by
                    and pv.new.casefold() == other.remember.value.casefold()
                    and pv.old.casefold() != other.remember.value.casefold()
                ):
                    for lbl, n in lookup(memory, pv.old).items():
                        counts[lbl] = counts.get(lbl, 0) + n
            if not counts:
                continue
            options = list(other.options)
            taken = {o.label for o in options}
            missing = [name for name in counts if name not in taken]
            if missing and other.remember.field is not None:
                found = self.backend.query(Selection(ids=(other.album_id,)))
                if found:
                    album = found[0]
                    field = other.remember.field
                    is_list = isinstance(album.fields.get(field), list)
                    if not is_list:
                        try:
                            is_list = isinstance(self.backend.coerce(field, "a"), list)
                        except (ValueError, TypeError):
                            is_list = False
                    for name in missing:
                        text = self.backend.escape_template(name)
                        val: Any = [text] if is_list else text
                        actions: list[dict[str, Any]] = [{"set": {field: val}}]
                        script = TagScript.model_validate(
                            {"idempotence": "off", "actions": actions}
                        )
                        res = run_script(script, album, self.backend)
                        if res.error is not None:
                            continue
                        options.append(
                            ChoiceOffer(
                                key=f"m{len(options)}",
                                label=name,
                                actions=actions,
                                preview=[
                                    ChoicePreview(
                                        target=d.target,
                                        field=d.field,
                                        before=d.before,
                                        after=d.after,
                                        deleted=d.deleted,
                                    )
                                    for d in res.diffs()
                                ],
                                current=not res.diffs(),
                            )
                        )
            options = [o.model_copy(update={"remembered": counts.get(o.label, 0)}) for o in options]
            other.options = options
            other.remember = other.remember.model_copy(update={"total": sum(counts.values())})
            best = favourite(counts)
            other.suggested = next((o.key for o in options if o.label == best), other.suggested)
            self.choices.update_pending(other)

    def _refresh_pending_variants(
        self, decided: ChoiceReview, variant: VariantChoice, job_id: str
    ) -> None:
        """ARTIST-VARIANTS-12h: live-refresh other unclaimed pending artist-variants cards
        after a decision (preferred preselection, queued rename deduplication, different)."""
        rules = self.backend.artist_variant_rules()
        if rules is None:
            return
        vmem = self.backend.variant_memory()
        runs_to_settle: set[str] = set()
        for other in self.choices.pending_unclaimed(self.profile.name):
            if other.id == decided.id or other.variant_field != decided.variant_field:
                continue
            if variant.kind == "use":
                pref_key = rules.key(variant.new)
                spelling = variant.new
                match = next(
                    (
                        o.key
                        for o in other.options
                        if o.variant is not None
                        and o.variant.kind in ("use", "rename")
                        and rules.key(o.variant.new) == pref_key
                        and o.variant.new == spelling
                    ),
                    None,
                )
                if match is not None:
                    other.options = [
                        o.model_copy(update={"remembered": 1 if o.key == match else 0})
                        if o.variant is not None
                        and o.variant.kind in ("use", "rename")
                        and rules.key(o.variant.new) == pref_key
                        else o
                        for o in other.options
                    ]
                    other.suggested = match
                    self.choices.update_pending(other)
                continue
            kept: list[ChoiceOffer] = []
            changed = False
            if variant.kind == "rename":
                for o in other.options:
                    ov = o.variant
                    if ov is None:
                        kept.append(o)
                        continue
                    if ov.kind == "use" and (ov.field, ov.new, ov.old) == (
                        variant.field,
                        variant.old,
                        variant.new,
                    ):
                        changed = True
                        continue
                    if (
                        ov.kind == "rename"
                        and ov.field == variant.field
                        and (
                            ov.old == variant.old or (ov.old, ov.new) == (variant.new, variant.old)
                        )
                    ):
                        changed = True
                        continue
                    if ov.kind == "different":
                        pairs = [p for p in ov.pairs if set(p) != {variant.old, variant.new}]
                        if len(pairs) != len(ov.pairs):
                            changed = True
                            if not pairs:
                                continue
                            o = o.model_copy(
                                update={
                                    "variant": ov.model_copy(
                                        update={
                                            "pairs": pairs,
                                            "new": ", ".join(p[1] for p in pairs),
                                        }
                                    )
                                }
                            )
                    kept.append(o)
                release_note = f"rename of {variant.old!r} to {variant.new!r} already queued"
            else:  # variant.kind == "different"
                for o in other.options:
                    ov = o.variant
                    if ov is None:
                        kept.append(o)
                        continue
                    if ov.kind in ("use", "rename") and vmem.is_different(ov.old, ov.new, rules):
                        changed = True
                        continue
                    if ov.kind == "different":
                        pairs = [p for p in ov.pairs if not vmem.is_different(p[0], p[1], rules)]
                        if len(pairs) != len(ov.pairs):
                            changed = True
                            if not pairs:
                                continue
                            o = o.model_copy(
                                update={
                                    "variant": ov.model_copy(
                                        update={
                                            "pairs": pairs,
                                            "new": ", ".join(p[1] for p in pairs),
                                        }
                                    )
                                }
                            )
                    kept.append(o)
                release_note = "marked as different artists"
            if not changed:
                continue
            remaining = [o for o in kept if o.variant is not None and o.variant.kind != "different"]
            if not remaining:
                try:
                    claimed = self.choices.claim(other.id, f"auto:{job_id}")
                except (KeyError, ChoiceResolvedError, ChoiceBusyError):
                    continue

                def emit_other(
                    type: str, step: str | None, d: dict[str, JsonValue], rid: str = claimed.run_id
                ) -> None:
                    self._changeset_emitter(rid, step)(type, d)

                close_choice(
                    self.db,
                    claimed,
                    "skip",
                    by="rifferr",
                    note=release_note,
                    at=datetime.now(UTC),
                    emit=emit_other,
                )
                if claimed.run_id != decided.run_id:
                    runs_to_settle.add(claimed.run_id)
            else:
                other.options = kept
                if other.suggested not in {o.key for o in kept}:
                    other.suggested = None
                self.choices.update_pending(other)
        for rid in runs_to_settle:
            settle(
                self.db,
                rid,
                lambda type, step, d, r=rid: self._changeset_emitter(r, step)(type, d),
            )

    def _remember(self, review: ChoiceReview, label: str, delta: int) -> str | None:
        """Count a decision in the step's remember file, or take it back (CHOICE-MEMORY-4).
        A file that can't be written is logged; the decision itself stands."""
        remember = review.remember
        assert remember is not None
        try:
            path = resolve_rules(self.profile.root, remember.file, must_exist=False)
            return record(path, remember.value, label, delta)
        except (RulesError, OSError) as exc:
            log.warning("choice review %s: remember file: %s", review.id, exc)
            emit = self._changeset_emitter(review.run_id, review.step_id)
            emit("run.step.log", {"stream": "error", "line": f"{review.label}: {exc}"})
            return None

    def _forget(self, run_id: str, album: str | None, steps: set[str] | None) -> None:
        """Take back what undone decisions remembered (CHOICE-MEMORY-4, ARTIST-VARIANTS-12e,
        -12h): one album's from ``steps`` on, or (``None``) every one in the run."""
        self.editions.drop_renames(run_id, None if album is None else [album], steps=steps)
        for review in self.choices.chosen(run_id, album):
            step_in = steps is None or review.step_id in steps
            move_in = steps is None or (
                review.variant_rename_step_id is not None and review.variant_rename_step_id in steps
            )
            if step_in or move_in:
                changed = False
                if review.variant_edits and (step_in or review.variant_rename_state == "applied"):
                    emit = self._changeset_emitter(review.run_id, review.step_id)
                    variants.undo(self._variant_context(review, emit, None), review.variant_edits)
                    review.variant_edits = []
                    changed = True
                if review.variant_rename_state is not None:
                    if step_in:
                        review.variant_rename_state = "dropped"
                        review.variant_rename_changeset_id = None
                        review.variant_rename_applied_ids = []
                        changed = True
                    elif move_in and review.variant_rename_state == "applied":
                        review.variant_rename_state = "pending"
                        review.variant_rename_changeset_id = None
                        review.variant_rename_applied_ids = []
                        changed = True
                if step_in and review.learned_rules and review.learn is not None:  # B-234
                    self._unlearn(review, review.learn)
                    changed = True
                if changed:
                    self.choices.release(review)
            if not step_in or review.remembered is None:
                continue
            if self._remember(review, review.remembered, -1) is not None:
                review.remembered = None
                self.choices.release(review)

    def _unlearn(self, review: ChoiceReview, learn: LearnSettings) -> None:
        """Remove the rules an undone decision learned (B-234), logged on its run."""
        emit = self._changeset_emitter(review.run_id, review.step_id)
        try:
            path = resolve_rules(self.profile.root, learn.rules_file)
            for line in unlearn_rules(path, learn.target, review.learned_rules):
                emit("run.step.log", {"stream": "info", "line": f"{review.label}: {line}"})
        except (RulesError, OSError) as exc:
            emit("run.step.log", {"stream": "error", "line": f"{review.label}: {exc}"})
        review.learned_rules = []

    def _execute_pending_renames(
        self, cs: ChangeSet, emit: EmitChange, resolved_by: str | None
    ) -> None:
        """Execute deferred library renames attached to an applied ``library.move``
        FileChangeSet (ARTIST-VARIANTS-12h, LIBRARY-MOVE-20)."""
        settings = MoveSettings.model_validate(cs.replan) if cs.replan is not None else None
        exclude_album_id = cs.album.id if cs.album is not None else None
        for pending in cs.variant_renames:
            review = self.choices.get(pending.review_id)
            if review is None or review.variant_rename_state != "pending":
                continue
            offer = review.option(review.chosen) if review.chosen else None
            v = offer.variant if offer is not None else None
            if v is None or v.kind != "rename":
                continue
            vctx = self._variant_context(review, emit, resolved_by)
            applied_ids = variants.rename(
                vctx,
                review,
                v,
                step_id=cs.step_id,
                move_settings=settings or v.move_settings,
                exclude_album_id=exclude_album_id,
            )
            edits = variants.remember(
                vctx, v, self.backend.artist_variant_rules()
            ) + variants.carry(vctx, review, v.old, v.new)
            review.variant_edits = edits
            review.variant_rename_state = "applied"
            review.variant_rename_changeset_id = cs.id
            review.variant_rename_applied_ids = applied_ids
            self.choices.release(review)
            for edit in edits:
                emit(
                    "run.step.log",
                    {"stream": "info", "line": f"{review.label}: {_edit_line(edit)}"},
                )

    def _live_entries(self, changeset_id: str) -> list[str]:
        """Journal entries of ``changeset_id`` that applied and aren't undone, oldest first."""
        return [
            je.id
            for je in self.journal.for_changeset(changeset_id)
            if je.state in ("applied", "partial") and je.undone_by is None
        ]

    def _variant_context(
        self, review: ChoiceReview, emit: Callable[[str, dict[str, JsonValue]], None],
        decided_by: str | None,
    ) -> variants.VariantContext:  # fmt: skip
        def log_line(stream: str, line: str) -> None:
            emit("run.step.log", {"stream": stream, "line": f"{review.label}: {line}"})

        apply = self._apply_now(emit, decided_by)
        return variants.VariantContext(
            backend=self.backend, profile_root=self.profile.root, apply=apply, log=log_line
        )

    def _apply_now(
        self, emit: Callable[[str, dict[str, JsonValue]], None], decided_by: str | None
    ) -> Callable[[ChangeSet], str | None]:
        """Apply a ChangeSet through the journal now; returns why it didn't fully apply."""

        def apply(cs: ChangeSet) -> str | None:
            self.changesets.add(cs)
            emit("changeset.proposed", proposed_event(cs))
            outcome = apply_changeset(
                cs,
                backend=self.backend,
                journal=self.journal,
                store=self.changesets,
                new_id=new_ulid,
                now=lambda: datetime.now(UTC),
                emit=emit,
                resolved_by=decided_by,
            )
            if outcome.error is not None:
                return outcome.error
            return None if outcome.state == "applied" else f"the change was {outcome.state}"

        return apply

    def _renamed_targets(self, run_id: str, album: str) -> set[str]:
        """Library albums (and items) a variant rename of this album's decisions changed,
        so sending the album back undoes them too (ARTIST-VARIANTS-12c)."""
        ids: list[str] = []
        for review in self.choices.chosen(run_id, album):
            offer = review.option(review.chosen) if review.chosen else None
            if offer is not None and offer.variant is not None and offer.variant.kind == "rename":
                ids += offer.variant.album_ids
        ids += [r.album_id for e in self.editions.applied(run_id, album) for r in e.renames]
        out = set(ids)
        if ids:
            for found in self.backend.query(Selection(scope="album", ids=tuple(ids))):
                out.update(item.id for item in found.items)
        return out

    def _retry_move(self, job: Job) -> None:
        """Plan a conflicted album again with its step's settings (LIBRARY-MOVE-5a). Still
        conflicted: it stays in the queue. Otherwise its FileChangeSet is applied at once
        (the retry was the review) and the album's lane goes on."""
        conflict_id = str(job.payload.get("conflict_id"))
        conflict = self.moves.get(conflict_id)
        if conflict is None:
            self._finish_job(job, "failed", f"no move conflict {conflict_id}")
            return
        by = job.payload.get("by")
        decider = by if isinstance(by, str) else None
        emit = self._changeset_emitter(conflict.run_id, conflict.step_id)
        settings = conflict.settings

        def log_line(stream: str, line: str) -> None:
            emit("run.step.log", {"stream": stream, "line": f"{conflict.label}: {line}"})

        open_albums = self.lanes.open_albums(conflict.run_id) - {conflict.album_id}
        apply, rename = self._apply_now(emit, decider), job.payload.get("rename")
        renamed = move_renames.rename_first(self.backend, conflict, rename, open_albums, apply)
        edition_renames: list[PlannedEditionRename] = []
        planned_renames: list[PendingVariantRename] = []
        try:
            selection = Selection(ids=(conflict.album_id,), scope="album")
            snapshots = self.backend.query(selection)
            plans = self._plan_moves(selection, settings)
            if not snapshots or not plans:
                raise QueryError(f"{conflict.album_id} is no longer in the library")
            plan = plans[0]
        except (QueryError, TemplateError, CapabilityError) as exc:
            plan = None
            problems = [str(exc)]
        else:
            plan, planned_renames, edition_renames = library_renames.plans(
                self, conflict.run_id, conflict.step_id, snapshots[0], plan, settings
            )
            problems = list(plan.conflicts) + [p for r in edition_renames for p in r.problems]
            problems += [p for r in planned_renames for p in r.move_problems]
        if renamed is not None:  # EDITION-RENAMES-11: the original move must not go ahead
            problems.insert(0, f"not renamed: {renamed}")
        if plan is None or problems:  # still conflicted: keep waiting
            conflict.conflicts = problems
            conflict.attempts += 1
            move_renames.refresh(self.backend, conflict, plan, open_albums)  # EDITION-RENAMES-12
            self.moves.release(conflict)
            for line in problems:
                log_line("error", f"conflict: {line}")
            self._finish_job(job, "failed", "still conflicts: " + "; ".join(problems))
            return
        cs = None
        error: str | None = None
        if plan.files or edition_renames or any(r.has_work() for r in planned_renames):
            stamp = settings.stamp
            old = snapshots[0].fields.get(stamp.field) if stamp is not None else None
            cs = file_changeset(
                plan,
                stamp,
                old,
                id=new_ulid(),
                profile=conflict.profile,
                run_id=conflict.run_id,
                step_id=conflict.step_id,
                source="library.move",
                now=datetime.now(UTC),
                variant_renames=planned_renames,
                edition_renames=edition_renames,
            ).model_copy(update={"replan": settings.model_dump(mode="json")})
            self.changesets.add(cs)
            emit("changeset.proposed", proposed_event(cs))
            log_line(
                "info", f"{settings.mode} {len(plan.files)} files: {plan.src_dir} -> {plan.dst_dir}"
            )
            try:  # the retry is the review (LIBRARY-MOVE-5a), so it confirms the renames too
                cs = library_renames.editions_first(self, cs, emit, decider)
            except ValueError as exc:
                self.changesets.set_state(cs.id, "rejected", resolved_by=decider)
                conflict.conflicts, conflict.attempts = [str(exc)], conflict.attempts + 1
                self.moves.release(conflict)
                self._finish_job(job, "failed", str(exc))
                return
            outcome = apply_changeset(
                cs,
                backend=self.backend,
                journal=self.journal,
                store=self.changesets,
                new_id=new_ulid,
                now=lambda: datetime.now(UTC),
                emit=emit,
                resolved_by=decider,
            )
            error = outcome.error
            if cs.edition_renames and library_renames.not_moved(outcome.entry):
                library_renames.roll_back(self, cs, decider)
            if error is None and cs.variant_renames:
                self._execute_pending_renames(cs, emit, decider)
                self._replan_waiting(None)
        else:
            log_line("info", "already in place")
        conflict.state = "moved" if cs is not None else "in_place"
        conflict.changeset_id = cs.id if cs is not None else None
        conflict.decided_by = decider
        conflict.decided_at = datetime.now(UTC)
        self.moves.release(conflict)
        emit(
            "move.resolved",
            {
                "conflict_id": conflict.id,
                "album_id": conflict.album_id,
                "decision": "retry",
                "decided_by": decider,
                "changeset_id": conflict.changeset_id,
            },
        )
        if error is not None:  # LIBRARY-MOVE-10: a file failed, so the lane fails
            log_line("error", error)
            moved = self.lanes.set_state(
                conflict.run_id, [conflict.album_id], "failed", only_from=("waiting",)
            )
            for key in moved:
                data: dict[str, JsonValue] = {"key": key, "state": "failed", "reason": error}
                emit("lane.finished", data)
        self.lanes.resolve_hold(conflict.run_id, conflict.id)
        result: dict[str, JsonValue] = {"changeset_id": conflict.changeset_id}
        self._finish_job(job, "failed" if error else "succeeded", error, result=result)
        settle(
            self.db,
            conflict.run_id,
            lambda type, step, d: self._changeset_emitter(conflict.run_id, step)(type, d),
        )

    def _lookup_import(self, job: Job) -> None:
        """Look a decision's folder up again and add what it finds (IMPORT-UI-9)."""
        payload = job.payload
        decision_id = str(payload.get("decision_id"))
        decision = self.imports.get(decision_id)
        if decision is None:
            self._finish_job(job, "failed", f"no import decision {decision_id}")
            return
        raw_ids = payload.get("ids")
        ids = [i for i in raw_ids if isinstance(i, str)] if isinstance(raw_ids, list) else []
        artist, album = payload.get("artist"), payload.get("album")
        search = bool(ids or artist or album)
        try:
            found = self.backend.lookup(
                Path(decision.path),
                ids=ids,
                artist=artist if isinstance(artist, str) else None,
                album=album if isinstance(album, str) else None,
            )
        except Exception as exc:
            message = (
                str(exc) if isinstance(exc, ImportApplyError) else f"{type(exc).__name__}: {exc}"
            )
            decision.error = message
            self.imports.release(decision)
            self._finish_job(job, "failed", message)
            return
        decision.fingerprint = found.fingerprint
        decision.items = list(found.items)
        decision.lookup_problem = self.backend.lookup_problem()
        decision.match_thresholds = self.backend.match_thresholds()
        decision.candidates = (
            merge_candidates(decision.candidates, found.candidates)
            if search
            else list(found.candidates)
        )
        decision.error = None
        self.imports.release(decision)
        self._finish_job(
            job,
            "succeeded",
            result={"candidates": len(decision.candidates), "found": len(found.candidates)},
        )

    def _repropose(self, job: Job) -> None:
        """Propose a conflicted ChangeSet again with each ``old`` from the current values;
        the new one replaces it among its run's holds (REVIEW-QUEUE-5, CHANGESET-8)."""
        changeset_id = str(job.payload.get("changeset_id"))
        stored = self.changesets.get(changeset_id)
        if stored is None or stored.state != "conflicted":
            state = stored.state if stored is not None else "missing"
            self._finish_job(job, "failed", f"ChangeSet {changeset_id} is {state}, not conflicted")
            return
        cs = stored.changeset
        accepted = [i for i, ok in sorted(stored.decisions.items()) if ok] or None
        try:
            targets = repropose_targets(cs, current_values(self.backend, cs), accepted)
        except Exception as exc:
            log.warning("re-proposing %s failed: %s", changeset_id, exc)
            self._finish_job(job, "failed", f"{type(exc).__name__}: {exc}")
            return
        new = (
            ChangeSet(
                id=new_ulid(),
                profile=cs.profile,
                run_id=cs.run_id,
                step_id=cs.step_id,
                source=cs.source,
                rationale=cs.rationale,
                created_at=datetime.now(UTC),
                targets=targets,
                ai_input=cs.ai_input,
            )
            if targets
            else None
        )
        by = job.payload.get("by")
        resolved_by = (
            f"re-proposed as {new.id}"
            if new is not None
            else (by if isinstance(by, str) else "re-proposed: nothing left to change")
        )
        if not self.changesets.replace(changeset_id, new, resolved_by=resolved_by):
            self._finish_job(job, "failed", f"ChangeSet {changeset_id} is no longer conflicted")
            return
        emit = self._changeset_emitter(cs.run_id, cs.step_id)
        if new is not None:
            emit("changeset.proposed", {**proposed_event(new), "replaces": changeset_id})
        emit(
            "changeset.rejected",
            {"changeset_id": changeset_id, "replaced_by": new.id if new is not None else None},
        )
        self._finish_job(job, "succeeded", result={"changeset_id": new.id if new else None})
        if cs.run_id is not None:
            self._resume_if_released(cs.run_id)

    # -- undo (JOURNAL-4 .. -7) -----------------------------------------------------

    def _undo(self, job: Job) -> None:
        payload = job.payload
        by = payload.get("by")
        ctx = UndoContext(
            backend=self.backend,
            journal=self.journal,
            store=self.changesets,
            new_id=new_ulid,
            now=lambda: datetime.now(UTC),
            emitter_for=self._changeset_emitter,
            by=by if isinstance(by, str) else None,
            force=frozenset(f for f in forced if isinstance(f, str))
            if isinstance(forced := payload.get("force"), list)
            else frozenset(),
        )
        entry_id, run_id = payload.get("entry_id"), payload.get("run_id")
        try:
            if isinstance(entry_id, str):
                entry = self.journal.get(entry_id)
                linked = (
                    [
                        r
                        for r in self.choices.for_variant_rename_changeset(entry.changeset_id)
                        if r.variant_rename_state == "applied"
                    ]
                    if entry is not None
                    else []
                )
                moved_with = entry.changeset_id if entry is not None else ""
                editions = self.editions.for_move_changeset(moved_with) if moved_with else []
                # LIBRARY-MOVE-20, EDITION-RENAMES-7: undo library folder moves, library tags,
                # the album's move, and carried memories as one unit (newest first).
                order = [
                    eid
                    for review in reversed(linked)
                    for cs_id in reversed(review.variant_rename_applied_ids)
                    for eid in reversed(self._live_entries(cs_id))
                ]
                order.append(entry_id)
                order += edition_moves.undo_order(editions, moved_with, self._live_entries)
                undone_ids: list[JsonValue] = []
                undo_entries: list[JsonValue] = []
                one = stopped_one = None
                for eid in order:
                    one = undo_entry(eid, ctx)
                    if not one.undone:
                        stopped_one = one
                        break
                    undone_ids.append(one.entry_id)
                    if one.undo_entry_id is not None:
                        undo_entries.append(one.undo_entry_id)
                if stopped_one is None:
                    for review in reversed(linked):
                        if review.variant_edits:
                            emit = self._changeset_emitter(review.run_id, review.step_id)
                            variants.undo(
                                self._variant_context(review, emit, None), review.variant_edits
                            )
                            review.variant_edits = []
                        review.variant_rename_state = "dropped"
                        review.variant_rename_changeset_id = None
                        review.variant_rename_applied_ids = []
                        self.choices.release(review)
                    edition_moves.forget(editions, moved_with, self.editions.release)
                shown = stopped_one or (one if len(order) == 1 else None)
                result = {
                    "undone": undone_ids,
                    "undo_entries": undo_entries,
                    "stopped_at": stopped_one.entry_id if stopped_one else None,
                    "conflicts": [c.as_json() for c in shown.conflicts] if shown else [],
                    "problems": [
                        f"{p.target.label()} {p.field}: {p.message}" for p in shown.problems
                    ]
                    if shown
                    else [],
                    "changed_files": list(shown.changed_files) if shown else [],
                    "skipped_files": list(shown.skipped_files) if shown else [],
                }
            elif isinstance(run_id, str):
                undone = undo_run(run_id, ctx)
                result = undone.as_json()
                if undone.stopped is None:
                    self._forget(run_id, None, None)
            else:
                raise UndoError("an undo job needs entry_id or run_id")
        except Exception as exc:
            log.warning("undo failed: %s", exc)
            self._finish_job(job, "failed", f"{type(exc).__name__}: {exc}")
            return
        self._replan_waiting(None)  # LIBRARY-MOVE-19
        stopped = result.get("stopped_at")
        error = f"undo stopped at journal entry {stopped}" if stopped else None
        self._finish_job(job, "failed" if stopped else "succeeded", error, result)

    # -- reopen (F-UNDO-STEP) ---------------------------------------------------------

    def _reopen(self, job: Job) -> None:
        """Undo the album's changes from ``to_step`` on, newest first, then put its lane
        back at ``to_step`` (UNDO-STEP-1). A conflict stops before the lane moves (-3);
        what was undone stays undone, and reopening again goes on from there."""
        p = job.payload
        run_id, album, to_step = str(p.get("run_id")), str(p.get("album")), str(p.get("to_step"))
        raw_steps = p.get("steps")
        steps = {str(s) for s in raw_steps} if isinstance(raw_steps, list) else {to_step}
        by = p.get("by")
        forced = p.get("force")
        ctx = UndoContext(
            backend=self.backend,
            journal=self.journal,
            store=self.changesets,
            new_id=new_ulid,
            now=lambda: datetime.now(UTC),
            emitter_for=self._changeset_emitter,
            by=by if isinstance(by, str) else None,
            force=frozenset(str(f) for f in forced) if isinstance(forced, list) else frozenset(),
        )
        targets = {album}
        try:
            for found in self.backend.query(Selection(scope="album", ids=(album,))):
                targets.update(item.id for item in found.items)
            targets |= self._renamed_targets(run_id, album)
        except (CapabilityError, QueryError):
            pass

        def emit_run(type: str, step: str | None, d: dict[str, JsonValue]) -> None:
            self._changeset_emitter(run_id, step)(type, d)

        result: dict[str, JsonValue] = {}
        try:
            outcome = undo_run(run_id, ctx, targets=targets, steps=steps)
            result = outcome.as_json()
            if outcome.stopped is not None:
                self._replan_waiting(None)
                self._finish_job(
                    job,
                    "failed",
                    f"undo stopped at journal entry {outcome.stopped.entry_id}",
                    result,
                )
                return
            run = self.db.job_for_run(run_id)
            if run is None:
                raise ReopenError(f"run {run_id} is gone")
            run_payload = dict(run.payload)
            digest, old_hash = run.workflow_hash or "", None
            current = p.get("current")
            if isinstance(current, dict):  # UNDO-STEP-17
                called = current.get("called")
                texts = (
                    {str(k): str(v) for k, v in called.items()} if isinstance(called, dict) else {}
                )
                source = (str(current.get("source", "")), texts)
                digest = use_workflow(self.db, run.profile, run_payload, source)
                keys = ("source", "called")
                # no change when an earlier album's reopen of this run swapped it already
                if any(run_payload.get(k) != run.payload.get(k) for k in keys):
                    old_hash = workflow_hash(str(run.payload.get("source", "")))
            reopen_lane(
                self.db,
                run_id,
                album,
                to_step,
                emit_run,
                payload=run_payload,
                workflow_hash=digest,
                old_hash=old_hash,
            )
        except (ReopenError, KeyError, UndoError) as exc:
            self._finish_job(job, "failed", str(exc), result)
            return
        self._forget(run_id, album, steps)
        decision = p.get("decision_id")
        if isinstance(decision, str):
            AppDecisions(self.db).mark_reopened(decision)
        self._replan_waiting(None)
        self._finish_job(job, "succeeded", None, result)

    # -- import undo (F-DASHBOARD DASHBOARD-7 .. -9) --------------------------------

    def _undo_import(self, job: Job) -> None:
        payload = job.payload
        by = payload.get("by")
        run_id = payload.get("run_id")
        albums = payload.get("albums")
        ctx = UndoContext(
            backend=self.backend,
            journal=self.journal,
            store=self.changesets,
            new_id=new_ulid,
            now=lambda: datetime.now(UTC),
            emitter_for=self._changeset_emitter,
            by=by if isinstance(by, str) else None,
        )
        try:
            if not isinstance(run_id, str):
                raise ValueError("an import undo job needs run_id")
            wanted = [str(a) for a in albums] if isinstance(albums, list) else None
            result, error = undo_import(
                self.db,
                self.backend,
                ctx,
                profile=self.profile.name,
                run_id=run_id,
                albums=wanted,
            )
        except Exception as exc:
            log.warning("import undo failed: %s", exc)
            self._finish_job(job, "failed", f"{type(exc).__name__}: {exc}")
            return
        self._finish_job(job, "failed" if error else "succeeded", error, result)

    # -- manual edits (TAG-GRID-8) ------------------------------------------------

    def _apply_manual(self, job: Job) -> None:
        """Apply the tag grid's ChangeSets through the journal, oldest first. Their events go on the
        profile stream (TAG-GRID-9); a conflict or refusal of one doesn't stop the others."""
        raw = job.payload.get("changesets")
        ids = [str(i) for i in raw] if isinstance(raw, list) else []  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        by = job.payload.get("by")
        outcomes: dict[str, JsonValue] = {}
        errors: list[str] = []
        touched: set[str] = set()
        for changeset_id in ids:
            stored = self.changesets.get(changeset_id)
            if stored is None or stored.state != "proposed":
                outcomes[changeset_id] = stored.state if stored is not None else "missing"
                continue
            try:
                outcome = apply_changeset(
                    stored.changeset,
                    backend=self.backend,
                    journal=self.journal,
                    store=self.changesets,
                    new_id=new_ulid,
                    now=lambda: datetime.now(UTC),
                    emit=self._changeset_emitter(None, None),
                    resolved_by=by if isinstance(by, str) else None,
                )
            except Exception as exc:  # e.g. the library is locked: the next ones may work
                log.warning("manual ChangeSet %s failed: %s", changeset_id, exc)
                outcomes[changeset_id] = "failed"
                errors.append(f"{changeset_id}: {type(exc).__name__}: {exc}")
                continue
            outcomes[changeset_id] = outcome.state
            if outcome.state == "applied":
                touched |= self._album_ids(stored.changeset)
        if touched:
            self._replan_waiting(touched)
        error = "; ".join(errors) or None
        self._finish_job(job, "failed" if errors else "succeeded", error, {"outcomes": outcomes})

    # -- library hub remove & promote (LIBRARY-HUB-8, -9) ----------------------------

    def _remove_albums(self, job: Job) -> None:
        """Remove selected albums from the library (and optionally delete files), journaling
        each removal in ``album_removals`` (LIBRARY-HUB-8)."""
        raw = job.payload.get("album_ids")
        ids = [str(i) for i in raw] if isinstance(raw, list) else []  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        delete_files = job.payload.get("delete_files") is True
        removals = AppRemovals(self.db, self.profile.name)
        found = {a.id: a for a in self.backend.query(Selection(ids=tuple(ids)))} if ids else {}
        removed: list[JsonValue] = []
        skipped: list[JsonValue] = []
        errors: list[str] = []
        for aid in ids:
            album = found.get(aid)
            if album is None:
                skipped.append(aid)
                continue
            name = label(album)
            record = removals.begin(f"manual:{job.id}", album, name, delete_files=delete_files)
            try:
                self.backend.remove_album(aid, delete_files=delete_files)
            except Exception as exc:
                msg = f"{type(exc).__name__}: {exc}"
                removals.finish(record, "failed", error=msg)
                errors.append(f"{name}: {msg}")
                continue
            removals.finish(record, "removed")
            removed.append(aid)
        error = "; ".join(errors) or None
        self._finish_job(
            job,
            "failed" if errors else "succeeded",
            error,
            {"removed": removed, "skipped": skipped, "delete_files": delete_files},
        )

    def _promote_albums(self, job: Job) -> None:
        """Copy album folders safely into another profile's watched inbox without
        overwriting, then optionally remove the source albums (LIBRARY-HUB-9)."""
        raw = job.payload.get("album_ids")
        ids = [str(i) for i in raw] if isinstance(raw, list) else []  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        target_folder = Path(str(job.payload.get("target_folder") or ""))
        remove_source = job.payload.get("remove_source") is True
        if not target_folder.is_dir():
            self._finish_job(job, "failed", f"target folder {target_folder} does not exist")
            return
        removals = AppRemovals(self.db, self.profile.name)
        found = {a.id: a for a in self.backend.query(Selection(ids=tuple(ids)))} if ids else {}
        copied: list[JsonValue] = []
        removed: list[JsonValue] = []
        errors: list[str] = []
        for aid in ids:
            album = found.get(aid)
            if album is None:
                errors.append(f"{aid}: not found in library")
                continue
            name = label(album)
            src_str = album.path or (str(Path(album.items[0].path).parent) if album.items else None)
            if not src_str:
                errors.append(f"{name}: album has no folder path")
                continue
            src = Path(src_str)
            if src.is_symlink():
                errors.append(f"{name}: folder {src} is a symbolic link; refusing to copy it")
                continue
            if not src.is_dir():
                errors.append(f"{name}: folder {src} does not exist")
                continue
            dst = target_folder / src.name
            if dst.exists():
                errors.append(f"{name}: destination {dst} already exists")
                continue
            tmp = target_folder / f".rifferr-promote-{new_ulid()}"
            try:

                def _refuse_symlinks(folder: str, entries: list[str]) -> set[str]:
                    for entry in entries:
                        if os.path.islink(os.path.join(folder, entry)):
                            raise ValueError(f"refusing to copy symbolic link {entry!r}")
                    return set()

                shutil.copytree(src, tmp, symlinks=True, ignore=_refuse_symlinks)
                tmp.rename(dst)
            except Exception as exc:
                shutil.rmtree(tmp, ignore_errors=True)
                errors.append(f"{name}: copy failed: {exc}")
                continue
            copied.append({"album_id": aid, "label": name, "destination": str(dst)})
            if remove_source:
                record = removals.begin(f"promote:{job.id}", album, name, delete_files=True)
                try:
                    self.backend.remove_album(aid, delete_files=True)
                except Exception as exc:
                    msg = f"{type(exc).__name__}: {exc}"
                    removals.finish(record, "failed", error=msg)
                    errors.append(f"{name}: copied to {dst}, but remove failed: {msg}")
                    continue
                removals.finish(record, "removed")
                removed.append(aid)
        error = "; ".join(errors) or None
        self._finish_job(
            job,
            "failed" if errors else "succeeded",
            error,
            {"copied": copied, "removed": removed},
        )

    # -- held edits of an `edit: true` gate (S-REVIEW REVIEW-15) ------------------------

    def _apply_gate_edits(self, job: Job) -> None:
        """Write each album's held edits as one ChangeSet, then continue the albums whose
        edits all applied. An album with a conflicted or refused edit gets nothing written
        and stays undecided with its edits held; the job fails naming them."""
        payload = job.payload
        gate = self.gates.get(str(payload.get("gate_id")))
        if gate is None or gate.state != "pending":
            self._finish_job(job, "failed", "the review gate is no longer pending")
            return
        raw = payload.get("albums")
        wanted = [str(a) for a in raw] if isinstance(raw, list) else gate.undecided()  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        albums = [a for a in wanted if a in gate.undecided()]
        by = payload.get("by")
        decider = by if isinstance(by, str) else None
        note = payload.get("note")
        emit = self._changeset_emitter(gate.run_id, gate.step_id)
        done: list[str] = []
        errors: list[str] = []
        for album in albums:
            held = [e for e in gate.edits if e.album == album]
            if not held:
                done.append(album)
                continue
            cs = ChangeSet(
                id=new_ulid(),
                profile=gate.profile,
                run_id=gate.run_id,
                step_id=gate.step_id,
                source=ChangeSource(kind="manual", name="review"),
                rationale="edited at the review",
                created_at=datetime.now(UTC),
                targets=[TargetChange(target=e.target, changes=list(e.changes)) for e in held],
            )
            self.changesets.add(cs)
            emit("changeset.proposed", proposed_event(cs))
            try:
                outcome = apply_changeset(
                    cs,
                    backend=self.backend,
                    journal=self.journal,
                    store=self.changesets,
                    new_id=new_ulid,
                    now=lambda: datetime.now(UTC),
                    emit=emit,
                    resolved_by=decider,
                )
            except Exception as exc:
                outcome = None
                problem = f"{type(exc).__name__}: {exc}"
            else:
                problem = _problem(outcome)
            if outcome is not None and outcome.state == "applied":
                done.append(album)
                continue
            stored = self.changesets.get(cs.id)
            if stored is not None and stored.state in ("proposed", "conflicted"):
                # It mustn't hold the run (CHANGESET-7): the album's edits stay held.
                reject_changeset(cs.id, store=self.changesets, emit=emit, resolved_by=decider)
            label = next((a.label for a in gate.albums if a.target.id == album), album)
            errors.append(f"{label}: {problem}")
            emit("run.step.log", {"stream": "error", "line": f"{label}: not written: {problem}"})
        if done:
            self._continue_gate_albums(gate, done, decider, note if isinstance(note, str) else None)
        error = "; ".join(errors) or None
        result: dict[str, JsonValue] = {"continued": list[JsonValue](done)}
        self._finish_job(job, "failed" if errors else "succeeded", error, result)

    def _continue_gate_albums(
        self, gate: ReviewGate, albums: list[str], by: str | None, note: str | None
    ) -> None:
        """Decide ``albums`` of ``gate`` as continued, as the supervisor does without held
        edits (REVIEW-7, DASHBOARD-11), and let the run go on once nothing holds it."""
        current = self.gates.get(gate.id) or gate
        self.gates.set_edits(gate.id, [e for e in current.edits if e.album not in albums])
        final = set(albums) == set(current.undecided())
        data: dict[str, JsonValue] = {
            "gate_id": gate.id,
            "decision": "continue",
            "decided_by": by,
            "albums": list[JsonValue](albums),
        }
        if note is not None:
            data["note"] = note
        emit = self._changeset_emitter(gate.run_id, gate.step_id)
        if not final or current.album_decisions:
            self.gates.decide_albums(gate.id, albums, "continued")
        if final:
            decided = self.gates.decide(gate.id, "continued", by=by, note=note)
            data["decided_at"] = decided.decided_at.isoformat() if decided.decided_at else None
            emit("review.resolved", data)
        else:
            emit("review.decided", data)
            self.lanes.drop_hold(gate.run_id, albums, gate.id)
        self._resume_if_released(gate.run_id)

    # -- a waiting move follows its album (S-LIBRARY-MOVE LIBRARY-MOVE-19) ------------

    def _album_ids(self, cs: ChangeSet) -> set[str]:
        """The albums a ChangeSet touches: its album targets and its items' albums."""
        albums = {t.target.id for t in cs.targets if t.target.scope == "album"}
        items = tuple(t.target.id for t in cs.targets if t.target.scope == "item")
        if items:
            try:
                found = self.backend.query(Selection(ids=items, scope="item"))
            except QueryError:
                found = []
            albums |= {a.id for a in found}
        return albums

    def _replan_waiting(self, albums: set[str] | None) -> None:
        """Plan the waiting moves of ``albums`` (all, for ``None``) again."""
        for stored in self.changesets.waiting_moves(self.profile.name):
            cs = stored.changeset
            rename_targets = {aid for r in cs.variant_renames for aid in r.album_ids}
            rename_targets |= {r.album_id for r in cs.edition_renames}
            if cs.album is not None and (
                albums is None or cs.album.id in albums or bool(rename_targets & albums)
            ):
                try:
                    self._refresh_move(cs)
                except Exception as exc:  # one album's trouble mustn't stop the job
                    log.warning("re-planning %s failed: %s", cs.id, exc)

    def _refresh_move(self, cs: ChangeSet) -> tuple[ChangeSet, list[str]]:
        """Plan ``cs``'s move again and store a changed plan under the same id. Returns the
        ChangeSet to apply and the conflicts that stop it (then nothing changes)."""
        new, problems = self._replan(cs)
        emit = self._changeset_emitter(cs.run_id, cs.step_id)
        label = cs.album.label() if cs.album is not None else cs.id
        for line in problems:
            emit(
                "run.step.log",
                {"stream": "error", "line": f"{label}: the move conflicts now: {line}"},
            )
        if new is not cs and self.changesets.update_proposed(new):
            emit(
                "changeset.replanned",
                {"changeset_id": new.id, "album_id": label, "files": len(new.files)},
            )
            emit("run.step.log", {"stream": "info", "line": f"{label}: move planned again"})
            return new, problems
        return cs, problems

    def _plan_moves(self, selection: Selection, settings: MoveSettings) -> list[MovePlan]:
        return self.backend.plan_moves(
            selection,
            mode=settings.mode,
            formats=settings.formats,
            directory=Path(settings.directory) if settings.directory else None,
            artifacts=settings.artifacts,
            art_in_subfolders=settings.art_in_subfolders,
        )

    def _replan(self, cs: ChangeSet) -> tuple[ChangeSet, list[str]]:
        if cs.replan is None or cs.album is None or cs.run_id is None or cs.step_id is None:
            return cs, []
        settings = MoveSettings.model_validate(cs.replan)
        selection = Selection(ids=(cs.album.id,), scope="album")
        try:
            snapshots = self.backend.query(selection)
            plans = self._plan_moves(selection, settings)
            if not snapshots or not plans:
                raise QueryError(f"{cs.album.id} is no longer in the library")
        except (QueryError, TemplateError, CapabilityError) as exc:
            return cs, [str(exc)]
        plan, planned_renames, edition_renames = library_renames.plans(
            self, cs.run_id, cs.step_id, snapshots[0], plans[0], settings
        )
        if plan.conflicts:  # EDITION-RENAMES-7: the card names the copy that blocks it
            named = [p for r in edition_renames for p in r.problems] or list(plan.conflicts)
            same = edition_renames == cs.edition_renames
            return cs if same else cs.model_copy(update={"edition_renames": edition_renames}), named
        stamp = settings.stamp
        if not (plan.files or edition_renames or any(r.has_work() for r in planned_renames)):
            return cs, (
                ["nothing left to move or rename"]
                if cs.library_renames()
                else ["its files are already where the move would put them"]
            )
        new = file_changeset(
            plan,
            stamp,
            snapshots[0].fields.get(stamp.field) if stamp is not None else None,
            id=cs.id,
            profile=cs.profile,
            run_id=cs.run_id,
            step_id=cs.step_id,
            source=cs.source.name,
            now=datetime.now(UTC),
            show=cs.show,
            variant_renames=planned_renames,
            edition_renames=edition_renames,
        ).model_copy(update={"replan": cs.replan, "created_at": cs.created_at})
        if (
            new.files == cs.files
            and _olds(new) == _olds(cs)
            and new.variant_renames == cs.variant_renames
            and new.edition_renames == cs.edition_renames
        ):
            return cs, []
        return new, []

    def _fail_move_lane(self, cs: ChangeSet, error: str) -> None:
        """LIBRARY-MOVE-10: a move that failed part way fails its album's lane."""
        if cs.run_id is None or cs.album is None:
            return
        emit = self._changeset_emitter(cs.run_id, cs.step_id)
        emit("run.step.log", {"stream": "error", "line": f"{cs.album.label()}: {error}"})
        for key in self.lanes.set_state(cs.run_id, [cs.album.id], "failed", only_from=("waiting",)):
            emit("lane.finished", {"key": key, "state": "failed", "reason": error})

    def _finish_job(
        self, job: Job, state: JobState, error: str | None = None, result: JsonValue = None
    ) -> None:
        """Finish a job that isn't a run and say so on its run's stream, or on the profile
        stream for one without a run (TAG-GRID-9, -11, REVIEW-QUEUE-10)."""
        self.db.finish_job(job.id, state, error, result)
        data: dict[str, JsonValue] = {
            "job_id": job.id,
            "kind": job.kind,
            "state": state,
            "error": error,
            "result": result,
        }
        self._changeset_emitter(job.run_id, None)("job.finished", data)

    def _resume_if_released(self, run_id: str) -> None:
        self.db.requeue_if_released(run_id)  # the serve loop claims it next (RUN-14)

    # -- rejected at a review gate (REVIEW-8) -----------------------------------------

    def _reject_at_review(self, job: Job) -> None:
        """``on_reject: undo``: undo the gate's albums' applied ChangeSets of this run
        newest first, log what happened, then end those albums' lanes ``rejected`` and
        settle the run (LANES-11). A run without lanes is undone and ended as a whole.
        A busy run's ``on_reject: stop`` lands here too and undoes nothing (REVIEW-POLISH-9)."""
        run_id = job.run
        gate_id = job.payload.get("gate_id")
        gate = self.gates.get(str(gate_id)) if isinstance(gate_id, str) else None
        step_id = gate.step_id if gate is not None else None

        def log_line(line: str, stream: str = "info") -> None:
            self._changeset_emitter(run_id, step_id)(
                "run.step.log", {"stream": stream, "line": line}
            )

        def emit(type: str, step: str | None, data: dict[str, JsonValue]) -> None:
            self._changeset_emitter(run_id, step)(type, data)

        run_job = self.db.job_for_run(run_id)
        if run_job is None or run_job.state not in ("waiting_review", "waiting_batch", "queued"):
            state = run_job.state if run_job is not None else "missing"
            self.db.finish_job(job.id, "failed", f"run {run_id} is {state}, not waiting")
            return
        chosen = job.payload.get("albums")
        albums = [str(a) for a in chosen] if isinstance(chosen, list) else None
        if gate is not None and gate.on_reject == "stop":
            reject_gate_lanes(self.db, gate, emit, albums=albums)
            self.db.finish_job(job.id, "succeeded")
            return
        by = job.payload.get("by")
        ctx = UndoContext(
            backend=self.backend,
            journal=self.journal,
            store=self.changesets,
            new_id=new_ulid,
            now=lambda: datetime.now(UTC),
            emitter_for=self._changeset_emitter,
            by=by if isinstance(by, str) else None,
        )
        result: dict[str, JsonValue] = {}
        targets = self._gate_targets(run_id, gate, albums)
        try:
            outcome = undo_run(run_id, ctx, targets=targets)
            result = outcome.as_json()
            if not outcome.undone and outcome.stopped is None:
                log_line("rejected: the run has no applied tag changes to undo")
            for done in outcome.undone:
                log_line(f"rejected: undid journal entry {done.entry_id}")
            if outcome.stopped is not None:
                stopped = outcome.stopped
                details = [
                    f"{c.target.label()} {c.field}: expected {c.expected!r}, now {c.current!r}"
                    for c in stopped.conflicts
                ] + [f"{p.target.label()} {p.field}: {p.message}" for p in stopped.problems]
                log_line(
                    f"undo stopped at journal entry {stopped.entry_id}; older changes stay: "
                    + "; ".join(details),
                    "error",
                )
            imported = self._imported_count(run_id, targets)
            if imported:
                log_line(
                    f"{imported} album(s) this run imported stay in the library: "
                    "undo doesn't remove imports"
                )
        except Exception as exc:  # the run still ends rejected
            log.warning("undo of rejected run %s failed: %s", run_id, exc)
            log_line(f"undo failed: {type(exc).__name__}: {exc}", "error")
            result = {"error": f"{type(exc).__name__}: {exc}"}

        if gate is not None:
            reject_gate_lanes(self.db, gate, emit, albums=albums)
        stopped_at = result.get("stopped_at") if isinstance(result, dict) else None
        error = f"undo stopped at journal entry {stopped_at}" if stopped_at else None
        self.db.finish_job(job.id, "failed" if error else "succeeded", error, result)

    def _gate_targets(
        self, run_id: str, gate: ReviewGate | None, chosen: list[str] | None = None
    ) -> set[str] | None:
        """The gate's albums (or ``chosen`` of them, DASHBOARD-11) and their items, when
        the run has lanes (LANES-11)."""
        if gate is None or not self.lanes.load(run_id):
            return None
        albums = gate_albums(gate) if chosen is None else chosen
        targets = set(albums)
        try:
            # By album id only: an in-place run's albums carry another run's marker.
            for album in self.backend.query(Selection(album_ids=tuple(albums))):
                targets.update(item.id for item in album.items)
        except CapabilityError:
            pass
        return targets

    def _imported_count(self, run_id: str, targets: set[str] | None = None) -> int:
        try:
            albums = self.backend.query(Selection.for_run(run_id))
        except CapabilityError:
            return 0
        return len([a for a in albums if targets is None or a.id in targets])

    def _changeset_emitter(
        self, run_id: str | None, step_id: str | None
    ) -> Callable[[str, dict[str, JsonValue]], None]:
        # ChangeSets without a run go on the profile's stream (TAG-GRID-9).
        stream = run_id if run_id is not None else profile_stream(self.profile.name)

        def emit(type: str, data: dict[str, JsonValue]) -> None:
            seq = self._next_seq(stream)
            self._sent[stream] = seq
            event = Event(
                seq=seq, ts=datetime.now(UTC), run_id=stream, type=type, step_id=step_id, data=data
            )
            self.send(WorkerMessage(kind="event", event=event))

        return emit

    def _send_finished(self, run_id: str, seq: int, error: str) -> None:
        event = Event(
            seq=seq,
            ts=datetime.now(UTC),
            run_id=run_id,
            type="run.finished",
            data={"status": "failed", "error": error},
        )
        self.send(WorkerMessage(kind="event", event=event))


# -- process ------------------------------------------------------------------


def _lines(fd: int, chunk: int = 65536) -> Iterator[bytes]:
    """Lines from a raw file descriptor until EOF.

    Plain ``os.read`` instead of ``sys.stdin.buffer``: a daemon thread blocked inside a
    ``BufferedReader`` holds its lock, and interpreter shutdown then aborts with
    "could not acquire lock for <_io.BufferedReader name='<stdin>'>" (B-022).
    """
    pending = b""
    while data := os.read(fd, chunk):
        pending += data
        *lines, pending = pending.split(b"\n")
        yield from lines
    if pending:
        yield pending


def _read_commands(
    lines: Iterable[bytes], loop: asyncio.AbstractEventLoop, queue: Commands
) -> None:
    def put(item: WorkerCommand | None) -> None:
        with contextlib.suppress(RuntimeError):  # loop already closed
            loop.call_soon_threadsafe(queue.put_nowait, item)

    for line in lines:
        if not line.strip():
            continue
        try:
            put(WorkerCommand.model_validate_json(line))
        except ValidationError as exc:
            log.warning("ignoring malformed command: %s", exc.errors()[0]["msg"])
    put(None)


def _heartbeat(send: Send, interval: float, stop: threading.Event) -> None:
    while not stop.wait(interval):
        send(WorkerMessage(kind="heartbeat"))


def _claim_channel() -> Channel:
    """Move the real stdout to a private fd; point fd 1 (and sys.stdout) at stderr."""
    sys.stdout.flush()
    out = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)
    return Channel(out)


def _claim_commands() -> int:
    """Move the server's command pipe off fd 0 to a private fd; point fd 0 at /dev/null.

    A beets plugin that prompts (``input()``, beets' ``ui.input_*``) then gets EOF and
    fails its step, instead of waiting for nobody or swallowing a command line (B-074).
    """
    commands = os.dup(0)
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.close(devnull)
    return commands


def main(
    argv: list[str] | None = None,
    *,
    backend_factory: Callable[[Profile], LibraryBackend] | None = None,
    registry: StepTypeRegistry | None = None,
    heartbeat_interval: float = HEARTBEAT_INTERVAL,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m rifferr.worker")
    parser.add_argument("--profile", required=True)
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="preview and query requests only; the library is opened read-only (WORKER-11)",
    )
    args = parser.parse_args(argv)
    channel = _claim_channel()
    commands = _claim_commands()
    logging.basicConfig(
        stream=sys.stderr, level=logging.INFO, format=f"[worker {args.profile}] %(message)s"
    )
    stop = threading.Event()
    threading.Thread(
        target=_heartbeat, args=(channel.send, heartbeat_interval, stop), daemon=True
    ).start()
    if args.read_only:
        try:
            return _main_read_only(args.profile, channel, backend_factory, commands)
        finally:
            stop.set()
    try:
        profile = load_profile(config_root(), args.profile)
        backend = (backend_factory or load_backend)(profile)
        problems = [*backend.plugin_problems(), backend.lookup_problem()]  # BEETS-IMPORT-19, -20
        for problem in problems:
            if problem is not None:
                log.warning("[worker %s] %s", profile.name, problem)
        steps = registry or load_step_types()
        for problem in steps.errors:
            log.warning("%s", problem)
        db = AppDB(args.db or app_db_path())
    except Exception as exc:
        channel.send(WorkerMessage(kind="error", message=f"worker failed to start: {exc}"))
        return 2
    secrets = ProfileSecrets(profile.secrets, SecretResolver())

    async def serve() -> None:
        queue: Commands = asyncio.Queue()
        loop = asyncio.get_running_loop()
        threading.Thread(
            target=_read_commands, args=(_lines(commands), loop, queue), daemon=True
        ).start()
        worker = Worker(
            profile,
            db,
            steps,
            backend,
            channel.send,
            secrets=secrets,
            idle_timeout=profile.worker.idle_timeout,
            notify=ProfileTargets(profile.notify, secrets, default_notifier()),
        )
        await worker.serve(queue)

    try:
        asyncio.run(serve())
    finally:
        stop.set()
        db.close()
    return 0


def _main_read_only(
    profile_name: str,
    channel: Channel,
    backend_factory: Callable[[Profile], LibraryBackend] | None,
    commands: int,
) -> int:
    from rifferr.worker.readonly import ReadOnlyWorker

    try:
        profile = load_profile(config_root(), profile_name)
        if backend_factory is not None:
            backend = backend_factory(profile)
        else:
            backend = load_backend(profile, read_only=True)
        worker = ReadOnlyWorker(
            profile, backend, channel.send, idle_timeout=profile.worker.idle_timeout
        )
    except Exception as exc:
        channel.send(WorkerMessage(kind="error", message=f"worker failed to start: {exc}"))
        return 2

    async def serve() -> None:
        queue: Commands = asyncio.Queue()
        loop = asyncio.get_running_loop()
        threading.Thread(
            target=_read_commands, args=(_lines(commands), loop, queue), daemon=True
        ).start()
        await worker.serve(queue)

    asyncio.run(serve())
    return 0


def _olds(cs: ChangeSet) -> list[tuple[str, str, str]]:
    """What a ChangeSet expects to find: each field change's target, field and old value."""
    return [(t.target.id, c.field, repr(c.old)) for t in cs.targets for c in t.changes]


def _problem(outcome: ApplyOutcome) -> str:
    """Why a held edit wasn't written: its conflicts or the backend's refusals."""
    if outcome.problems:
        return "; ".join(f"{p.target.label()} {p.field}: {p.message}" for p in outcome.problems)
    if outcome.entry is not None and outcome.entry.conflicts:
        return "; ".join(
            f"{c.target.label()} {c.field}: changed meanwhile to {c.current!r}"
            for c in outcome.entry.conflicts
        )
    return outcome.error or outcome.state


def _ai_source(review: ChoiceReview, rank: object) -> str:
    """``"AI suggestion from <provider> (<model>), "`` when the person chose an AI
    suggestion (AI-SUGGEST-6), else ``""``."""
    if not isinstance(rank, int) or isinstance(rank, bool) or review.ai is None:
        return ""
    if not any(s.rank == rank for s in review.ai.suggestions):
        return ""
    return f"AI suggestion from {review.ai.provider} ({review.ai.model}), "


def _remember_label(
    review: ChoiceReview, label: str, option: object, values: dict[str, Any] | None
) -> str:
    """What a decision is remembered as: the option's label, or a custom decision's value
    of the remembered field (CHOICE-MEMORY-4)."""
    field = review.remember.field if review.remember is not None else None
    if option == CUSTOM and field is not None and values:
        value = values.get(field)
        if isinstance(value, list):
            return ", ".join(str(v) for v in value)  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]
        if value not in (None, ""):
            return str(value)
    return label


def _edit_line(edit: VariantEdit) -> str:
    """What a variant decision remembered or carried, for ``learned`` (ARTIST-VARIANTS-12e)."""
    if edit.kind == "remember":
        n = sum(edit.counts.values())
        return f"{edit.file}: moved {n} remembered decision(s) from {edit.old!r} to {edit.new!r}"
    if edit.kind == "known_name":
        return f"known artist names: {edit.old!r} is now {edit.new!r}"
    if edit.kind == "different" and edit.old:
        return f"artist variants: different pairs moved from {edit.old!r} to {edit.new!r}"
    if edit.kind == "different":
        return "artist variants: remembered " + "; ".join(" / ".join(p) for p in edit.pairs)
    return f"artist variants: remembered the spelling {edit.new!r}"

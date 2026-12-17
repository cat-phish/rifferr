"""Running one chunk of a batch step across runs (F-BATCH-STEPS BATCH-STEPS-12 to -16).

The worker creates each run of the chunk on a ``BatchEngine`` the way it does for a
resume (``create_run`` and ``restore_steps``), then calls ``run_chunk``. The step runs
once for the whole chunk (``batch_shared`` types such as ``beets.command``) or once per
run (``shell``, which already runs album by album). Afterwards each run gets what a pass
of the step would have given it: ``run.step.started`` and ``run.step.finished`` with its
own outputs, its albums' log lines and ChangeSets, and lanes moved to the next step. The
worker then queues a resume job for each run (LANES-8).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import cast

from pydantic import BaseModel, JsonValue

from rifferr.core.changeset import (
    ChangeSet,
    ChangeSetAI,
    ChangeSetProposal,
    ProposalContext,
    TargetRef,
)
from rifferr.core.selection import Selection
from rifferr.core.workflow import StepSpec
from rifferr.engine.batch import BATCH_HOLD
from rifferr.engine.changesets import SnapshotIndex
from rifferr.engine.executor import Engine, RunBook
from rifferr.engine.lanes import Lane
from rifferr.engine.redact import redact_data
from rifferr.engine.run import PassRecord, Scalar, StepRecord
from rifferr.engine.steps import StepContext, StepFailure, StepRefused, StepResult

NOT_TRUSTED = (
    "this workflow is not trusted, so this batch step can't run its albums; "
    "trust it, then send them back or retry them (F-SECURITY)"
)


@dataclass(frozen=True)
class Chunk:
    """One chunk of a batch (BATCH-STEPS-7): lanes parked at one step with the same
    resolved ``with:`` and ``when:``, oldest first."""

    id: str
    """The batch id, also on every log line the shared call prints (BATCH-STEPS-14)."""
    number: int
    """1 for a batch's first chunk, 2 for its second, ..."""
    step_id: str
    params: dict[str, JsonValue]
    query: str
    lanes: tuple[tuple[str, str], ...]
    """(run id, lane key) in the order they were parked."""


@dataclass
class _Attempt:
    """One call of the step (or a run's calls added up): its outputs, or why it failed
    as a whole."""

    outputs: dict[str, Scalar] = field(default_factory=dict[str, Scalar])
    album_outputs: dict[str, dict[str, int]] | None = None
    error: str | None = None
    refused: bool = False
    failed_albums: set[str] = field(default_factory=set[str])

    def add(self, more: _Attempt) -> None:
        """Add one album's call (a failed chunk run again album by album, -13)."""
        for key, value in more.outputs.items():
            old = self.outputs.get(key)
            self.outputs[key] = (
                old + value if isinstance(old, int) and isinstance(value, int) else value
            )
        if more.album_outputs is not None:
            self.album_outputs = {**(self.album_outputs or {}), **more.album_outputs}
        self.failed_albums |= more.failed_albums

    def run_outputs(self, keys: set[str]) -> dict[str, Scalar]:
        """The run's outputs: sums over its albums when the step gives them per album
        (BATCH-STEPS-14), else the call's outputs."""
        if self.album_outputs is None:
            return dict(self.outputs)
        out: dict[str, Scalar] = {}
        for key in keys:
            for name, value in self.album_outputs.get(key, {}).items():
                out[name] = int(out.get(name, 0)) + value
        return out


class BatchEngine(Engine):
    """An ``Engine`` that can also run a chunk of a batch step (F-BATCH-STEPS)."""

    _route: dict[str, RunBook] | None = None
    """Album id -> its run while a shared call runs: log lines and ChangeSets go there."""
    _chunk: Chunk | None = None
    _books: list[RunBook] | None = None
    _specs: dict[str, StepSpec] | None = None
    _is_live: Callable[[str], bool] | None = None

    def _run_is_live(self, run_id: str) -> bool:
        return self._is_live is None or self._is_live(run_id)

    async def run_chunk(
        self, chunk: Chunk, *, is_live: Callable[[str], bool] | None = None
    ) -> list[str]:
        """Run the step for the chunk's lanes. Returns the ids of the still-live runs in
        the chunk, each of which needs a resume job."""
        self._is_live = is_live
        try:
            all_books = [
                self._state[run_id]
                for run_id in dict.fromkeys(r for r, _ in chunk.lanes)
                if self._run_is_live(run_id)
            ]
            if not all_books:
                return []
            specs = {
                book.run.id: next(s for s in book.workflow.steps if s.id == chunk.step_id)
                for book in all_books
            }
            step_type = self.registry.step_type(specs[all_books[0].run.id].uses)
            assert step_type is not None, "validated before the run was created"
            lanes = {book.run.id: self._chunk_lanes(book, chunk) for book in all_books}
            keys = [lane.key for run_lanes in lanes.values() for lane in run_lanes]
            present = (
                {a.id for a in all_books[0].backend.query(Selection(album_ids=tuple(keys)))}
                if keys
                else set[str]()
            )
            for book in all_books:  # BATCH-STEPS-16: an album gone from the library ends its lane
                if not self._run_is_live(book.run.id):
                    lanes[book.run.id] = []
                    continue
                for lane in [ln for ln in lanes[book.run.id] if ln.key not in present]:
                    self._end_lane(book, lane, "gone")
                    lanes[book.run.id].remove(lane)
                self.lanes.save(book.run.id, book.lanes.values())
            books = [b for b in all_books if lanes[b.run.id]]
            if not books:
                return [b.run.id for b in all_books if self._run_is_live(b.run.id)]
            info: dict[str, JsonValue] = {
                "id": chunk.id,
                "chunk": chunk.number,
                "albums": sum(len(v) for v in lanes.values()),
                "runs": len(books),
            }
            records = {
                book.run.id: self._start(book, specs[book.run.id], lanes[book.run.id], info)
                for book in books
            }
            params = step_type.params_model.model_validate(chunk.params)
            trusted = [b for b in books if b.run.trusted]
            attempts: dict[str, _Attempt] = {
                b.run.id: _Attempt(error=NOT_TRUSTED, refused=True)
                for b in books
                if not b.run.trusted
            }
            self._chunk, self._books, self._specs = chunk, books, specs
            try:
                if getattr(step_type, "batch_shared", False) and trusted:
                    shared = await self._shared(trusted, specs, params, chunk, lanes, step_type)
                    attempts |= {b.run.id: shared[b.run.id] for b in trusted}
                for book in trusted if not getattr(step_type, "batch_shared", False) else []:
                    selection = Selection(
                        query=chunk.query,
                        run_id=None if book.in_place else book.run.id,
                        album_ids=tuple(ln.key for ln in lanes[book.run.id]),
                    )
                    attempts[book.run.id] = await self._attempt(
                        book, specs[book.run.id], params, selection
                    )
            finally:
                self._route = self._chunk = self._books = self._specs = None
            for book in books:
                if not self._run_is_live(book.run.id):
                    continue
                self._finish_pass(
                    book,
                    specs[book.run.id],
                    records[book.run.id],
                    lanes[book.run.id],
                    attempts,
                    info,
                )
            return [b.run.id for b in all_books if self._run_is_live(b.run.id)]
        finally:
            self._is_live = None

    def _chunk_lanes(self, book: RunBook, chunk: Chunk) -> list[Lane]:
        """The run's lanes in the chunk that still wait at the step (a cancel, send-back
        or reopen may have taken some out since the chunk was picked)."""
        book.lanes = self.lanes.load(book.run.id)
        out: list[Lane] = []
        for run_id, key in chunk.lanes:
            lane = book.lanes.get(key) if run_id == book.run.id else None
            if (
                lane is not None
                and lane.state == "waiting"
                and lane.position == chunk.step_id
                and any(h.kind == BATCH_HOLD for h in lane.holds)
            ):
                out.append(lane)
        return out

    def _start(
        self, book: RunBook, spec: StepSpec, lanes: list[Lane], info: dict[str, JsonValue]
    ) -> StepRecord:
        """The lanes leave the batch (``lane.resumed``) and the run's pass starts."""
        for lane in lanes:
            lane.state, lane.holds = "active", []
            self._emit_lane(book, "lane.resumed", lane)
        book.pass_lanes = lanes
        record = next(r for r in book.run.steps if r.id == spec.id)
        record.status, record.error, record.started_at = "running", None, self.clock.now()
        data: dict[str, JsonValue] = {
            "uses": spec.uses,
            "pass": len(record.passes) + 1,
            "lanes": len(lanes),
            "batch": info,
        }
        self._emit(book.run, "run.step.started", spec.id, data)
        return record

    async def _shared(
        self,
        books: list[RunBook],
        specs: Mapping[str, StepSpec],
        params: BaseModel,
        chunk: Chunk,
        lanes: Mapping[str, list[Lane]],
        step_type: object,
    ) -> dict[str, _Attempt]:
        """One call for every album (BATCH-STEPS-12). If it fails and had more than one
        album, each album runs again on its own, in order (-13)."""
        route = {ln.key: b for b in books for ln in lanes[b.run.id]}
        self._route = route
        selection = Selection(
            query=chunk.query,
            run_ids=None if any(b.in_place for b in books) else tuple(b.run.id for b in books),
            album_ids=tuple(route),
        )
        first_spec = specs[books[0].run.id]
        whole = await self._attempt(books[0], first_spec, params, selection)
        if whole.error is None or whole.refused or len(route) == 1:
            return {b.run.id: whole for b in books}
        self._broadcast(first_spec.id, f"{whole.error}; running each album on its own", "error")
        out = {b.run.id: _Attempt() for b in books}
        for key, book in route.items():
            if not self._run_is_live(book.run.id):
                continue
            one = Selection(
                query=chunk.query,
                run_id=None if book.in_place else book.run.id,
                album_ids=(key,),
            )
            alone = await self._attempt(book, specs[book.run.id], params, one)
            if alone.error is not None:
                out[book.run.id].failed_albums.add(key)
                self._log(book, specs[book.run.id].id, f"{key}: {alone.error}", "error", key)
            else:
                out[book.run.id].add(alone)
        return out

    async def _attempt(
        self, book: RunBook, spec: StepSpec, params: BaseModel, selection: Selection
    ) -> _Attempt:
        step_type = self.registry.step_type(spec.uses)
        assert step_type is not None
        ctx: StepContext | None = None
        try:
            ctx = self._context(book, spec, params, selection)
            result: StepResult = (
                await self._run_cancellable(book, step_type.run(ctx)) or StepResult()
            )
            attempt = _Attempt(outputs=dict(result.outputs), album_outputs=result.album_outputs)
        except StepRefused as exc:
            attempt = _Attempt(error=str(exc), refused=True)
        except StepFailure as exc:
            attempt = _Attempt(error=str(exc))
        except Exception as exc:  # a bug in a step: still a step failure, never a crash
            attempt = _Attempt(error=f"{type(exc).__name__}: {exc}")
        if ctx is not None:
            for failure in ctx.failed_targets:
                album = ctx._snapshots.album_for(failure.target)  # pyright: ignore[reportPrivateUsage]
                attempt.failed_albums.add(album or failure.target)
        return attempt

    def _finish_pass(
        self,
        book: RunBook,
        spec: StepSpec,
        record: StepRecord,
        lanes: list[Lane],
        attempts: Mapping[str, _Attempt],
        info: dict[str, JsonValue],
    ) -> None:
        """What a pass of the step records in this run (BATCH-STEPS-14), then its lanes
        move on, wait on a ChangeSet, or fail under ``on_error`` (-13, -15)."""
        attempt = attempts[book.run.id]
        keys = {ln.key for ln in lanes}
        failed = keys if attempt.error is not None else attempt.failed_albums & keys
        record.status = "failed" if failed else "succeeded"
        record.error = attempt.error
        record.outputs = attempt.run_outputs(keys) if attempt.error is None else {}
        record.finished_at = self.clock.now()
        record.passes.append(
            PassRecord(
                number=len(record.passes) + 1,
                lanes=len(lanes),
                status=record.status,
                outputs=dict(record.outputs),
                error=record.error,
                started_at=record.started_at,
                finished_at=record.finished_at,
            )
        )
        data: dict[str, JsonValue] = {
            "status": record.status,
            "outputs": cast(dict[str, JsonValue], dict(record.outputs)),
            "failed_targets": [],
            "pass": len(record.passes),
            "lanes": len(lanes),
            "batch": info,
        }
        if record.error is not None:
            data["error"] = book.redactor.redact(record.error)
        if attempt.refused:
            data["refused"] = True
        self._emit(book.run, "run.step.finished", spec.id, redact_data(data, book.redactor))
        ids = [s.id for s in book.workflow.steps]
        at = ids.index(spec.id)
        nxt = ids[at + 1] if at + 1 < len(ids) else None
        self._advance(book, spec, record, lanes, failed, nxt)

    # -- where a shared call's output goes (BATCH-STEPS-14) ------------------------------

    def _emit_from_step(
        self, state: RunBook, step_id: str, type: str, data: dict[str, JsonValue]
    ) -> None:
        if self._route is None or type != "run.step.log":
            if self._run_is_live(state.run.id):
                super()._emit_from_step(state, step_id, type, data)
            return
        target = data.get("target")
        book = self._route.get(target) if isinstance(target, str) else None
        if book is not None:
            if self._run_is_live(book.run.id):
                super()._emit_from_step(book, step_id, type, data)
        else:  # the command's own output can't be split by album: every run gets it
            line, stream = str(data.get("line", "")), str(data.get("stream", "info"))
            self._broadcast(step_id, line, stream)

    def _broadcast(self, step_id: str, line: str, stream: str) -> None:
        assert self._chunk is not None
        assert self._books is not None
        for book in self._books:
            if not self._run_is_live(book.run.id):
                continue
            data: dict[str, JsonValue] = {"stream": stream, "line": line, "batch": self._chunk.id}
            super()._emit_from_step(book, step_id, "run.step.log", data)

    def _log(self, book: RunBook, step_id: str, line: str, stream: str, target: str) -> None:
        if not self._run_is_live(book.run.id):
            return
        data: dict[str, JsonValue] = {"stream": stream, "line": line, "target": target}
        super()._emit_from_step(book, step_id, "run.step.log", data)

    def _propose(
        self,
        state: RunBook,
        spec: StepSpec,
        proposal: ChangeSetProposal,
        current: TargetRef | None,
        snapshots: SnapshotIndex,
        ai_input: ChangeSetAI | None = None,
        *,
        apply_now: bool = False,
        context: ProposalContext | None = None,
    ) -> list[ChangeSet]:
        """A shared call's ChangeSet belongs to its album's run and is journaled there."""
        ref = proposal.targets[0].target if proposal.targets else current
        album = snapshots.album_of(ref) if ref is not None else None
        book = (self._route or {}).get(album or "", state)
        if not self._run_is_live(book.run.id):
            return []
        book_spec = (self._specs or {}).get(book.run.id, spec)
        return super()._propose(
            book,
            book_spec,
            proposal,
            current,
            snapshots,
            ai_input,
            apply_now=apply_now,
            context=context,
        )

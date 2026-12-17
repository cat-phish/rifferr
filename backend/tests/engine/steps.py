"""Step types used only by engine tests."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

from rifferr.backends.base import BackendCapabilities
from rifferr.backends.fake import FakeBackend
from rifferr.core.changeset import ChangeSetProposal, TargetRef
from rifferr.core.selection import Selection
from rifferr.engine import StepContext, StepFailure, StepResult


class _P(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EchoParams(_P):
    message: str = ""
    fail: bool = False
    outputs: dict[str, str | int | bool] = {}


class EchoStep:
    name = "test.echo"
    run_level = True  # LANES-6: runs without albums
    params_model = EchoParams
    requires = BackendCapabilities()

    async def run(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, EchoParams)
        ctx.log(params.message)
        if params.fail:
            raise StepFailure(f"echo failed: {params.message}")
        return StepResult(outputs=dict(params.outputs))


class PerAlbumParams(_P):
    fail_on: list[str] = []
    scope: str = "album"


class PerAlbumStep:
    name = "test.per-album"
    params_model = PerAlbumParams
    requires = BackendCapabilities(query=True)

    async def run(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, PerAlbumParams)
        done = 0
        for album in ctx.albums():
            name = str(album.fields.get("album"))
            if name in params.fail_on:
                ctx.fail_target(album.id, f"could not process {name}")
                continue
            ctx.log(f"processed {name}")
            done += 1
        return StepResult(outputs={"done": done})


class FlakyParams(_P):
    fail_list: str
    """A file naming, one per line, the albums to fail (a cause fixed by editing it)."""


class FlakyStep:
    """Fails the albums its list file names, until the file changes (LANE-RETRY)."""

    name = "test.flaky"
    params_model = FlakyParams
    requires = BackendCapabilities(query=True)

    async def run(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, FlakyParams)
        path = Path(params.fail_list)
        failing = set(path.read_text().split()) if path.exists() else set[str]()
        for album in ctx.albums():
            name = str(album.fields.get("album"))
            if name in failing:
                ctx.fail_target(album.id, f"{name} is broken")
            else:
                ctx.log(f"flaky ok {name}")
        return StepResult()


class SlowParams(_P):
    cooperative: bool = True


class SlowStep:
    name = "test.slow"
    run_level = True  # LANES-6: runs without albums
    params_model = SlowParams
    requires = BackendCapabilities()
    started: asyncio.Event | None = None

    async def run(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, SlowParams)
        if SlowStep.started is not None:
            SlowStep.started.set()
        if params.cooperative:
            while not ctx.cancelled:
                await asyncio.sleep(0.005)
            ctx.log("stopping cleanly")
            return StepResult()
        await asyncio.sleep(3600)
        return StepResult()


class GatedStep:
    """Runs until the test sets ``release`` (WORKER-14: a step that ends on its own)."""

    name = "test.gated"
    run_level = True
    params_model = _P
    requires = BackendCapabilities()
    started: asyncio.Event | None = None
    release: asyncio.Event | None = None

    async def run(self, ctx: StepContext) -> StepResult:
        assert GatedStep.started is not None
        assert GatedStep.release is not None
        GatedStep.started.set()
        await GatedStep.release.wait()
        return StepResult()


class CrashStep:
    name = "test.crash"
    run_level = True  # LANES-6: runs without albums
    params_model = _P
    requires = BackendCapabilities()

    async def run(self, ctx: StepContext) -> StepResult:
        raise RuntimeError("unexpected bug")


class ImportParams(_P):
    path: str


class ImportStep:
    name = "test.import"
    run_level = True  # LANES-6: runs without albums
    params_model = ImportParams
    requires = BackendCapabilities(import_=True)

    async def run(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, ImportParams)
        result = ctx.backend.import_folder(Path(params.path), "quiet", run_id=ctx.run_id)
        return StepResult(outputs={"imported": len(result.imported)})


class ProposeParams(_P):
    set: dict[str, Any] = {}
    """Short form per album: field -> new value."""
    old: dict[str, Any] = {}
    """Explicit ``old`` values for ``set`` fields."""
    delete: list[str] = []
    item_set: dict[str, Any] = {}
    """Field -> new value for every item, as explicit item targets."""
    whole_run: bool = False
    """One proposal for all albums (``set`` + ``item_set``), split by the engine."""
    raw: dict[str, Any] | None = None
    """A literal proposal, proposed once with no current target."""
    rationale: str | None = None


class ProposeStep:
    name = "test.propose"
    params_model = ProposeParams
    requires = BackendCapabilities(query=True, apply=True)

    async def run(self, ctx: StepContext) -> StepResult:
        p = ctx.params
        assert isinstance(p, ProposeParams)
        albums = ctx.albums()
        if p.raw is not None:
            ids = ctx.propose(ChangeSetProposal.model_validate(p.raw))
            return StepResult(outputs={"proposed": len(ids)})

        def album_changes() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            for field, new in p.set.items():
                change: dict[str, Any] = {"field": field, "new": new}
                if field in p.old:
                    change["old"] = p.old[field]
                out.append(change)
            out += [{"field": f, "op": "delete"} for f in p.delete]
            return out

        def targets(album: Any) -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            if album_changes():
                out.append(
                    {"target": {"scope": "album", "id": album.id}, "changes": album_changes()}
                )
            if p.item_set:
                for item in album.items:
                    out.append(
                        {
                            "target": {"scope": "item", "id": item.id},
                            "changes": [{"field": f, "new": v} for f, v in p.item_set.items()],
                        }
                    )
            return out

        ids: list[str] = []
        if p.whole_run:
            every = [t for a in albums for t in targets(a)]
            if every:
                ids = ctx.propose(
                    ChangeSetProposal.model_validate({"targets": every, "rationale": p.rationale})
                )
        else:
            for album in albums:
                if p.item_set:
                    proposal = {"targets": targets(album), "rationale": p.rationale}
                    ids += ctx.propose(ChangeSetProposal.model_validate(proposal))
                elif album_changes():
                    proposal = {"changes": album_changes(), "rationale": p.rationale}
                    ids += ctx.propose(
                        ChangeSetProposal.model_validate(proposal),
                        current=TargetRef(scope="album", id=album.id),
                    )
        return StepResult(outputs={"proposed": len(ids)})


class ReviewOnlyProposeStep(ProposeStep):
    name = "test.propose-reviewed"
    force_review = True


class HoldParams(_P):
    albums: list[str] = []
    kind: str = "import"


class HoldStep:
    """Holds the named albums' lanes with ``ctx.hold`` (LANES-14); ref ``hold-<name>``."""

    name = "test.hold"
    params_model = HoldParams
    requires = BackendCapabilities(query=True)

    async def run(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, HoldParams)
        for album in ctx.albums():
            name = str(album.fields.get("album"))
            if name in params.albums:
                ctx.hold(album.id, params.kind, f"hold-{name}")
        return StepResult()


class HoldPassStep:
    """Holds its whole pass with ``ctx.hold_pass`` (LANES-16); ref ``pass-hold``."""

    name = "test.hold_pass"
    run_level = True
    params_model = _P
    requires = BackendCapabilities(query=True)

    async def run(self, ctx: StepContext) -> StepResult:
        ctx.hold_pass("cleanup", "pass-hold", "the folder")
        return StepResult()


class RemoveParams(_P):
    albums: list[str] = []


class RemoveStep:
    """Removes the named albums from the fake library (LANES-12)."""

    name = "test.remove"
    run_level = True
    params_model = RemoveParams
    requires = BackendCapabilities(query=True)

    async def run(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, RemoveParams)
        backend = ctx.backend
        assert isinstance(backend, FakeBackend)
        for album in ctx.albums():
            if album.fields.get("album") in params.albums:
                backend.remove_album(album.id)
        return StepResult()


class SeenStep:
    """A run-level step that logs the albums of its pass (LANES-6)."""

    name = "test.seen"
    run_level = True
    params_model = _P
    requires = BackendCapabilities(query=True)

    async def run(self, ctx: StepContext) -> StepResult:
        names = sorted(str(a.fields.get("album")) for a in ctx.albums())
        ctx.log("seen: " + ",".join(names))
        return StepResult(outputs={"seen": len(names)})


class BatchParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = ""
    fail_on: str = ""
    apply_now: bool = True


class BatchSeenStep:
    """A batchable, shared per-album step (F-BATCH-STEPS): logs its albums once without a
    target and once per album, sets ``label`` on each, and fails the whole call when an
    album named ``fail_on`` is in it. ``calls`` keeps every call's selection."""

    name = "test.batch"
    batchable = True
    batch_shared = True
    params_model = BatchParams
    requires = BackendCapabilities(query=True, apply=True)
    calls: ClassVar[list[Selection]] = []

    async def run(self, ctx: StepContext) -> StepResult:
        p = ctx.params
        assert isinstance(p, BatchParams)
        self.calls.append(ctx.selection)
        albums = ctx.albums()
        names = sorted(str(a.fields.get("album")) for a in albums)
        ctx.log("batch: " + ",".join(names))
        if p.fail_on and p.fail_on in names:
            raise StepFailure(f"failed on {p.fail_on}")
        for a in albums:
            ctx.log(f"{a.fields.get('album')}: done", target=a.id)
            if p.label:
                ctx.propose(
                    ChangeSetProposal.model_validate(
                        {
                            "targets": [
                                {
                                    "target": {"scope": "album", "id": a.id},
                                    "changes": [{"field": "label", "new": p.label}],
                                }
                            ]
                        }
                    ),
                    apply_now=p.apply_now,
                )
        return StepResult(
            outputs={"albums": len(albums)},
            album_outputs={a.id: {"albums": 1} for a in albums},
        )


class BatchEachStep(BatchSeenStep):
    """Like ``test.batch``, but a chunk runs it once per run, as ``shell`` (-12)."""

    name = "test.batch-each"
    batch_shared = False


ALL = [
    BatchSeenStep(),
    BatchEachStep(),
    GatedStep(),
    HoldStep(),
    HoldPassStep(),
    RemoveStep(),
    SeenStep(),
    EchoStep(),
    PerAlbumStep(),
    FlakyStep(),
    SlowStep(),
    CrashStep(),
    ImportStep(),
    ProposeStep(),
    ReviewOnlyProposeStep(),
]

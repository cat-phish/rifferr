# ruff: noqa: F811  (the shared ``h`` fixture is imported)
"""F-EDITION-RENAMES at the named move: an applied Edition review's library renames wait
on the ``library.move`` card, run with it when accepted, and undo with it
(EDITION-RENAMES-7)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rifferr.appdb import AppChangeSets, AppJournal, AppLanes
from rifferr.appdb_editions import AppEditionReviews
from rifferr.backends.base import RUN_MARKER
from rifferr.core.changeset import ChangeSet
from rifferr.core.selection import Selection
from rifferr.engine import StepTypeRegistry
from rifferr.profile_store import config_root, load_profile
from rifferr.steps.library_editions import LibraryEditionsStep
from rifferr.steps.library_move import LibraryMoveStep
from rifferr.steps.review import ReviewStep
from rifferr.steps.tags_choose import TagsChooseStep
from rifferr.worker import review_jobs
from rifferr.worker.process import Worker
from tests.conftest import wf
from tests.engine.steps import ALL
from tests.worker.test_artist_variants import (
    MOVE_REVIEW,
    NEW,
    VARIANTS,
    VariantHarness,
    by_kind,
    waiting,
)  # fmt: skip
from tests.worker.test_edition_reviews import EditionHarness, h  # noqa: F401
from tests.worker.test_gates import RUN, serving
from tests.worker.test_imports import with_edition_rules


def album(h: EditionHarness, title: str, folder: str, *, run: bool = False) -> str:
    fields: dict[str, Any] = {"albumartist": "GBH", "album": title, "path": folder}
    fields["items"] = [{"title": "t", "track": 1, "path": f"{folder}/1 t.flac"}]
    snap = h.backend.add_album(fields | ({RUN_MARKER: RUN} if run else {}))
    h.backend.album_files(snap.id)
    return snap.id


def folder(h: EditionHarness, album_id: str) -> str:
    (snap,) = h.backend.query(Selection(ids=(album_id,), scope="album"))
    return snap.items[0].path.rsplit("/", 1)[0]


async def at_move(h: EditionHarness, suffixes: dict[str, str]) -> ChangeSet:
    await h.waiting_review()
    assert await h.decide("apply", suffixes) == "succeeded"
    changesets = AppChangeSets(h.db)
    await h.until(lambda: bool(changesets.waiting(run_id=RUN)))
    (stored,) = changesets.waiting(run_id=RUN)
    return stored.changeset


async def accept(h: EditionHarness, cs: ChangeSet) -> str:
    return await h.job_done(await h.supervisor.decide(cs.id, accept=True, by="ui"))


async def test_EDITION_RENAMES_7_the_move_card_carries_the_planned_renames(
    h: EditionHarness,
) -> None:
    new = album(h, "Grace", "/inbox/Grace", run=True)
    old = album(h, "Grace", "/music/GBH/Grace")
    cs = await at_move(h, {old: " (1994)"})
    (planned,) = cs.edition_renames
    assert (planned.album_id, planned.old, planned.new, planned.current) == (
        old, "Grace", "Grace (1994)", "Grace",
    )  # fmt: skip
    assert (planned.src_dir, planned.dst_dir) == ("/music/GBH/Grace", "/music/GBH/Grace (1994)")
    assert planned.problems == []
    assert [f.dst.rsplit("/", 1)[0] for f in cs.files] == ["/music/GBH/Grace"]  # the copy's folder
    assert (h.title(old), folder(h, old)) == ("Grace", "/music/GBH/Grace")  # nothing yet
    assert folder(h, new) == "/inbox/Grace"


async def test_EDITION_RENAMES_7_accept_renames_the_copy_first_then_moves_the_album(
    h: EditionHarness,
) -> None:
    new = album(h, "Grace", "/inbox/Grace", run=True)
    old = album(h, "Grace", "/music/GBH/Grace")
    cs = await at_move(h, {old: " (1994)"})
    assert await accept(h, cs) == "succeeded"
    assert (h.title(old), folder(h, old)) == ("Grace (1994)", "/music/GBH/Grace (1994)")
    assert folder(h, new) == "/music/GBH/Grace"
    (rename,) = h.review().renames
    assert (rename.state, rename.move_changeset_id, len(rename.applied_ids)) == (
        "applied", cs.id, 2,
    )  # fmt: skip
    title = AppChangeSets(h.db).get(rename.applied_ids[0])
    assert title is not None
    assert title.changeset.step_id == "final"  # reopening the move undoes it too
    assert h.reviews.with_pending_renames("main", album_id=new) == []


async def test_EDITION_RENAMES_7_undo_of_the_move_restores_every_copy(
    h: EditionHarness,
) -> None:
    new = album(h, "Grace", "/inbox/Grace", run=True)
    old = album(h, "Grace", "/music/GBH/Grace")
    cs = await at_move(h, {new: " (Legacy)", old: " (1994)"})
    assert await accept(h, cs) == "succeeded"
    assert folder(h, new) == "/music/GBH/Grace (Legacy)"
    (entry,) = AppJournal(h.db).for_changeset(cs.id)
    job = await h.supervisor.undo(entry_id=entry.id, by="ui")
    assert await h.job_done(job) == "succeeded"
    assert (h.title(old), folder(h, old)) == ("Grace", "/music/GBH/Grace")
    assert folder(h, new) == "/inbox/Grace"
    assert h.title(new) == "Grace (Legacy)"  # the review's own title change is its own step
    assert [r.state for r in h.review().renames] == ["dropped"]


async def test_EDITION_RENAMES_7_a_conflict_disables_accept_and_names_the_album(
    h: EditionHarness,
) -> None:
    album(h, "Grace", "/inbox/Grace", run=True)
    old = album(h, "Grace", "/music/GBH/Grace")
    cs = await at_move(h, {old: " (1994)"})
    moved_on = next(a for a in h.backend._albums if a.id == old)  # pyright: ignore[reportPrivateUsage]
    moved_on.fields["album"] = "Grace (Remaster)"  # changed by hand while the card waited
    assert await accept(h, cs) == "failed"
    stored = AppChangeSets(h.db).get(cs.id)
    assert stored is not None
    assert stored.state == "proposed"
    (planned,) = stored.changeset.edition_renames
    assert planned.problems == ["GBH - Grace (Remaster): the title changed to "
                                "'Grace (Remaster)' since the edition review"]  # fmt: skip
    assert (h.title(old), folder(h, old)) == ("Grace (Remaster)", "/music/GBH/Grace")
    assert [r.state for r in h.review().renames] == ["pending"]


async def test_EDITION_RENAMES_7_an_auto_move_still_waits_for_review(h: EditionHarness) -> None:
    album(h, "Grace", "/inbox/Grace", run=True)
    old = album(h, "Grace", "/music/GBH/Grace")
    auto = wf(
        "{id: editions, uses: library.editions, with: {scope: run, move_with: final}}",
        "{id: final, uses: library.move, apply: auto, with: {directory: /music}}",
    )
    h.submit(auto)
    await h.until(lambda: h.state() == "waiting_review")
    assert await h.decide("apply", {old: " (1994)"}) == "succeeded"
    changesets = AppChangeSets(h.db)
    await h.until(lambda: bool(changesets.waiting(run_id=RUN)))
    (stored,) = changesets.waiting(run_id=RUN)
    assert stored.state == "proposed"
    assert h.title(old) == "Grace"


async def test_EDITION_RENAMES_7_rename_only_when_the_album_is_in_place(h: EditionHarness) -> None:
    new = album(h, "Grace", "/music/GBH/Grace", run=True)
    old = album(h, "Grace", "/music/GBH/Grace [old]")
    cs = await at_move(h, {old: " (1994)"})
    assert (cs.files, [r.album_id for r in cs.edition_renames]) == ([], [old])
    assert await accept(h, cs) == "succeeded"
    assert (h.title(old), folder(h, old)) == ("Grace (1994)", "/music/GBH/Grace (1994)")
    assert folder(h, new) == "/music/GBH/Grace"
    await h.until(lambda: h.state() == "succeeded")
    # the album's own entry changed nothing (LIBRARY-MOVE-20a); reopening the move undoes
    job = await h.supervisor.reopen(RUN, new, "final", ["final"], by="ui")
    assert await h.job_done(job) == "succeeded"
    assert (h.title(old), folder(h, old)) == ("Grace", "/music/GBH/Grace [old]")


async def test_EDITION_RENAMES_7_reopening_only_the_move_runs_the_renames_again(
    h: EditionHarness,
) -> None:
    new = album(h, "Grace", "/inbox/Grace", run=True)
    old = album(h, "Grace", "/music/GBH/Grace")
    cs = await at_move(h, {old: " (1994)"})
    assert await accept(h, cs) == "succeeded"
    await h.until(lambda: h.state() == "succeeded")
    job = await h.supervisor.reopen(RUN, new, "final", ["final"], by="ui")
    assert await h.job_done(job) == "succeeded"
    assert (h.title(old), folder(h, old)) == ("Grace", "/music/GBH/Grace")
    (rename,) = h.review().renames
    assert (rename.state, rename.applied_ids, rename.move_changeset_id) == ("pending", [], None)
    changesets = AppChangeSets(h.db)
    await h.until(lambda: bool(changesets.waiting(run_id=RUN)))
    (again,) = changesets.waiting(run_id=RUN)
    assert [r.album_id for r in again.changeset.edition_renames] == [old]


async def test_EDITION_RENAMES_7_rejecting_the_move_drops_the_renames(h: EditionHarness) -> None:
    album(h, "Grace", "/inbox/Grace", run=True)
    old = album(h, "Grace", "/music/GBH/Grace")
    cs = await at_move(h, {old: " (1994)"})
    assert await h.job_done(await h.supervisor.decide(cs.id, accept=False, by="ui")) == "succeeded"
    assert [r.state for r in h.review().renames] == ["dropped"]
    assert h.title(old) == "Grace"


async def test_EDITION_RENAMES_7_a_failed_copy_move_rolls_back_and_can_be_retried(
    h: EditionHarness,
) -> None:
    new = album(h, "Grace", "/inbox/Grace", run=True)
    old = album(h, "Grace", "/music/GBH/Grace")
    cs = await at_move(h, {old: " (1994)"})
    h.backend.fail_files["/music/GBH/Grace/1 t.flac"] = "disk full"
    assert await accept(h, cs) == "failed"
    # the copy's title change ran, its folder move didn't: the title is undone again
    assert (h.title(old), folder(h, old)) == ("Grace", "/music/GBH/Grace")
    assert folder(h, new) == "/inbox/Grace"  # the album's move didn't go ahead
    (rename,) = h.review().renames
    assert (rename.state, rename.applied_ids, rename.move_changeset_id) == ("pending", [], None)
    stored = AppChangeSets(h.db).get(cs.id)
    assert stored is not None
    assert stored.state == "proposed"  # the card waits for another try
    del h.backend.fail_files["/music/GBH/Grace/1 t.flac"]
    assert await accept(h, cs) == "succeeded"
    assert (h.title(old), folder(h, old)) == ("Grace (1994)", "/music/GBH/Grace (1994)")
    assert folder(h, new) == "/music/GBH/Grace"


async def test_EDITION_RENAMES_7_a_failed_album_move_rolls_the_copies_back(
    h: EditionHarness,
) -> None:
    new = album(h, "Grace", "/inbox/Grace", run=True)
    old = album(h, "Grace", "/music/GBH/Grace")
    cs = await at_move(h, {old: " (1994)"})
    h.backend.fail_files["/inbox/Grace/1 t.flac"] = "disk full"  # the album's own first file
    assert await accept(h, cs) == "failed"
    assert AppLanes(h.db).load(RUN)[new].state == "failed"  # LIBRARY-MOVE-10
    # the copy went first; the album's move changed nothing, so the copy is put back
    assert (h.title(old), folder(h, old)) == ("Grace", "/music/GBH/Grace")
    assert folder(h, new) == "/inbox/Grace"
    (rename,) = h.review().renames
    assert rename.applied_ids == []


async def test_EDITION_RENAMES_7_a_partial_album_move_undoes_with_the_copies(
    h: EditionHarness,
) -> None:
    fields: dict[str, Any] = {"albumartist": "GBH", "album": "Grace", RUN_MARKER: RUN}
    fields["items"] = [
        {"title": "t", "track": 1, "path": "/inbox/Grace/1 t.flac"},
        {"title": "u", "track": 2, "path": "/inbox/Grace/2 u.flac"},
    ]
    new = h.backend.add_album(fields).id
    h.backend.album_files(new)
    old = album(h, "Grace", "/music/GBH/Grace")
    cs = await at_move(h, {old: " (1994)"})
    h.backend.fail_files["/inbox/Grace/2 u.flac"] = "disk full"  # after the first file moved
    assert await accept(h, cs) == "failed"
    (entry,) = AppJournal(h.db).for_changeset(cs.id)
    assert entry.state == "partial"
    assert folder(h, old) == "/music/GBH/Grace (1994)"
    del h.backend.fail_files["/inbox/Grace/2 u.flac"]
    assert await h.job_done(await h.supervisor.undo(entry_id=entry.id, by="ui")) == "succeeded"
    assert (h.title(old), folder(h, old)) == ("Grace", "/music/GBH/Grace")  # one unit
    assert folder(h, new) == "/inbox/Grace"


class MixedHarness(VariantHarness):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        steps = [*ALL, ReviewStep(), TagsChooseStep(), LibraryEditionsStep(), LibraryMoveStep()]
        self.worker = Worker(
            load_profile(config_root(), "main"), self.db, StepTypeRegistry(steps),
            self.backend, self._send,
        )  # fmt: skip
        with_edition_rules(self, None)  # type: ignore[arg-type]
        self.editions = AppEditionReviews(self.db)


async def test_EDITION_RENAMES_7_mixed_with_an_artist_variant_rename(tmp_path: Path) -> None:
    h = MixedHarness(tmp_path)
    async with serving(h):
        h.library_album()  # "Old" by the old spelling: the variant rename moves it
        h.library_album(NEW, "New")  # a library copy of the incoming album
        h.incoming()
        source = wf(
            VARIANTS % "",
            "{id: editions, uses: library.editions, with: {scope: run, move_with: into}}",
            MOVE_REVIEW,
        )
        review = await waiting(h, source)
        await h.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "rename").key)
        await h.until(lambda: bool(h.editions.pending(run_id=RUN)))
        await h.until(lambda: h.state() == "waiting_review")
        (edition,) = h.editions.pending(run_id=RUN)
        copy = next(c.copy_id for c in edition.copies if c.copy_id != edition.album_id)
        job = await review_jobs.decide_edition(
            h.supervisor, edition.id, "apply", {copy: " (1994)"}, by="ui"
        )
        await h.until(lambda: bool(h.changesets.waiting(run_id=RUN)))
        assert getattr(h.db.job(job), "state", None) == "succeeded"
        (stored,) = h.changesets.waiting(run_id=RUN)
        cs = stored.changeset
        assert (len(cs.variant_renames), [r.album_id for r in cs.edition_renames]) == (1, [copy])
        await h.supervisor.decide(cs.id, accept=True, by="ui")
        await h.until(lambda: h.state() == "succeeded")
        assert h.album_named("Old")["albumartist"] == NEW
        assert h.album_named("New (1994)")["_path"] == f"/library/{NEW}/New (1994)/1 t.flac"
        assert h.album_named("New")["_path"] == f"/library/{NEW}/New/1 n.flac"
    h.db.close()

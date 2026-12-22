"""Rename and retry from a move conflict (F-EDITION-RENAMES EDITION-RENAMES-9 .. -12): the
card's rename offers, the journaled renames before the retry, and undoing them."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from rifferr.backends.fake import FakeBackend
from rifferr.core.moves import MoveConflict, MoveDecision, MovePlan, MoveRename, MoveSettings
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot
from rifferr.steps.move_renames import plan, rename_offer
from tests.worker.test_gates import RUN, serving
from tests.worker.test_move_conflicts import MOVE, SRC, TAKEN, MoveHarness

DST = "/music/The Beatles/Abbey Road"
DELUXE = "/music/The Beatles/Abbey Road (Deluxe)/1 Come Together.flac"
REMASTER = "/music/The Beatles/Abbey Road (Remaster)/1 Come Together.flac"


class Editions(MoveHarness):
    def setup(self) -> str:
        """The run's Abbey Road, and another edition already in its destination folder."""
        self.beatles()  # the run album, plus a file at TAKEN
        other = self.backend.add_album(
            {
                "albumartist": "The Beatles",
                "album": "Abbey Road",
                "items": [{"title": "Come Together", "track": 1, "path": TAKEN}],
            }
        )
        return other.id

    def album(self, album_id: str) -> AlbumSnapshot:
        [found] = self.backend.query(Selection(ids=(album_id,)))
        return found

    def run_album(self) -> AlbumSnapshot:
        [found] = self.backend.query(Selection(run_id=RUN))
        return found

    async def conflict(self) -> MoveConflict:
        self.submit(MOVE)
        await self.until(lambda: self.state() == "waiting_review")
        (conflict,) = self.moves.pending(run_id=RUN)
        return conflict

    async def retry(self, conflict: MoveConflict, album_id: str, title: str) -> Any:
        answer = MoveDecision(decision="retry", rename=MoveRename(album_id=album_id, album=title))
        job_id = await self.supervisor.decide_move(conflict.id, answer, by="ui")
        assert job_id is not None
        await self.until(
            lambda: (j := self.db.job(job_id)) is not None and j.state not in ("queued", "running")
        )
        return self.db.job(job_id)


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Editions]:
    harness = Editions(tmp_path)
    async with serving(harness):
        yield harness
    harness.db.close()


async def test_EDITION_RENAMES_9_card_offers_both_renames(h: Editions) -> None:
    other = h.setup()
    conflict = await h.conflict()
    assert conflict.rename is not None
    assert conflict.rename.album == "Abbey Road"
    assert conflict.rename.blocker is not None
    assert (conflict.rename.blocker.album_id, conflict.rename.blocker.album) == (
        other,
        "Abbey Road",
    )
    assert conflict.rename.blocker_reason is None


async def test_EDITION_RENAMES_9_no_album_in_the_way_gives_a_reason(h: Editions) -> None:
    h.beatles()  # only a stray file in the destination
    conflict = await h.conflict()
    assert conflict.rename is not None
    assert conflict.rename.blocker is None
    assert conflict.rename.blocker_reason == f"no library album is in {DST}"


def _offer_backend(*extra: dict[str, Any]) -> tuple[FakeBackend, MovePlan, MoveSettings]:
    backend = FakeBackend()
    run = backend.add_album(
        {
            "albumartist": "The Beatles",
            "album": "Abbey Road",
            "path": SRC,
            "items": [{"title": "Come Together", "track": 1}],
        }
    )
    backend.album_files(run.id)
    for spec in extra:
        backend.add_album(spec)
    for album in backend.query(Selection()):
        backend.add_files({i.path: i.path for i in album.items})
    settings = MoveSettings(directory="/music")
    moved = plan(backend, run.id, settings)
    assert moved is not None
    return backend, moved, settings


def _blocker(**over: Any) -> dict[str, Any]:
    items = [{"title": "Come Together", "track": 1, "path": TAKEN}, *over.pop("more", [])]
    return {"albumartist": "The Beatles", "album": "Abbey Road", "items": items, **over}


def test_EDITION_RENAMES_9_unavailable_blocker_reasons() -> None:
    outside = [{"title": "Something", "track": 2, "path": "/elsewhere/2 Something.flac"}]
    backend, moved, settings = _offer_backend(_blocker(more=outside))
    offer = rename_offer(backend, moved, settings, set())
    assert offer is not None
    assert offer.blocker is None
    assert offer.blocker_reason == "The Beatles - Abbey Road has files outside /music"

    backend, moved, settings = _offer_backend(_blocker())
    [other] = [a.id for a in backend.query(Selection()) if a.id != moved.album.id]
    offer = rename_offer(backend, moved, settings, {other})
    assert offer is not None
    assert offer.blocker is None
    assert offer.blocker_reason == "The Beatles - Abbey Road is in an unfinished run"

    second = {"title": "Something", "track": 2, "path": f"{DST}/2 Something.flac"}
    backend, moved, settings = _offer_backend(
        _blocker(), {"albumartist": "The Beatles", "album": "Other", "items": [second]}
    )
    offer = rename_offer(backend, moved, settings, set())
    assert offer is not None
    assert offer.blocker is None
    assert offer.blocker_reason == f"2 library albums are in {DST}"


async def test_EDITION_RENAMES_10_rename_this_album_then_move(h: Editions) -> None:
    other = h.setup()
    conflict = await h.conflict()
    job = await h.retry(conflict, conflict.album_id, "Abbey Road (Deluxe)")
    assert job.state == "succeeded", job.error
    await h.until(lambda: h.state() == "succeeded")  # no extra tag or move review
    run_album = h.run_album()
    assert run_album.fields["album"] == "Abbey Road (Deluxe)"
    assert run_album.items[0].path == DELUXE
    assert h.album(other).items[0].path == TAKEN  # the other edition is left alone
    applied = [s.changeset for s in h.changesets.for_run(RUN, "applied")]
    assert [bool(cs.files) for cs in applied] == [False, True]  # title, then the move
    stored = h.moves.get(conflict.id)
    assert stored is not None
    assert stored.state == "moved"


async def test_EDITION_RENAMES_10_stale_title_or_foreign_album_is_refused(h: Editions) -> None:
    h.setup()
    conflict = await h.conflict()
    job = await h.retry(conflict, "album-999", "X")
    assert job.state == "failed"
    stored = h.moves.get(conflict.id)
    assert stored is not None
    assert stored.state == "pending"
    assert stored.conflicts[0] == "not renamed: this card can't rename album album-999"
    assert stored.rename is not None
    # the card was made when the title was different: refused, nothing renamed
    h.moves.release(stored.model_copy(update={"rename": stored.rename.model_copy(
        update={"album": "Abbey Road (old)"})}))  # fmt: skip
    job = await h.retry(conflict, conflict.album_id, "Abbey Road (Deluxe)")
    assert job.state == "failed"
    stored = h.moves.get(conflict.id)
    assert stored is not None
    assert stored.state == "pending"
    assert stored.conflicts[0].startswith("not renamed: the title changed to 'Abbey Road'")
    assert h.run_album().fields["album"] == "Abbey Road"
    assert not h.changesets.for_run(RUN, "applied")
    assert h.state() == "waiting_review"


async def test_EDITION_RENAMES_11_rename_the_album_in_the_way_then_move(h: Editions) -> None:
    other = h.setup()
    conflict = await h.conflict()
    job = await h.retry(conflict, other, "Abbey Road (Remaster)")
    assert job.state == "succeeded", job.error
    await h.until(lambda: h.state() == "succeeded")
    blocker = h.album(other)
    assert blocker.fields["album"] == "Abbey Road (Remaster)"
    assert blocker.items[0].path == REMASTER
    assert "date_added" not in blocker.fields  # never stamped
    assert h.run_album().items[0].path == TAKEN
    title, moved, original = [s.changeset for s in h.changesets.for_run(RUN, "applied")]
    assert title.first_target().id == other
    assert not title.files
    assert [c.field for _, c in title.field_changes()] == ["album"]
    assert moved.album is not None
    assert moved.album.id == other
    assert moved.files
    assert moved.stamp is None
    assert not moved.targets
    assert original.album is not None
    assert original.album.id == conflict.album_id


async def test_EDITION_RENAMES_11_blocker_destination_checked_before_any_change(
    h: Editions,
) -> None:
    other = h.setup()
    h.backend.add_files({REMASTER: "a stray file"})
    conflict = await h.conflict()
    job = await h.retry(conflict, other, "Abbey Road (Remaster)")
    assert job.state == "failed"
    stored = h.moves.get(conflict.id)
    assert stored is not None
    assert stored.state == "pending"
    assert REMASTER in stored.conflicts[0]
    assert h.album(other).fields["album"] == "Abbey Road"  # nothing renamed
    assert not h.changesets.for_run(RUN, "applied")


async def test_EDITION_RENAMES_11_failed_blocker_move_stops_the_retry(h: Editions) -> None:
    other = h.setup()
    conflict = await h.conflict()
    h.backend.fail_files[REMASTER] = "disk full"
    job = await h.retry(conflict, other, "Abbey Road (Remaster)")
    assert job.state == "failed"
    stored = h.moves.get(conflict.id)
    assert stored is not None
    assert stored.state == "pending"
    assert stored.conflicts[0].startswith("not renamed: rename to 'Abbey Road (Remaster)'")
    assert h.run_album().items[0].path.startswith(SRC)  # the original move didn't run
    blocker = h.album(other)  # its title change stays applied and undoable
    assert (blocker.fields["album"], blocker.items[0].path) == ("Abbey Road (Remaster)", TAKEN)
    assert h.state() == "waiting_review"


async def test_EDITION_RENAMES_12_still_conflicting_after_rename_stays_pending(
    h: Editions,
) -> None:
    other = h.setup()
    h.backend.add_files({DELUXE: "yet another copy"})
    conflict = await h.conflict()
    job = await h.retry(conflict, conflict.album_id, "Abbey Road (Deluxe)")
    assert job.state == "failed"
    stored = h.moves.get(conflict.id)
    assert stored is not None
    assert (stored.state, stored.attempts) == ("pending", 1)
    assert stored.dst_dir == DELUXE.rsplit("/", 1)[0]
    assert any(DELUXE in c for c in stored.conflicts)
    assert stored.rename is not None
    assert stored.rename.album == "Abbey Road (Deluxe)"
    assert stored.rename.blocker is None  # no album owns the new destination
    assert h.run_album().fields["album"] == "Abbey Road (Deluxe)"  # stays applied
    assert len(h.changesets.for_run(RUN, "applied")) == 1
    assert h.album(other).items[0].path == TAKEN


async def test_EDITION_RENAMES_11_undo_run_restores_both_albums(h: Editions) -> None:
    other = h.setup()
    conflict = await h.conflict()
    job = await h.retry(conflict, other, "Abbey Road (Remaster)")
    assert job.state == "succeeded", job.error
    await h.until(lambda: h.state() == "succeeded")
    undo_id = await h.supervisor.undo(run_id=RUN, by="ui")
    await h.until(
        lambda: (j := h.db.job(undo_id)) is not None and j.state not in ("queued", "running")
    )
    undone = h.db.job(undo_id)
    assert undone is not None
    assert undone.state == "succeeded", undone.result
    blocker = h.album(other)
    assert (blocker.fields["album"], blocker.items[0].path) == ("Abbey Road", TAKEN)
    assert h.run_album().items[0].path.startswith(SRC)

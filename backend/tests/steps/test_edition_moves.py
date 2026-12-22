"""Planning pending edition renames at the named move (F-EDITION-RENAMES
EDITION-RENAMES-7): what blocks accepting the move, and which of the run album's
conflicts only a copy moving out of its destination causes."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from rifferr.backends.fake import FakeBackend
from rifferr.core.edition_reviews import EditionRename, EditionReview
from rifferr.core.editions import EditionVerdict
from rifferr.core.moves import MovePlan, MoveSettings
from rifferr.core.selection import Selection
from rifferr.steps.edition_moves import for_move, undo_order

SETTINGS = MoveSettings(directory="/music")


def album(backend: FakeBackend, title: str, folder: str) -> str:
    snap = backend.add_album(
        {
            "albumartist": "GBH",
            "album": title,
            "path": folder,
            "items": [{"title": "t", "track": 1}],
        }
    )
    backend.album_files(snap.id)
    return snap.id


def review(run_album: str, *renames: tuple[str, str]) -> EditionReview:
    return EditionReview(
        id="e1", profile="main", run_id="r1", step_id="editions", album_id=run_album,
        label="GBH - Grace", copies=[], verdict=EditionVerdict(), move_with="final",
        rules="rules/editions.yaml", created_at=datetime(2026, 1, 1, tzinfo=UTC), state="applied",
        renames=[
            EditionRename(album_id=a, label=f"GBH - {a}", old="Grace", new=new,
                          move_step_id="final")
            for a, new in renames
        ],
    )  # fmt: skip


def run_plan(backend: FakeBackend, album_id: str) -> MovePlan:
    (plan,) = backend.plan_moves(
        Selection(ids=(album_id,), scope="album"), mode="move", formats=None,
        directory=Path("/music"),
    )  # fmt: skip
    return plan


def test_EDITION_RENAMES_7_conflicts_of_a_copy_moving_out_are_cleared() -> None:
    backend = FakeBackend()
    new = album(backend, "Grace", "/inbox/Grace")
    old = album(backend, "Grace", "/music/GBH/Grace")
    plan = run_plan(backend, new)
    assert plan.conflicts  # the copy sits in the run album's destination
    cleared, (planned,) = for_move(backend, [review(new, (old, "Grace (1994)"))], plan, SETTINGS,
                                   {new})  # fmt: skip
    assert cleared.conflicts == []
    assert (planned.dst_dir, planned.problems, planned.moves()) == (
        "/music/GBH/Grace (1994)", [], True,
    )  # fmt: skip


def test_EDITION_RENAMES_7_problems_name_the_album_and_keep_the_conflicts() -> None:
    backend = FakeBackend()
    new = album(backend, "Grace", "/inbox/Grace")
    old = album(backend, "Grace", "/music/GBH/Grace")
    away = album(backend, "Grace", "/elsewhere/Grace")
    plan = run_plan(backend, new)
    kept, planned = for_move(
        backend,
        [review(new, (old, "Grace"), (away, "Grace (1994)"), ("gone", "Grace (CD)"))],
        plan,
        SETTINGS,
        {new, old},
    )
    assert kept.conflicts == plan.conflicts  # a blocked rename clears nothing
    assert planned[0].problems == [
        "GBH - Grace is in an unfinished run",
        "GBH - Grace: its new folder /music/GBH/Grace is also GBH - Grace's",
    ]
    assert planned[1].problems == ["GBH - Grace has files outside /music"]
    assert planned[2].problems == ["GBH - gone is no longer in the library"]


def test_EDITION_RENAMES_7_two_copies_to_one_folder_collide() -> None:
    backend = FakeBackend()
    new = album(backend, "Grace (Legacy)", "/inbox/Grace")
    a = album(backend, "Grace", "/music/GBH/Grace")
    b = album(backend, "Grace", "/music/GBH/Grace [2]")
    renames = [(a, "Grace (1994)"), (b, "Grace (1994)")]
    _, planned = for_move(backend, [review(new, *renames)], run_plan(backend, new), SETTINGS, set())
    assert planned[0].problems == []
    assert planned[1].problems == [
        "GBH - Grace: its new folder /music/GBH/Grace (1994) is also GBH - Grace's"
    ]


def test_EDITION_RENAMES_7_undo_order_is_newest_first_for_this_move() -> None:
    r = review("n", ("a", "Grace (1994)"), ("b", "Grace (CD)"))
    r.renames[0].applied_ids, r.renames[0].move_changeset_id = ["t1", "m1"], "cs"
    r.renames[1].applied_ids, r.renames[1].move_changeset_id = ["t2"], "other"
    assert undo_order([r], "cs", lambda cs_id: [f"{cs_id}-j1", f"{cs_id}-j2"]) == [
        "m1-j2", "m1-j1", "t1-j2", "t1-j1",
    ]  # fmt: skip

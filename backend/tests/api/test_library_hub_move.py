"""F-LIBRARY-HUB LIBRARY-HUB-17 .. -24: move files after a bulk edit, and the same folder
rules (``ui.move_with``) for the "Out-of-place paths" card."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from beets.library import Item

from rifferr.api.models import LibraryBulkEditBody
from rifferr.api.move_with import MoveWith
from rifferr.api.routes.library import bulk_edit_source
from rifferr.backends.base import RUN_MARKER
from rifferr.core.profile import UiSettings
from rifferr.core.selection import Selection
from rifferr.core.workflow import load_workflow
from rifferr.engine import RunState, StepTypeRegistry
from rifferr.engine.moves import InMemoryMoveConflictStore
from rifferr.profile_store import config_root, profile_dir
from rifferr.steps.library_move import LibraryMoveStep
from tests.api.conftest import Api, real_api
from tests.backends.beets.conftest import BeetsEnv
from tests.backends.beets.conftest import beets_env as beets_env
from tests.engine.conftest import Harness
from tests.engine.steps import ALL

MOVE_WORKFLOW = """\
name: main
vars:
  library: {}
steps:
  - id: final-move
    uses: library.move
    with:
      directory: "{{ vars.library }}"
      paths:
        - {query: default, format: "$albumartist/$album"}
      stamp: {field: date_added}
      show: {album: [albumartist]}
      artifacts: ["*.log"]
      art_in_subfolders: true
  - id: tag
    uses: tags.script
    with: {actions: [{name: x, set: {comments: hi}}]}
"""


def _profile(move_with: str | None, library: str = "/music") -> None:
    path = profile_dir(config_root(), "main") / "profile.yaml"
    text = path.read_text(encoding="utf-8").replace("vars: {}\n", f"vars:\n  library: {library}\n")
    if move_with is not None:
        text += f"ui:\n  move_with: {move_with}\n"
    path.write_text(text, encoding="utf-8")


def _ok_move_with() -> MoveWith:
    return MoveWith(
        "main.yaml#final-move",
        "main.yaml",
        "final-move",
        settings={
            "paths": [{"query": "default", "format": "$albumartist/$album"}],
            "artifacts": ["*.log"],
        },
        directory="/music/{{ odd }}",
    )


# -- LIBRARY-HUB-17: shape only -------------------------------------------------------


@pytest.mark.parametrize("value", ["main.yaml#final-move", "my wf.yml#x", "a.yaml#b"])
def test_LIBRARY_HUB_17_move_with_shape_accepted(value: str) -> None:
    assert UiSettings(move_with=value).move_with == value


@pytest.mark.parametrize(
    "value",
    [
        "main#final-move",
        "main.yaml",
        "main.yaml#",
        "a.yaml#b#c",
        "sub/a.yaml#x",
        "..a.yaml#x",
        "a\\b.yaml#x",
        "main.txt#x",
    ],
)
def test_LIBRARY_HUB_17_move_with_shape_refused(value: str) -> None:
    with pytest.raises(ValueError, match="move_with"):
        UiSettings(move_with=value)


# -- LIBRARY-HUB-18: status in /library/config ------------------------------------------


async def _move_with(api: Api) -> Any:
    r = await api.client.get("/api/profiles/main/library/config")
    assert r.status_code == 200, r.text
    return r.json()["move_with"]


async def test_LIBRARY_HUB_18_config_reports_move_with_problems(api: Api) -> None:
    assert await _move_with(api) is None
    _profile("main.yaml#final-move")
    assert await _move_with(api) == {
        "value": "main.yaml#final-move",
        "problem": "main.yaml is not a workflow file in the profile's workflows folder",
    }
    api.add_workflow("main", MOVE_WORKFLOW)
    assert await _move_with(api) == {"value": "main.yaml#final-move", "problem": None}
    api.add_workflow("main", MOVE_WORKFLOW.replace("id: final-move", "id: other"))
    assert (await _move_with(api))["problem"] == "main.yaml has no step final-move"
    api.add_workflow(
        "main",
        MOVE_WORKFLOW.replace("id: final-move", "id: mover").replace("id: tag", "id: final-move"),
    )
    assert (await _move_with(api))["problem"] == (
        "step final-move in main.yaml is tags.script, not library.move"
    )
    api.add_workflow("main", "name: main\nsteps: nope\n")
    assert (await _move_with(api))["problem"].startswith("main.yaml is not a valid workflow:")


# -- LIBRARY-HUB-20, -21: the bulk-edit run ---------------------------------------------


def test_LIBRARY_HUB_21_run_copies_only_the_folder_rules() -> None:
    body = LibraryBulkEditBody(
        album_ids=["a1", "a2"], move=True, set={"albumartist": "Culture Shock (2)"}
    )
    src, run_vars = bulk_edit_source(body, _ok_move_with())
    workflow, _ = load_workflow(src)
    assert run_vars == {"v0": "Culture Shock (2)"}
    select, edit, move = workflow.steps
    assert select.with_ == {"query": "", "all": True, "album_ids": ["a1", "a2"]}
    assert edit.apply == "review"
    assert (move.id, move.uses, move.apply, move.when) == ("move", "library.move", "auto", None)
    assert move.with_ == {
        "mode": "move",
        "paths": [{"query": "default", "format": "$albumartist/$album"}],
        "artifacts": ["*.log"],
        "directory": "/music/{{ '{{' }} odd }}",  # resolved, then escaped as literal text
        "in_library_only": True,
    }
    assert workflow.description == (
        "Accepting also moves the album's folder to match the new tags "
        "(folder rules: final-move in main.yaml)"
    )


def test_LIBRARY_HUB_20_without_move_the_run_is_unchanged() -> None:
    src, _ = bulk_edit_source(LibraryBulkEditBody(query="x", set={"comments": "y"}))
    workflow, _ = load_workflow(src)
    assert [s.id for s in workflow.steps] == ["select", "edit"]
    assert workflow.description is None


async def test_LIBRARY_HUB_20_query_or_album_ids_not_both(api: Api) -> None:
    url = "/api/profiles/main/library/bulk-edit"
    both = await api.client.post(url, json={"query": "x", "album_ids": ["a"], "delete": ["b"]})
    assert both.status_code == 400
    empty = await api.client.post(url, json={"album_ids": [], "delete": ["b"]})
    assert empty.status_code == 400
    many = await api.client.post(url, json={"album_ids": ["a"] * 1001, "delete": ["b"]})
    assert many.status_code == 400


async def test_LIBRARY_HUB_21_move_refused_without_a_usable_move_with(api: Api) -> None:
    url = "/api/profiles/main/library/bulk-edit"
    body = {"query": "x", "set": {"comments": "y"}, "move": True}
    unset = await api.client.post(url, json=body)
    assert (unset.status_code, unset.json()["error"]["code"]) == (409, "move_with_invalid")
    _profile("main.yaml#final-move")
    missing = await api.client.post(url, json=body)
    assert missing.status_code == 409
    assert "not a workflow file" in missing.json()["error"]["message"]


async def _review_items(api: Api, run_id: str) -> list[dict[str, Any]]:
    for _ in range(300):
        run = (await api.client.get(f"/api/runs/{run_id}")).json()
        assert run["state"] not in ("failed", "cancelled"), run
        if run["state"] == "waiting_review":
            break
        await asyncio.sleep(0.05)
    queue = (await api.client.get("/api/review", params={"profile": "main"})).json()
    return [q for q in queue if q["run_id"] == run_id]


async def test_LIBRARY_HUB_21a_cards_carry_the_move_notice(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RIFFERR_TEST_MAIN_LIBRARY", "1")
    _profile("main.yaml#final-move")
    api.add_workflow("main", MOVE_WORKFLOW)
    page = (await api.client.get("/api/profiles/main/library", params={"limit": 4})).json()
    ids, rest = [a["id"] for a in page["albums"]][:2], [a["id"] for a in page["albums"]][2:4]
    r = await api.client.post(
        "/api/profiles/main/library/bulk-edit",
        json={"album_ids": ids, "move": True, "set": {"comments": "z"}},
    )
    assert r.status_code == 202, r.text
    items = await _review_items(api, r.json()["id"])
    assert sorted(i["changeset"]["targets"][0]["target"]["id"] for i in items) == sorted(ids)
    assert {i["notice"] for i in items} == {
        "Accepting also moves the album's folder to match the new tags "
        "(folder rules: final-move in main.yaml)"
    }
    other = await api.client.post(
        "/api/profiles/main/library/bulk-edit", json={"album_ids": rest, "set": {"comments": "q"}}
    )
    plain = await _review_items(api, other.json()["id"])
    assert rest
    assert [i["notice"] for i in plain] == [None] * len(rest)


# -- LIBRARY-HUB-22, -23: the move step leaves outside and held albums alone -------------


@pytest.fixture
def h() -> Harness:
    harness = Harness()
    harness.engine.registry = StepTypeRegistry([*ALL, LibraryMoveStep()])
    return harness


def _start(h: Harness, path: str, apply: str = "auto") -> Any:
    text = (
        "name: m\nsteps:\n  - id: move\n    uses: library.move\n"
        f"    apply: {apply}\n    with: {{directory: /music, in_library_only: true}}\n"
    )
    run = h.run(text)
    album = h.backend.add_album(
        {
            "albumartist": "Culture Shock",
            "album": "Go Wild",
            RUN_MARKER: run.id,
            "path": path,
            "items": [{"title": "One", "track": 1}],
        }
    )
    h.backend.album_files(album.id)
    return run


async def test_LIBRARY_HUB_22_album_outside_the_library_folder_is_not_moved(h: Harness) -> None:
    run = _start(h, "/staging/Go Wild")
    await h.engine.execute(run)
    assert run.state is RunState.succeeded, h.logs(run, "error")
    assert "Culture Shock - Go Wild: outside the library folder, not moved" in h.logs(run)
    assert h.engine.changesets.for_run(run.id) == []
    [album] = h.backend.query(Selection())
    assert album.items[0].path.startswith("/staging/Go Wild/")


async def test_LIBRARY_HUB_22_album_held_by_another_run_is_not_moved(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _start(h, "/music/old/Go Wild")
    [album] = h.backend.query(Selection())
    monkeypatch.setattr(h.engine.lanes, "busy", lambda _run: {album.id: "other-run"})
    await h.engine.execute(run)
    assert "Culture Shock - Go Wild: still in another run, not moved" in h.logs(run)
    assert h.engine.changesets.for_run(run.id) == []


async def test_LIBRARY_HUB_22_album_inside_moves_automatically(h: Harness) -> None:
    run = _start(h, "/music/old/Go Wild")
    await h.engine.execute(run)
    assert run.state is RunState.succeeded, h.logs(run, "error")
    [album] = h.backend.query(Selection())
    assert not album.items[0].path.startswith("/music/old/")


async def test_LIBRARY_HUB_23_conflict_still_waits_although_apply_is_auto(h: Harness) -> None:
    run = _start(h, "/music/old/Go Wild")
    [album] = h.backend.query(Selection())
    [dest] = [
        p.dst
        for p in h.backend.plan_moves(
            Selection(), mode="move", formats=None, directory=Path("/music")
        )[0].files
    ]
    h.backend.add_files({dest: "someone else's file"})
    await h.engine.execute(run)
    assert run.state is RunState.waiting_review
    moves = h.engine.moves
    assert isinstance(moves, InMemoryMoveConflictStore)
    assert [c.album_id for c in moves.items.values()] == [album.id]


# -- LIBRARY-HUB-24: Out-of-place paths with ui.move_with ---------------------------------


def _add(env: BeetsEnv, album: str, folder: Path | str) -> None:
    with env.backend().library() as lib:
        item = Item(path=f"{folder}/1.flac".encode(), album=album, albumartist="Band", title="t")
        lib.add_album([item])


async def test_LIBRARY_HUB_24_path_drift_uses_move_with_rules(beets_env: BeetsEnv) -> None:
    lib = beets_env.root / "music-lib"
    _add(beets_env, "Inside", lib / "wrong" / "Inside")
    _add(beets_env, "Outside", "/staging/Outside")
    async with real_api(beets_env.root, beets_env.beetsdir) as api:
        _profile("main.yaml#final-move", library=str(lib))
        api.add_workflow("main", MOVE_WORKFLOW)
        r = await api.client.get("/api/profiles/main/library/path-drift")
        assert r.status_code == 200, r.text
        body = r.json()
        assert [a["label"] for a in body["albums"]] == ["Band - Inside"]
        assert body["albums"][0]["expected_dir"] == str(lib / "Band")  # file: Band/Inside.flac
        assert body["drifted"] == 1
        assert [a["label"] for a in body["outside"]] == ["Band - Outside"]

        run = await api.client.post(
            "/api/profiles/main/library/actions/run", json={"kind": "move", "query": ""}
        )
        assert run.status_code == 202, run.text
        job = api.state.db.job_for_run(run.json()["id"])
        assert job is not None
        workflow, _ = load_workflow(str(job.payload["source"]))
        move = workflow.steps[-1]
        assert move.apply == "review"
        assert move.with_ == {
            "paths": [{"query": "default", "format": "$albumartist/$album"}],
            "artifacts": ["*.log"],
            "art_in_subfolders": True,
            "directory": str(lib),
            "in_library_only": True,
        }

        api.add_workflow("main", "name: main\nsteps: nope\n")
        bad = await api.client.get("/api/profiles/main/library/path-drift")
        assert (bad.status_code, bad.json()["error"]["code"]) == (409, "move_with_invalid")
        bad_run = await api.client.post(
            "/api/profiles/main/library/actions/run", json={"kind": "move", "query": ""}
        )
        assert bad_run.status_code == 409

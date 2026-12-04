"""F-REVIEW-CONTEXT routes: the shown album fields and the track list, both read-only
(REVIEW-CONTEXT-6, -7, -8)."""

from __future__ import annotations

from typing import Any

from rifferr.appdb import AppChangeSets
from rifferr.core.changeset import ChangeSet, FieldChange, ShowFields, TargetChange, TargetRef
from tests.api.test_review_queue import SOURCE, T0, Api


def _cs(api: Api, id: str, album_id: str) -> None:
    cs = ChangeSet(
        id=id,
        profile="main",
        run_id="r",
        source=SOURCE,
        created_at=T0,
        show=ShowFields(album=["album", "rf_items", "nosuch"], item=["title"]),
        targets=[
            TargetChange(
                target=TargetRef(scope="album", id=album_id),
                changes=[FieldChange(field="album", old="x", new="y")],
            )
        ],
    )
    AppChangeSets(api.state.db).add(cs)


async def test_REVIEW_CONTEXT_6_current_returns_the_shown_fields(api: Api) -> None:
    page = (await api.client.get("/api/profiles/main/library")).json()
    album: dict[str, Any] = page["albums"][1]
    _cs(api, "ctx", album["id"])
    r = await api.client.get("/api/changesets/ctx/current")
    assert r.status_code == 200, r.text
    assert r.json()["show"] == {
        "album": album["fields"]["album"],
        "rf_items": len(album["items"]),
        "nosuch": None,
    }


async def test_REVIEW_CONTEXT_7_tracks_in_order_with_item_fields(api: Api) -> None:
    page = (await api.client.get("/api/profiles/main/library")).json()
    album: dict[str, Any] = page["albums"][1]
    _cs(api, "ctx", album["id"])
    r = await api.client.get("/api/changesets/ctx/tracks")
    assert r.status_code == 200, r.text
    body = r.json()
    assert [t["id"] for t in body["items"]] == [i["id"] for i in album["items"]]
    assert all(set(t["fields"]) == {"title"} for t in body["items"])
    assert (body["truncated"], body["missing"]) == (False, False)
    assert (await api.client.get("/api/changesets/nope/tracks")).status_code == 404


async def test_REVIEW_CONTEXT_8_album_gone(api: Api) -> None:
    _cs(api, "gone", "gone")
    assert (await api.client.get("/api/changesets/gone/current")).json()["show"] is None
    assert (await api.client.get("/api/changesets/gone/tracks")).json()["missing"] is True

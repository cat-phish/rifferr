"""S-LIBRARY-MOVE move conflicts in the review queue and their decisions (LIBRARY-MOVE-5a)."""

from __future__ import annotations

from rifferr.appdb import AppDB, AppMoveConflicts
from rifferr.core.moves import MoveBlocker, MoveConflict, MoveRenameOffer, MoveSettings
from tests.api.conftest import T0, Api, post, waiting_run

OFFER = MoveRenameOffer(
    album="Abbey Road",
    blocker=MoveBlocker(album_id="album-2", label="The Beatles - Abbey Road", album="Abbey Road"),
)


def seed(db: AppDB, offer: MoveRenameOffer | None = None) -> str:
    job = waiting_run(db, holds=[])
    AppMoveConflicts(db).add(
        MoveConflict(
            id="m1",
            profile="main",
            run_id=job.run,
            step_id="into",
            album_id="album-1",
            label="The Beatles - Abbey Road",
            conflicts=["/music/x/1.flac already exists"],
            src_dir="/inbox/Abbey Road",
            dst_dir="/music/x",
            settings=MoveSettings(directory="/music"),
            created_at=T0,
            rename=offer,
        )
    )
    return job.run


async def test_LIBRARY_MOVE_5a_queue_lists_move_conflicts(api: Api) -> None:
    run_id = seed(api.state.db)
    items = (await api.client.get("/api/review")).json()
    (item,) = [i for i in items if i["kind"] == "move"]
    assert (item["id"], item["run_id"], item["step_id"]) == ("m1", run_id, "into")
    assert item["move_conflict"]["conflicts"] == ["/music/x/1.flac already exists"]
    assert (await api.client.get("/api/move-conflicts/m1")).json()["album_id"] == "album-1"
    assert (await api.client.get("/api/move-conflicts/nope")).status_code == 404


async def test_LIBRARY_MOVE_5a_retry_queues_the_job_once(api: Api) -> None:
    seed(api.state.db)
    r = await post(api, "/api/move-conflicts/m1/decision", {"decision": "retry"})
    assert r.status_code == 202, r.text
    job = api.state.db.job(r.json()["job_id"])
    assert job is not None
    assert (job.kind, job.payload["conflict_id"], job.payload["by"]) == ("move_retry", "m1", "ui")
    again = await post(api, "/api/move-conflicts/m1/decision", {"decision": "fail"})
    assert (again.status_code, again.json()["error"]["code"]) == (409, "busy")


async def test_LIBRARY_MOVE_5a_fail_resolves_at_once(api: Api) -> None:
    seed(api.state.db)
    r = await post(api, "/api/move-conflicts/m1/decision", {"decision": "fail"})
    assert (r.status_code, r.json()) == (202, {"job_id": None})
    done = AppMoveConflicts(api.state.db).get("m1")
    assert done is not None
    assert (done.state, done.decided_by) == ("failed", "ui")
    again = await post(api, "/api/move-conflicts/m1/decision", {"decision": "retry"})
    assert (again.status_code, again.json()["error"]["code"]) == (409, "already_resolved")
    bad = await post(api, "/api/move-conflicts/nope/decision", {"decision": "retry"})
    assert bad.status_code == 404


async def test_EDITION_RENAMES_10_retry_carries_an_offered_rename(api: Api) -> None:
    seed(api.state.db, OFFER)
    card = (await api.client.get("/api/move-conflicts/m1")).json()
    assert card["rename"]["album"] == "Abbey Road"
    assert card["rename"]["blocker"]["album_id"] == "album-2"
    rename = {"album_id": "album-2", "album": "Abbey Road (Remaster)"}
    r = await post(api, "/api/move-conflicts/m1/decision", {"decision": "retry", "rename": rename})
    assert r.status_code == 202, r.text
    job = api.state.db.job(r.json()["job_id"])
    assert job is not None
    assert job.payload["rename"] == rename


async def test_EDITION_RENAMES_10_refuses_renames_the_card_does_not_offer(api: Api) -> None:
    seed(api.state.db, OFFER)
    url = "/api/move-conflicts/m1/decision"
    foreign = {"decision": "retry", "rename": {"album_id": "album-9", "album": "X"}}
    r = await post(api, url, foreign)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "not_offered")
    with_fail = {"decision": "fail", "rename": {"album_id": "album-1", "album": "X"}}
    assert (await post(api, url, with_fail)).status_code == 400
    blank = {"decision": "retry", "rename": {"album_id": "album-1", "album": "  "}}
    assert (await post(api, url, blank)).status_code == 400
    stored = AppMoveConflicts(api.state.db).get("m1")
    assert stored is not None
    assert stored.state == "pending"


async def test_EDITION_RENAMES_10_older_conflicts_keep_plain_retry(api: Api) -> None:
    seed(api.state.db)  # stored before rename offers existed
    assert (await api.client.get("/api/move-conflicts/m1")).json()["rename"] is None
    url = "/api/move-conflicts/m1/decision"
    renamed = {"decision": "retry", "rename": {"album_id": "album-1", "album": "X"}}
    assert (await post(api, url, renamed)).json()["error"]["code"] == "not_offered"
    assert (await post(api, url, {"decision": "retry"})).status_code == 202

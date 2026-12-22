"""F-EDITION-RENAMES Edition reviews in the review queue and their API (Interfaces)."""

from __future__ import annotations

from rifferr.appdb import AppDB
from rifferr.appdb_editions import AppEditionReviews
from rifferr.core.edition_reviews import EditionReview
from rifferr.core.editions import EditionFacts, EditionVerdict
from tests.api.conftest import T0, Api, post, waiting_run


def seed(db: AppDB, *, waiting: bool = True) -> str:
    if waiting:
        run_id = waiting_run(db, holds=[]).run
    else:
        run_id = db.submit("main", {"source": "name: t\nsteps: []\n", "vars": {}}).run
    copies = [
        EditionFacts.model_validate({"copy": cid, "label": cid, "fields": {"album": "Grace"}})
        for cid in ("a1", "a2")
    ]
    AppEditionReviews(db).add(
        EditionReview(
            id="e1",
            profile="main",
            run_id=run_id,
            step_id="editions",
            album_id="a1",
            label="Jeff Buckley - Grace",
            copies=copies,
            verdict=EditionVerdict(),
            suffixes={"a1": " (Legacy)", "a2": ""},
            move_with="final",
            rules="rules/editions.yaml",
            created_at=T0,
        )
    )
    return run_id


async def test_EDITION_RENAMES_2_queue_lists_edition_reviews(api: Api) -> None:
    run_id = seed(api.state.db)
    items = (await api.client.get("/api/review")).json()
    (item,) = [i for i in items if i["kind"] == "edition"]
    assert (item["id"], item["run_id"], item["step_id"]) == ("e1", run_id, "editions")
    assert item["edition_review"]["suffixes"] == {"a1": " (Legacy)", "a2": ""}
    got = (await api.client.get("/api/editions/e1")).json()
    assert [c["copy"] for c in got["copies"]] == ["a1", "a2"]
    assert (await api.client.get("/api/editions/nope")).status_code == 404


async def test_EDITION_RENAMES_5_decision_queues_one_job(api: Api) -> None:
    seed(api.state.db)
    body = {"decision": "apply", "suffixes": {"a1": " (Legacy)", "a2": " (2004)"}}
    r = await post(api, "/api/editions/e1/decision", body)
    assert r.status_code == 202, r.text
    job = api.state.db.job(r.json()["job_id"])
    assert job is not None
    assert job.kind == "edition_decision"
    assert (job.payload["decision"], job.payload["by"]) == ("apply", "ui")
    assert job.payload["suffixes"] == body["suffixes"]
    again = await post(api, "/api/editions/e1/decision", {"decision": "keep"})
    assert (again.status_code, again.json()["error"]["code"]) == (409, "busy")
    items = (await api.client.get("/api/review")).json()
    assert next(i for i in items if i["kind"] == "edition")["busy"]


async def test_EDITION_RENAMES_5_refuses_other_copies_resolved_and_unknown(api: Api) -> None:
    seed(api.state.db)
    other = {"decision": "apply", "suffixes": {"a9": " (CD)"}}
    r = await post(api, "/api/editions/e1/decision", other)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "not_offered")
    bad = await post(api, "/api/editions/e1/decision", {"decision": "maybe"})
    assert bad.status_code == 400  # validation errors are 400 here
    assert (await post(api, "/api/editions/nope/decision", {"decision": "keep"})).status_code == 404
    store = AppEditionReviews(api.state.db)
    review = store.get("e1")
    assert review is not None
    review.state = "kept"
    store.release(review)
    done = await post(api, "/api/editions/e1/decision", {"decision": "keep"})
    assert (done.status_code, done.json()["error"]["code"]) == (409, "already_resolved")
    compare = await post(api, "/api/editions/e1/compare", {"source": "rules"})
    assert (compare.status_code, compare.json()["error"]["code"]) == (409, "already_resolved")


async def test_EDITION_RENAMES_2_run_must_be_waiting(api: Api) -> None:
    seed(api.state.db, waiting=False)
    r = await post(api, "/api/editions/e1/decision", {"decision": "keep"})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "not_waiting")


async def test_EDITION_RENAMES_3_compare_queues_without_claiming(api: Api) -> None:
    seed(api.state.db)
    r = await post(api, "/api/editions/e1/compare", {"source": "ai"})
    assert r.status_code == 202, r.text
    job = api.state.db.job(r.json()["job_id"])
    assert job is not None
    assert (job.kind, job.payload["source"]) == ("edition_compare", "ai")
    decided = await post(api, "/api/editions/e1/decision", {"decision": "keep"})
    assert decided.status_code == 202  # Compare again holds nothing


async def test_EDITION_RENAMES_5_mutations_need_json_and_origin(api: Api) -> None:
    seed(api.state.db)
    r = await api.client.post(
        "/api/editions/e1/decision",
        content=b"decision=keep",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code in (415, 422)
    bad_origin = await api.client.post(
        "/api/editions/e1/decision", json={"decision": "keep"}, headers={"origin": "http://evil"}
    )
    assert bad_origin.status_code == 403


async def test_EDITION_RENAMES_3_served_with_the_profiles_search_links(api: Api) -> None:
    seed(api.state.db)
    got = (await api.client.get("/api/editions/e1")).json()
    assert [g["name"] for g in got["search_link_groups"]] == ["artist", "release"]
    assert got["search_albums"] == {"a1": "Grace", "a2": "Grace"}
    items = (await api.client.get("/api/review")).json()
    (item,) = [i for i in items if i["kind"] == "edition"]
    assert item["edition_review"]["search_link_groups"] == got["search_link_groups"]

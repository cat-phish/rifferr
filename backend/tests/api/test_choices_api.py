"""S-TAGS-CHOOSE choice reviews in the review queue and their decisions (TAGS-CHOOSE-3, -5,
-6)."""

from __future__ import annotations

from typing import Any

from rifferr.appdb import AppChoiceReviews, AppDB
from rifferr.core.changeset import TargetRef
from rifferr.core.choices import ChoiceOffer, ChoicePreview, ChoiceReview, CustomField
from tests.api.conftest import T0, Api, post, waiting_run


def seed(db: AppDB) -> str:
    job = waiting_run(db, holds=[])
    AppChoiceReviews(db).add(
        ChoiceReview(
            id="c1",
            profile="main",
            run_id=job.run,
            step_id="kind",
            album_id="album-1",
            label="A & B - Split",
            options=[
                ChoiceOffer(
                    key="o0",
                    label="Split",
                    actions=[{"set": {"albumartist": "Split"}}],
                    preview=[
                        ChoicePreview(
                            target=TargetRef(scope="album", id="album-1"),
                            field="albumartist",
                            before="A & B",
                            after="Split",
                        )
                    ],
                )
            ],
            suggested="o0",
            custom=[CustomField(field="albumartist", value="A & B")],
            created_at=T0,
        )
    )
    return job.run


async def test_TAGS_CHOOSE_3_queue_lists_choice_reviews(api: Api) -> None:
    run_id = seed(api.state.db)
    items = (await api.client.get("/api/review")).json()
    (item,) = [i for i in items if i["kind"] == "choice"]
    assert (item["id"], item["run_id"], item["step_id"]) == ("c1", run_id, "kind")
    assert item["choice_review"]["suggested"] == "o0"
    assert (await api.client.get("/api/choices/c1")).json()["album_id"] == "album-1"
    assert (await api.client.get("/api/choices/nope")).status_code == 404


async def test_TAGS_CHOOSE_5_choose_queues_the_job_once(api: Api) -> None:
    seed(api.state.db)
    r = await post(api, "/api/choices/c1/decision", {"decision": "choose", "option": "o0"})
    assert r.status_code == 202, r.text
    job = api.state.db.job(r.json()["job_id"])
    assert job is not None
    assert (job.kind, job.payload["review_id"], job.payload["option"], job.payload["by"]) == (
        "choice_apply",
        "c1",
        "o0",
        "ui",
    )
    again = await post(api, "/api/choices/c1/decision", {"decision": "skip"})
    assert (again.status_code, again.json()["error"]["code"]) == (409, "busy")


async def test_TAGS_CHOOSE_5_a_decision_that_does_not_fit_is_a_bad_request(api: Api) -> None:
    seed(api.state.db)
    r = await post(
        api,
        "/api/choices/c1/decision",
        {"decision": "choose", "option": "custom", "values": {"title": "x"}},
    )
    assert (r.status_code, r.json()["error"]["code"]) == (400, "bad_request")


async def test_TAGS_CHOOSE_6_skip_resolves_at_once(api: Api) -> None:
    seed(api.state.db)
    r = await post(api, "/api/choices/c1/decision", {"decision": "skip", "note": "later"})
    assert (r.status_code, r.json()) == (202, {"job_id": None})
    done = AppChoiceReviews(api.state.db).get("c1")
    assert done is not None
    assert (done.state, done.decided_by, done.note) == ("skipped", "ui", "later")
    again = await post(api, "/api/choices/c1/decision", {"decision": "reject"})
    assert (again.status_code, again.json()["error"]["code"]) == (409, "already_resolved")


async def test_SEARCH_LINKS_6_routes_fill_links_from_the_profile_now(api: Api) -> None:
    from rifferr.profile_store import config_root, profile_dir

    run_id = waiting_run(api.state.db, holds=[]).run
    store = AppChoiceReviews(api.state.db)

    def add(review_id: str, link_lists: list[str] | None = None, artist: str | None = None) -> None:
        store.add(
            ChoiceReview(
                id=review_id,
                profile="main",
                run_id=run_id,
                step_id="s",
                album_id=f"a-{review_id}",
                label="A - B",
                options=[],
                created_at=T0,
                link_lists=link_lists or [],
                artist=artist,
            )
        )

    def names(review: Any) -> list[list[str]]:
        return [[x["name"] for x in g["links"]] for g in review["search_link_groups"]]

    add("c1", link_lists=["artist"], artist="A")
    add("c2", link_lists=["gone"])
    add("c3")
    one = (await api.client.get("/api/choices/c1")).json()
    assert names(one) == [["Discogs", "RateYourMusic", "Last.fm"]]
    items = {i["id"]: i["choice_review"] for i in (await api.client.get("/api/review")).json()}
    assert len(names(items["c1"])[0]) == 3
    assert items["c2"]["search_link_groups"] == []
    assert items["c3"]["search_link_groups"] == []
    path = profile_dir(config_root(), "main") / "profile.yaml"
    path.write_text(
        path.read_text()
        + "choices:\n  search_links:\n    artist: [{name: X, url: 'https://x.example/{artist}'}]\n"
    )
    one = (await api.client.get("/api/choices/c1")).json()
    assert names(one) == [["X"]]


async def test_REVIEW_POLISH_4_lists_resolve_in_order_grouped_by_name(api: Api) -> None:
    run_id = waiting_run(api.state.db, holds=[]).run
    store = AppChoiceReviews(api.state.db)
    review = ChoiceReview(
        id="c1",
        profile="main",
        run_id=run_id,
        step_id="s",
        album_id="a1",
        label="A - B",
        options=[],
        created_at=T0,
        link_lists=["release", "gone", "artist"],
    )
    store.add(review)
    groups = (await api.client.get("/api/choices/c1")).json()["search_link_groups"]
    assert [g["name"] for g in groups] == ["release", "artist"]
    discogs = [link["url"] for g in groups for link in g["links"] if link["name"] == "Discogs"]
    assert len(set(discogs)) == 2


def test_REVIEW_POLISH_4_a_stored_single_link_list_still_loads() -> None:
    old = {"id": "c1", "profile": "main", "run_id": "r", "step_id": "s", "album_id": "a1"}
    old |= {"label": "A", "options": [], "created_at": T0.isoformat()}
    old |= {"link_list": "artist", "search_links": []}
    assert ChoiceReview.model_validate(old).link_lists == ["artist"]
    assert ChoiceReview.model_validate({**old, "link_list": None}).link_lists == []


async def test_SEARCH_LINKS_14_routes_serve_the_search_name(api: Api) -> None:
    from rifferr.profile_store import config_root, profile_dir

    run_id = waiting_run(api.state.db, holds=[]).run
    store = AppChoiceReviews(api.state.db)
    for review_id, album in [("c1", "Abbey Road (Vinyl)"), ("c2", None)]:
        store.add(
            ChoiceReview(
                id=review_id,
                profile="main",
                run_id=run_id,
                step_id="s",
                album_id=f"a-{review_id}",
                label="A - B",
                options=[],
                created_at=T0,
                album=album,
            )
        )
    folder = profile_dir(config_root(), "main")
    one = (await api.client.get("/api/choices/c1")).json()
    assert (one["album"], one["search_album"]) == ("Abbey Road (Vinyl)", "Abbey Road (Vinyl)")
    (folder / "workflows").mkdir(exist_ok=True)
    (folder / "workflows" / "w.yaml").write_text(
        "name: w\nsteps:\n  - id: v\n    uses: tags.script\n"
        "    with: {actions: [{set: {album: '$album (Vinyl)'}}]}\n"
    )
    items = {i["id"]: i["choice_review"] for i in (await api.client.get("/api/review")).json()}
    assert (items["c1"]["album"], items["c1"]["search_album"]) == (
        "Abbey Road (Vinyl)",
        "Abbey Road",
    )
    assert items["c2"]["search_album"] is None
    stored = store.get("c1")
    assert stored is not None
    assert stored.search_album is None

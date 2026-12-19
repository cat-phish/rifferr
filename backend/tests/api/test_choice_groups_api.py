"""``POST /api/choices/decisions``: deciding a group card's ticked reviews
(F-CHOICE-GROUPS CHOICE-GROUPS-6 to -8)."""

from __future__ import annotations

from typing import Any

from rifferr.appdb import AppChoiceReviews, AppDB
from rifferr.core.choices import ChoiceOffer, ChoiceReview, CustomField, LearnSettings
from tests.api.conftest import T0, Api, post, waiting_run

PATH = "/api/choices/decisions"


def review(
    review_id: str, run_id: str, options: list[tuple[str, str]], **extra: Any
) -> ChoiceReview:
    return ChoiceReview(
        id=review_id,
        profile="main",
        run_id=run_id,
        step_id="genre-bucket",
        album_id=f"album-{review_id}",
        label=f"Bad Religion - {review_id}",
        options=[
            ChoiceOffer(key=key, label=label, actions=[{"set": {"genres": [label]}}])
            for key, label in options
        ],
        custom=[CustomField(field="genres", kind="list")],
        group_by="albumartist",
        group_value="Bad Religion",
        created_at=T0,
        **extra,
    )


def seed(db: AppDB, *reviews: ChoiceReview) -> None:
    store = AppChoiceReviews(db)
    for r in reviews:
        store.add(r)


def jobs(api: Api, body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for r in body["results"]:
        job = api.state.db.job(r["job_id"])
        assert job is not None
        out[r["id"]] = job.payload
    return out


async def test_CHOICE_GROUPS_6_an_option_label_maps_to_each_reviews_own_key(api: Api) -> None:
    run = waiting_run(api.state.db, holds=[]).run
    seed(
        api.state.db,
        review("c1", run, [("r0", "Punk"), ("r1", "Rock")]),
        review("c2", run, [("r3", "Punk")]),
        review("c3", run, [("r1", "Rock")]),
    )
    r = await post(api, PATH, {"ids": ["c1", "c2", "c3"], "decision": "choose", "option": "Punk"})
    assert r.status_code == 200, r.text
    assert [x["result"] for x in r.json()["results"]] == ["queued", "queued", "queued"]
    payloads = jobs(api, r.json())
    assert (payloads["c1"]["option"], payloads["c2"]["option"]) == ("r0", "r3")
    assert "borrowed" not in payloads["c1"]
    assert payloads["c3"]["borrowed"] == {
        "label": "Punk",
        "actions": [{"set": {"genres": ["Punk"]}}],
    }
    assert {p["grouped_by"] for p in payloads.values()} == {"albumartist"}


async def test_CHOICE_GROUPS_6_failures_are_reported_and_left_pending(api: Api) -> None:
    run = waiting_run(api.state.db, holds=[]).run
    seed(api.state.db, review("c1", run, [("r0", "Punk")]))
    first = await post(api, "/api/choices/c1/decision", {"decision": "skip"})
    assert first.status_code == 202
    r = await post(api, PATH, {"ids": ["c1", "nope"], "decision": "skip"})
    results = {x["id"]: x["result"] for x in r.json()["results"]}
    assert results == {"c1": "already_resolved", "nope": "failed"}


async def test_CHOICE_GROUPS_6_an_option_no_review_offers_is_a_bad_request(api: Api) -> None:
    run = waiting_run(api.state.db, holds=[]).run
    seed(api.state.db, review("c1", run, [("r0", "Punk")]))
    r = await post(api, PATH, {"ids": ["c1"], "decision": "choose", "option": "Jazz"})
    assert (r.status_code, r.json()["error"]["code"]) == (400, "bad_request")


async def test_CHOICE_GROUPS_6_reviews_of_two_steps_are_refused(api: Api) -> None:
    run = waiting_run(api.state.db, holds=[]).run
    other = review("c2", run, [("r0", "Punk")]).model_copy(update={"step_id": "holiday"})
    seed(api.state.db, review("c1", run, [("r0", "Punk")]), other)
    r = await post(api, PATH, {"ids": ["c1", "c2"], "decision": "skip"})
    assert r.status_code == 400


async def test_CHOICE_GROUPS_6_at_most_500_ids(api: Api) -> None:
    r = await post(api, PATH, {"ids": [f"c{n}" for n in range(501)], "decision": "skip"})
    assert r.status_code in (400, 422)


async def test_CHOICE_GROUPS_6_the_route_is_json_only(api: Api) -> None:
    r = await api.client.post(PATH, content="ids=c1", headers={"content-type": "text/plain"})
    assert r.status_code == 415


async def test_CHOICE_GROUPS_7_skip_decides_each_ticked_review(api: Api) -> None:
    run = waiting_run(api.state.db, holds=[]).run
    seed(api.state.db, review("c1", run, [("r0", "Punk")]), review("c2", run, [("r0", "Punk")]))
    r = await post(api, PATH, {"ids": ["c1", "c2"], "decision": "skip", "note": "later"})
    assert [x["result"] for x in r.json()["results"]] == ["decided", "decided"]
    store = AppChoiceReviews(api.state.db)
    assert {store.get(i).state for i in ("c1", "c2")} == {"skipped"}  # type: ignore[union-attr]


def learn(*unmatched: str) -> LearnSettings:
    return LearnSettings(
        rules_file="genres.yaml", rank_by="subgenres", target="genres", unmatched=list(unmatched)
    )


async def test_CHOICE_GROUPS_8_learn_runs_once_with_the_union(api: Api) -> None:
    run = waiting_run(api.state.db, holds=[]).run
    seed(
        api.state.db,
        review("c1", run, [], learn=learn("Shoegaze")),
        review("c2", run, [], learn=learn("Dream Pop", "Shoegaze")),
    )
    r = await post(
        api,
        PATH,
        {"ids": ["c1", "c2"], "decision": "choose", "option": "custom",
         "values": {"genres": ["Dreamgaze"]}},
    )  # fmt: skip
    payloads = jobs(api, r.json())
    assert payloads["c1"]["learn_unmatched"] == ["Shoegaze", "Dream Pop"]
    assert payloads["c2"]["learn"] is False


async def test_CHOICE_GROUPS_8_a_fallback_learns_once_from_decided_albums(api: Api) -> None:
    run = waiting_run(api.state.db, holds=[]).run
    done = review("c3", run, [("f0", "Electronic")], learn=learn("Techno Pop"), state="chosen")
    seed(
        api.state.db,
        review("c1", run, [("f0", "Electronic")], learn=learn("Electronic")),
        review("c2", run, [], learn=learn("Electro Swing")),
        done,  # already decided: contributes nothing
        review("c4", run, [("f0", "Electronic")], learn=learn("Synthpop")),  # unticked
    )
    r = await post(
        api, PATH, {"ids": ["c1", "c2", "c3"], "decision": "choose", "option": "Electronic"}
    )
    assert [x["result"] for x in r.json()["results"]] == ["queued", "queued", "already_resolved"]
    payloads = jobs(api, {"results": r.json()["results"][:2]})
    assert payloads["c1"]["learn_unmatched"] == ["Electronic", "Electro Swing"]
    assert payloads["c2"]["learn"] is False


async def test_CHOICE_GROUPS_8_a_rule_option_learns_nothing(api: Api) -> None:
    run = waiting_run(api.state.db, holds=[]).run
    seed(
        api.state.db,
        review("c1", run, [("r0", "Rock")], learn=learn("Shoegaze")),
        review("c2", run, [("r0", "Rock")], learn=learn("Dream Pop")),
    )
    r = await post(api, PATH, {"ids": ["c1", "c2"], "decision": "choose", "option": "Rock"})
    payloads = jobs(api, r.json())
    assert all("learn_unmatched" not in p and "learn" not in p for p in payloads.values())

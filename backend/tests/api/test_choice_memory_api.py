"""Group cards ask the AI once and choose AI suggestions (F-CHOICE-MEMORY CHOICE-MEMORY-7,
-8), and steps carry their grouping default (-9)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from rifferr.ai.base import TaskContext
from rifferr.ai.tasks.choice_suggest import ChoiceSuggestTask
from rifferr.ai.tasks.choice_suggest_group import ChoiceSuggestGroupTask, GroupAnswer
from rifferr.appdb import AppChoiceReviews
from rifferr.core.choices import ChoiceGroupSuggestInput
from rifferr.profile_store import config_root, profile_dir
from tests.api.conftest import Api
from tests.api.test_ai_suggest_api import ai_input, configure, seed

GROUP = ChoiceSuggestGroupTask()


def group_answer(*per_album: list[str]) -> dict[str, Any]:
    return {
        "albums": [
            {
                "album": n,
                "suggestions": [{"choice": c, "confidence": 0.6, "rationale": "r"} for c in cs],
            }
            for n, cs in enumerate(per_album, start=1)
        ]
    }


async def started(api: Api, ids: list[str]) -> dict[str, Any]:
    r = await api.client.post("/api/choices/ai-suggest-group", json={"ids": ids})
    assert r.status_code == 202, r.text
    body: dict[str, Any] = r.json()
    if body["job"] is not None:
        service = api.state.ai
        assert service is not None
        job = service.jobs.get(body["job"])
        assert job is not None
        assert job.runner is not None
        await asyncio.wait_for(job.runner, 5)
    return body


async def test_CHOICE_MEMORY_8_one_request_for_the_group_stored_per_album(api: Api) -> None:
    fake = configure(api)
    service = api.state.ai
    assert service is not None
    assert service.tasks is not None
    service.tasks["choice.suggest_group"] = GROUP
    for i in (1, 2, 3):
        seed(api.state.db, f"c{i}")
    fake.script(group_answer(["Punk"], ["Oi", "Punk"], ["Street Punk"]))
    body = await started(api, ["c1", "c2", "c3"])
    assert body["total"] == 1  # one request for three albums
    assert len(fake.requests) == 1
    user = fake.requests[0].user
    assert "Album 1: GBH - Album c1" in user
    assert "Album 3: GBH - Album c3" in user
    store = AppChoiceReviews(api.state.db)
    got: dict[str, list[str]] = {}
    for i in ("c1", "c2", "c3"):
        review = store.get(i)
        assert review is not None
        assert review.ai is not None
        assert review.ai.group
        got[i] = [s.label for s in review.ai.suggestions]
    assert got == {"c1": ["Punk"], "c2": ["Oi", "Punk"], "c3": ["Street Punk"]}
    for i in ("c1", "c2", "c3"):  # never decided, never preselected (AI-SUGGEST-15)
        review = store.get(i)
        assert review is not None
        assert (review.state, review.suggested) == ("pending", None)


async def test_CHOICE_MEMORY_8_more_than_25_albums_go_in_chunks(api: Api) -> None:
    fake = configure(api)
    service = api.state.ai
    assert service is not None
    assert service.tasks is not None
    service.tasks["choice.suggest_group"] = GROUP
    ids = [f"c{i}" for i in range(30)]
    for i in ids:
        seed(api.state.db, i)
    fake.script(group_answer(*[["Punk"]] * 25), group_answer(*[["Oi"]] * 5))
    body = await started(api, ids)
    assert body["total"] == 2
    assert len(fake.requests) == 2
    too_many = await api.client.post(
        "/api/choices/ai-suggest-group", json={"ids": [f"x{i}" for i in range(51)]}
    )
    assert too_many.status_code == 400  # at most 50 albums


def test_CHOICE_MEMORY_8_each_album_is_validated_like_one_review() -> None:
    inp = ChoiceGroupSuggestInput(
        group_by="albumartist",
        group_value="GBH",
        albums=[ai_input("A"), ai_input("B")],
    )
    answer = GroupAnswer.model_validate(
        {"albums": [{"album": 2, "suggestions": [{"choice": "punk", "confidence": 0.5}]}]}
    )
    out = GROUP.validate(answer, inp, TaskContext())
    one = ChoiceSuggestTask()
    assert [[s.label for s in a] for a in out.value] == [[], ["Punk"]]  # by album number
    _, user = GROUP.build(inp, TaskContext())
    assert user.count("- Punk") == 1  # shared labels listed once
    assert set(GROUP.sends(inp)) == set(one.sends(inp.albums[0]))


async def test_CHOICE_MEMORY_7_a_group_decision_from_an_ai_suggestion(api: Api) -> None:
    fake = configure(api)
    for i in ("c1", "c2"):
        seed(api.state.db, i)
    fake.script({"suggestions": [{"choice": "Oi", "confidence": 0.7, "rationale": "r"}]})
    await api.client.post("/api/choices/c1/ai-suggest", json={})
    r = await api.client.post(
        "/api/choices/decisions",
        json={"ids": ["c1", "c2"], "decision": "choose", "option": "Oi", "ai_label": "oi"},
    )
    assert r.status_code == 200, r.text
    jobs = {x["id"]: x["job_id"] for x in r.json()["results"]}
    payloads = {i: api.state.db.job(j).payload for i, j in jobs.items()}  # pyright: ignore[reportOptionalMemberAccess]
    assert payloads["c1"]["ai_suggestion"] == 1  # its own AI suggestion
    assert payloads["c2"]["ai_suggestion"] is None  # its AI never said Oi


# -- CHOICE-MEMORY-8b, -8c: the Rules page ---------------------------------------------

BUCKETS = """\
name: buckets
steps:
  - id: genre-bucket
    uses: tags.choose
    with:
      options_from: genres.yaml
      rank_by: subgenres
      custom: [genres]
      remember: {file: artist-genres.yaml, by: albumartist}
  - id: one-artist
    uses: tags.choose
    with:
      options: [{label: Several, actions: [{set: {x: y}}]}]
      known_name: albumartist
      known_name_option: One artist
"""


def rules_profile(text: str = "") -> Path:
    base = profile_dir(config_root(), "main")
    (base / "workflows").mkdir(exist_ok=True)
    (base / "workflows" / "buckets.yaml").write_text(BUCKETS, encoding="utf-8")
    (base / "rules").mkdir(exist_ok=True)
    memory = base / "rules" / "artist-genres.yaml"
    if text:
        memory.write_text(text, encoding="utf-8")
    return memory


async def test_CHOICE_MEMORY_8b_files_listed_with_the_steps_using_them(api: Api) -> None:
    rules_profile()
    r = await api.client.get("/api/profiles/main/rules")
    assert r.status_code == 200, r.text
    body = r.json()
    files = [(f["kind"], f["file"], f["used_by"], f["exists"]) for f in body["files"]]
    assert files == [
        ("remember", "artist-genres.yaml", ["buckets / genre-bucket"], False),
        ("rules", "genres.yaml", ["buckets / genre-bucket"], False),
    ]
    assert body["artist_names_used_by"] == ["buckets / one-artist"]


async def test_CHOICE_MEMORY_8c_edit_a_remember_file(api: Api) -> None:
    memory = rules_profile("# keep me\nremembered:\n  Post Malone: {Country: 1, Hip Hop: 5}\n")
    url = "/api/profiles/main/rules/remember?file=artist-genres.yaml"
    got = (await api.client.get(url)).json()
    assert got["remembered"] == {"Post Malone": {"Country": 1, "Hip Hop": 5}}
    edit = {"Post Malone": {"Hip-Hop": 5, "Country": 0}, "Merle Haggard": {"Country": 2}}
    r = await api.client.put(url, json={"sha256": got["sha256"], "remembered": edit})
    assert r.status_code == 200, r.text
    assert r.json()["remembered"] == {
        "Post Malone": {"Hip-Hop": 5},
        "Merle Haggard": {"Country": 2},
    }
    assert memory.read_text().startswith("# keep me")
    stale = await api.client.put(url, json={"sha256": got["sha256"], "remembered": {}})
    assert stale.status_code == 409  # a count written meanwhile is never lost
    other = "/api/profiles/main/rules/remember?file=genres.yaml"
    assert (await api.client.get(other)).status_code == 404  # only remember files

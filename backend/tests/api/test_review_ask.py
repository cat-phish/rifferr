"""Asking a question on a choice review (F-REVIEW-ASK REVIEW-ASK-1 to -6)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rifferr.ai.base import AIError
from rifferr.ai.tasks.review_ask import ReviewAskTask
from rifferr.ai.testing import FakeAIProvider
from rifferr.appdb import AppChoiceReviews, AppDB
from rifferr.appdb_questions import AppChoiceQuestions
from tests.api.ai_support import configure, seed
from tests.api.conftest import Api

QUESTION = "Is GBH second or third wave punk?"


def setup(api: Api) -> FakeAIProvider:
    fake = configure(api)
    service = api.state.ai
    assert service is not None
    service.tasks = {**(service.tasks or {}), "review.ask": ReviewAskTask()}
    return fake


def resolve(db: AppDB, review_id: str, state: str = "chosen") -> None:
    store = AppChoiceReviews(db)
    review = store.claim(review_id, "job-1")
    review.state = state  # type: ignore[assignment]
    store.release(review)


async def ask(api: Api, question: str = QUESTION, review_id: str = "c1") -> Any:
    return await api.client.post(f"/api/choices/{review_id}/ask", json={"question": question})


async def test_REVIEW_ASK_3_answer_is_stored_and_changes_nothing(api: Api) -> None:
    fake = setup(api)
    before = seed(api.state.db)
    fake.script({"answer": "Second wave: UK82."})
    r = await ask(api)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["question"], body["answer"], body["error"]) == (
        QUESTION,
        "Second wave: UK82.",
        None,
    )
    assert (body["provider"], body["model"], body["prompt_version"]) == ("fake", "m1", 1)
    after = AppChoiceReviews(api.state.db).get("c1")
    assert after is not None
    assert after.model_dump(exclude={"questions"}) == before.model_dump(exclude={"questions"})
    assert QUESTION in fake.requests[0].user


async def test_REVIEW_ASK_4_usage_cost_and_cache(api: Api) -> None:
    fake = setup(api)
    seed(api.state.db)
    fake.script({"answer": "One."}, {"answer": "Two."})
    first = (await ask(api)).json()
    assert first["cached"] is False
    usage = first["usage"]
    assert (usage["input_tokens"], usage["output_tokens"]) == (100, 20)
    assert usage["cost_estimated"] is True  # from price_per_mtok (AI-CORE-23)
    assert usage["cost"] is not None
    again = (await ask(api)).json()  # identical input: from the cache
    assert (again["answer"], again["cached"]) == ("One.", True)
    assert (again["usage"]["input_tokens"], again["usage"]["output_tokens"]) == (0, 0)
    other = (await ask(api, QUESTION + " Really?")).json()
    assert (other["answer"], other["cached"]) == ("Two.", False)
    assert len(fake.requests) == 2


async def test_REVIEW_ASK_4_no_earlier_questions_are_sent(api: Api) -> None:
    fake = setup(api)
    seed(api.state.db)
    fake.script({"answer": "First answer."}, {"answer": "B"})
    await ask(api, "First question?")
    await ask(api, "Second question?")
    assert "First question?" not in fake.requests[1].user
    assert "First answer." not in fake.requests[1].user


async def test_REVIEW_ASK_6_provider_error_is_stored_redacted_and_not_cached(api: Api) -> None:
    fake = setup(api)
    seed(api.state.db)
    fake.script(AIError("HTTP 401: bad key", retryable=False), {"answer": "Fine now."})
    r = await ask(api)
    assert r.status_code == 200, r.text
    assert (r.json()["answer"], r.json()["error"]) == (None, "HTTP 401: bad key")
    review = AppChoiceReviews(api.state.db).get("c1")
    assert review is not None
    assert (review.state, review.ai, review.chosen) == ("pending", None, None)
    assert (await ask(api)).json()["answer"] == "Fine now."  # the failure wasn't cached
    assert len(fake.requests) == 2


async def test_REVIEW_ASK_6_refused_before_any_provider_contact(api: Api) -> None:
    fake = setup(api)
    seed(api.state.db, "c1")
    seed(api.state.db, "c2", ai=False)
    seed(api.state.db, "c3")
    resolve(api.state.db, "c3", "skipped")
    assert (await ask(api, review_id="nope")).status_code == 404
    r = await ask(api, review_id="c2")
    assert (r.status_code, r.json()["error"]["code"]) == (400, "no_ai")
    r = await ask(api, review_id="c3")
    assert (r.status_code, r.json()["error"]["code"]) == (409, "already_resolved")
    assert (await ask(api, "   ")).status_code == 400
    assert (await ask(api, "x" * 501)).status_code == 400
    r = await api.client.post("/api/choices/c1/ask", content=b"question=x")
    assert r.status_code == 415  # JSON-only mutating endpoints (F-SECURITY)
    api.state.ai = None
    r = await ask(api)
    assert (r.status_code, r.json()["error"]["code"]) == (503, "ai_unavailable")
    assert fake.requests == []


async def test_REVIEW_ASK_6_ai_removed_from_profile_contacts_no_provider(api: Api) -> None:
    fake = FakeAIProvider()
    assert api.state.ai is not None
    api.state.ai.providers = {"fake": fake}
    api.state.ai.tasks = {"review.ask": ReviewAskTask()}
    seed(api.state.db)  # opened while AI was configured; the profile has no ai section now
    r = await ask(api)
    assert r.status_code == 200, r.text
    assert r.json()["answer"] is None
    assert r.json()["error"]
    assert fake.requests == []


async def test_REVIEW_ASK_2_preview_is_resolved_on_the_server(api: Api) -> None:
    fake = setup(api)
    seed(api.state.db)
    body = {
        "profile": "main",
        "task": "review.ask",
        "input": {"choice_id": "c1", "question": QUESTION},
    }
    r = await api.client.post("/api/ai/preview", json=body)
    assert r.status_code == 200, r.text
    p = r.json()
    assert f"The person's question:\n{QUESTION}" in p["user"]
    assert "- albumartist: GBH" in p["user"]
    assert p["sends"][0] == "your question"
    assert fake.requests == []
    fake.script({"answer": "A"})
    await ask(api)
    assert fake.requests[0].user == p["user"]  # exactly what the preview showed
    sneaky = {**body, "input": {"choice_id": "c1", "question": QUESTION, "album": "Fake"}}
    r = await api.client.post("/api/ai/preview", json=sneaky)  # album facts from the UI
    assert r.json()["user"] == p["user"]  # are ignored
    other = {**body, "profile": "listen"}
    assert (await api.client.post("/api/ai/preview", json=other)).status_code == 404
    missing = {**body, "input": {"question": QUESTION}}
    assert (await api.client.post("/api/ai/preview", json=missing)).status_code == 400


async def test_REVIEW_ASK_5_served_newest_first_and_latest_ten_kept(api: Api) -> None:
    fake = setup(api)
    seed(api.state.db)
    fake.script(*({"answer": f"A{n}"} for n in range(12)))
    for n in range(12):
        assert (await ask(api, f"Q{n}?")).status_code == 200
    r = await api.client.get("/api/choices/c1")
    assert [q["question"] for q in r.json()["questions"]] == [f"Q{n}?" for n in range(11, 1, -1)]
    queue = (await api.client.get("/api/review", params={"profile": "main"})).json()
    item = next(i for i in queue if i["id"] == "c1")
    assert len(item["choice_review"]["questions"]) == 10
    stored = AppChoiceReviews(api.state.db).get("c1")
    assert stored is not None
    assert stored.questions == []  # never written into the review itself


async def test_REVIEW_ASK_5_resolving_removes_questions(api: Api) -> None:
    fake = setup(api)
    for i, state in enumerate(("chosen", "skipped", "rejected"), start=1):
        seed(api.state.db, f"c{i}")
        fake.script({"answer": "A"})
        await ask(api, f"{QUESTION} {i}", review_id=f"c{i}")
        resolve(api.state.db, f"c{i}", state)
        assert AppChoiceQuestions(api.state.db).list(f"c{i}") == []
    review = seed(api.state.db, "c4")
    fake.script({"answer": "A"})
    await ask(api, review_id="c4")
    AppChoiceReviews(api.state.db).cancel_for_run(review.run_id)
    assert AppChoiceQuestions(api.state.db).list("c4") == []


async def test_REVIEW_ASK_5_answer_after_decision_is_not_stored(api: Api) -> None:
    fake = setup(api)
    seed(api.state.db)
    fake.script({"answer": "Too late."})
    complete = fake.complete

    async def decided_meanwhile(*args: Any, **kwargs: Any) -> Any:
        resolve(api.state.db, "c1")  # the reviewer decided while the question ran
        return await complete(*args, **kwargs)

    fake.complete = decided_meanwhile  # type: ignore[method-assign]
    r = await ask(api)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "already_resolved")
    assert AppChoiceQuestions(api.state.db).list("c1") == []
    review = AppChoiceReviews(api.state.db).get("c1")
    assert review is not None
    assert review.state == "chosen"


def test_REVIEW_ASK_5_existing_db_upgrades(tmp_path: Path) -> None:
    db = AppDB(tmp_path / "app.db")
    conn = db._conn  # pyright: ignore[reportPrivateUsage]
    conn.executescript(
        "DROP TRIGGER choice_questions_resolved; DROP TABLE choice_questions;"
        " DROP TABLE edition_reviews;"  # 032 comes after 031, so it goes too
        " DELETE FROM schema_version WHERE version >= 31;"
    )
    seed(db)
    db.close()
    db = AppDB(tmp_path / "app.db")  # applies 031 again, keeping the review
    try:
        assert AppChoiceReviews(db).get("c1") is not None
        assert AppChoiceQuestions(db).list("c1") == []
    finally:
        db.close()


async def test_REVIEW_ASK_5_review_queue_loads_questions_in_one_query(api: Api) -> None:
    fake = setup(api)
    for cid in ("c1", "c2", "c3"):
        seed(api.state.db, cid)
    fake.script({"answer": "First."}, {"answer": "Second."}, {"answer": "For c2."})
    await ask(api, "Q1?", review_id="c1")
    await ask(api, "Q2?", review_id="c1")
    await ask(api, "Q3?", review_id="c2")

    queries: list[str] = []
    conn = api.state.db._conn  # pyright: ignore[reportPrivateUsage]
    conn.set_trace_callback(lambda sql: queries.append(sql) if "choice_questions" in sql else None)
    try:
        r = await api.client.get("/api/review")
    finally:
        conn.set_trace_callback(None)

    assert r.status_code == 200, r.text
    assert len(queries) == 1
    by_id = {i["id"]: i["choice_review"]["questions"] for i in r.json() if i["kind"] == "choice"}
    assert [q["question"] for q in by_id["c1"]] == ["Q2?", "Q1?"]
    assert [q["question"] for q in by_id["c2"]] == ["Q3?"]
    assert by_id["c3"] == []

"""S-COVERS-SEARCH routes: search streaming, images, cover reviews in the queue and their
decisions (COVERS-SEARCH-19 to -22). Providers are fakes; images come from respx."""

from __future__ import annotations

from pathlib import Path

import pytest
import respx

from rifferr.appdb import AppCoverReviews
from rifferr.core.covers import (
    CoverCandidate,
    CoverSettings,
)
from tests.api.conftest import Api, Q, Shop, cover_events, cover_review, post, seed_cover_review
from tests.conftest import until
from tests.covers.images import jpeg


async def test_COVERS_SEARCH_19_search_streams_candidates_and_a_ranked_result(
    api: Api, shop: Shop, images: respx.MockRouter
) -> None:
    shop.release.clear()
    r = await post(
        api, "/api/covers/search", {"profile": "main", "query": Q, "providers": ["shop"]}
    )
    assert r.status_code == 202
    search_id = r.json()["search_id"]
    db = api.state.db
    await until(lambda: len(cover_events(db, "covers.candidate")) == 1)
    assert cover_events(db, "covers.done") == []  # streamed before the provider finished
    shop.release.set()
    await until(lambda: cover_events(db, "covers.done"))
    (done,) = cover_events(db, "covers.done")
    assert done["search_id"] == search_id
    assert [c["score"] for c in done["ranked"]] == [1.0, 0.5]
    states = [e["status"]["state"] for e in cover_events(db, "covers.provider")]
    assert states == ["searching", "done"]
    assert shop.queries[0].folder is None


async def test_COVERS_SEARCH_19_folder_only_from_the_review_and_cancel(
    api: Api, shop: Shop, images: respx.MockRouter, tmp_path: Path
) -> None:
    seed_cover_review(api.state.db, folder=str(tmp_path))
    body = {"profile": "main", "query": {**Q, "folder": "/etc"}, "review_id": "v1"}
    shop.release.clear()
    r = await post(api, "/api/covers/search", {**body, "providers": ["shop"]})
    assert r.status_code == 202
    await until(lambda: shop.queries)
    assert shop.queries[0].folder == str(tmp_path)
    search_id = r.json()["search_id"]
    cancel = await api.client.request("DELETE", f"/api/covers/search/{search_id}", json={})
    assert (cancel.status_code, cancel.json()) == (200, {"search_id": search_id})
    await until(lambda: cover_events(api.state.db, "covers.done"))
    assert cover_events(api.state.db, "covers.done")[0]["cancelled"] is True
    bad = await post(api, "/api/covers/search", {"profile": "main", "query": Q, "providers": ["x"]})
    assert (bad.status_code, bad.json()["error"]["message"]) == (400, "no cover provider named x")


async def test_COVERS_SEARCH_20_images_only_of_known_candidates_with_a_strict_csp(
    api: Api, shop: Shop, images: respx.MockRouter
) -> None:
    await post(api, "/api/covers/search", {"profile": "main", "query": Q, "providers": ["shop"]})
    await until(lambda: cover_events(api.state.db, "covers.done"))
    first = cover_events(api.state.db, "covers.done")[0]["ranked"][0]
    r = await api.client.get(f"/api/covers/image/{first['id']}", params={"profile": "main"})
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert r.content == jpeg(1000, 1000)
    thumb = await api.client.get(
        f"/api/covers/image/{first['id']}", params={"profile": "main", "thumb": "1"}
    )
    assert thumb.content == jpeg(250, 250)
    unknown = await api.client.get("/api/covers/image/abc123", params={"profile": "main"})
    assert unknown.status_code == 404
    stored = await api.client.get(f"/api/covers/image/{'0' * 64}", params={"profile": "main"})
    assert stored.status_code == 404


async def test_COVERS_SEARCH_21_queue_lists_cover_reviews(api: Api, shop: Shop) -> None:
    run_id = seed_cover_review(api.state.db)
    items = (await api.client.get("/api/review")).json()
    (item,) = [i for i in items if i["kind"] == "cover"]
    assert (item["id"], item["run_id"]) == ("v1", run_id)
    assert item["cover_review"]["label"] == "Artist - Album"
    assert (await api.client.get("/api/covers/reviews/v1")).json()["album_id"] == "album-1"
    assert (await api.client.get("/api/covers/reviews/nope")).status_code == 404


async def test_COVERS_SEARCH_21_a_person_may_choose_a_filtered_image(
    api: Api, shop: Shop, images: respx.MockRouter
) -> None:
    seed_cover_review(api.state.db)
    tiny = cover_review("v1", "x").candidates[0].id  # 100x100: under min_size
    r = await post(
        api, "/api/covers/reviews/v1/decision", {"decision": "choose", "candidate_id": tiny}
    )
    assert r.status_code == 202, r.text
    assert api.state.covers.store("main").has(r.json()["sha256"])


async def test_COVERS_SEARCH_21_choose_queues_the_job_once(
    api: Api, shop: Shop, images: respx.MockRouter
) -> None:
    seed_cover_review(api.state.db)
    await post(api, "/api/covers/search", {"profile": "main", "query": Q, "providers": ["shop"]})
    await until(lambda: cover_events(api.state.db, "covers.done"))
    found = cover_events(api.state.db, "covers.done")[0]["ranked"][1]["id"]  # from a new search
    r = await post(
        api, "/api/covers/reviews/v1/decision", {"decision": "choose", "candidate_id": found}
    )
    assert r.status_code == 202, r.text
    body = r.json()
    job = api.state.db.job(body["job_id"])
    assert job is not None
    assert (job.kind, job.payload["sha256"], job.payload["by"]) == (
        "cover_apply",
        body["sha256"],
        "ui",
    )
    assert api.state.covers.store("main").has(body["sha256"])
    again = await post(api, "/api/covers/reviews/v1/decision", {"decision": "skip"})
    assert (again.status_code, again.json()["error"]["code"]) == (409, "busy")


async def test_COVERS_SEARCH_21_skip_resolves_at_once(api: Api, shop: Shop) -> None:
    seed_cover_review(api.state.db)
    r = await post(api, "/api/covers/reviews/v1/decision", {"decision": "skip"})
    assert (r.status_code, r.json()) == (202, {"job_id": None, "sha256": None})
    done = AppCoverReviews(api.state.db).get("v1")
    assert done is not None
    assert (done.state, done.decided_by) == ("skipped", "ui")
    again = await post(api, "/api/covers/reviews/v1/decision", {"decision": "fail"})
    assert (again.status_code, again.json()["error"]["code"]) == (409, "already_resolved")
    missing = await post(api, "/api/covers/reviews/v1/decision", {"decision": "choose"})
    assert missing.status_code == 409


async def test_COVERS_SEARCH_21_local_images_only_from_the_album_folder(
    api: Api, shop: Shop, tmp_path: Path
) -> None:
    seed_cover_review(api.state.db, folder=str(tmp_path / "album"))
    elsewhere = tmp_path / "other.jpg"
    elsewhere.write_bytes(jpeg(800, 800))
    candidate = CoverCandidate.make("local", path=str(elsewhere), match_confidence=1)
    api.state.covers.cache(CoverSettings()).remember(candidate)
    r = await post(
        api, "/api/covers/reviews/v1/decision", {"decision": "choose", "candidate_id": candidate.id}
    )
    assert (r.status_code, r.json()["error"]["message"]) == (
        400,
        "a local image must be in the album's folder",
    )


def test_COVERS_SEARCH_22_read_only_worker_answers_album_art(tmp_path: Path) -> None:
    from rifferr.backends.fake import FakeBackend
    from rifferr.core.covers import ART_FIELD
    from rifferr.worker.readonly import RequestFailed, album_art

    art = tmp_path / "cover.jpg"
    art.write_bytes(jpeg(600, 600))
    fb = FakeBackend()
    with_art = fb.add_album({"album": "A", "artpath": str(art), ART_FIELD: "a" * 64, "items": []})
    without = fb.add_album({"album": "B", "items": []})
    answer = album_art(fb, {"payload": {"album_id": with_art.id}})
    assert answer == {"sha256": "a" * 64, "path": str(art)}
    assert album_art(fb, {"payload": {"album_id": without.id}}) == {"sha256": None, "path": None}
    with pytest.raises(RequestFailed):
        album_art(fb, {"payload": {"album_id": "nope"}})


async def test_COVERS_SEARCH_22_album_art_route_404s_without_art(api: Api) -> None:
    r = await api.client.get("/api/albums/album-x/art", params={"profile": "main"})
    assert r.status_code == 404


async def test_COVER_PICKER_23_old_reviews_are_served_with_the_search_name(
    api: Api, shop: Shop
) -> None:
    from rifferr.profile_store import config_root, profile_dir

    seed_cover_review(api.state.db)  # stored query: album "Album", from before B-237
    path = profile_dir(config_root(), "main") / "profile.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "search:\n  album_strip: ['um$']\n")
    (item,) = [i for i in (await api.client.get("/api/review")).json() if i["kind"] == "cover"]
    assert item["cover_review"]["query"]["album"] == "Alb"
    assert item["cover_review"]["label"] == "Artist - Album"
    one = (await api.client.get("/api/covers/reviews/v1")).json()
    assert (one["query"]["album"], one["query"]["artist"]) == ("Alb", "Artist")
    assert len(one["candidates"]) == 1  # stored candidates are kept
    stored = AppCoverReviews(api.state.db).get("v1")
    assert stored is not None
    assert stored.query.album == "Album"


async def test_COVER_PICKER_23_queue_reads_the_profile_once(
    api: Api, shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rifferr.search_names as names

    run_id = seed_cover_review(api.state.db)
    AppCoverReviews(api.state.db).add(cover_review("v2", run_id))
    calls: list[str] = []
    real = names.load_profile
    monkeypatch.setattr(
        names, "load_profile", lambda root, name: calls.append(name) or real(root, name)
    )
    covers = [i for i in (await api.client.get("/api/review")).json() if i["kind"] == "cover"]
    assert len(covers) == 2
    assert calls == ["main"]

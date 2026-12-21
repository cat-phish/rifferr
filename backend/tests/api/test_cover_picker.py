"""F-COVER-PICKER routes: album cover queries and covers outside a run, the user's own
images, the profile's provider defaults, and art caching (COVER-PICKER-2, -8, -10, -14,
-16 to -18)."""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any

import pytest
import respx
from PIL import Image

from rifferr.appdb import AppChangeSets
from rifferr.core.covers import ART_FIELD, CoverCandidate, CoverSettings, rank, sha256_hex
from rifferr.profile_store import config_root, profile_dir
from tests.api.conftest import (
    Api,
    Q,
    Shop,
    cover_events,
    post,
    real_api,
    seed_cover_review,
    wait_job,
)
from tests.backends.beets.conftest import BeetsEnv
from tests.backends.beets.conftest import beets_env as beets_env
from tests.backends.beets.test_apply import imported
from tests.conftest import until
from tests.covers.images import jpeg, png

pytestmark = pytest.mark.usefixtures("shared_library")


async def first_album(api: Api) -> dict[str, Any]:
    r = await api.client.get("/api/profiles/main/library")
    assert r.status_code == 200, r.text
    album: dict[str, Any] = r.json()["albums"][0]
    return album


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


async def upload(api: Api, data: bytes, profile: str = "main") -> Any:
    return await api.client.post(
        "/api/covers/uploads", params={"profile": profile}, json={"data": b64(data)}
    )


# -- COVER-PICKER-8 -------------------------------------------------------------------------


def test_COVER_PICKER_8_ranking_keeps_hidden_candidates_with_their_reason() -> None:
    settings = CoverSettings()
    big = CoverCandidate.make(
        "a", image_url="https://x/1", width=1000, height=1000, match_confidence=1
    )
    small = CoverCandidate.make(
        "a", image_url="https://x/2", width=100, height=100, match_confidence=1
    )
    wide = CoverCandidate.make(
        "a", image_url="https://x/3", width=1000, height=500, match_confidence=1
    )
    unknown = CoverCandidate.make("a", image_url="https://x/4", match_confidence=0.8)
    ranking = rank([big, small, wide, unknown], settings, {"a": 2})
    assert [(c.id, c.score, c.size_score, c.filtered) for c in ranking.ranked] == [
        (big.id, 2.0, 1.0, None),
        (unknown.id, 0.8, 0.5, None),
    ]
    assert {c.id: c.filtered for c in ranking.hidden} == {small.id: "small", wide.id: "aspect"}
    assert ranking.dropped == {"a": {"small": 1, "aspect": 1}}


async def test_COVER_PICKER_8_events_carry_size_score_and_filtered(
    api: Api, shop: Shop, images: respx.MockRouter
) -> None:
    await post(api, "/api/covers/search", {"profile": "main", "query": Q, "providers": ["shop"]})
    await until(lambda: cover_events(api.state.db, "covers.done"))
    candidate = cover_events(api.state.db, "covers.candidate")[0]["candidate"]
    assert (candidate["score"], candidate["size_score"], candidate["filtered"]) == (1.0, 1.0, None)
    assert cover_events(api.state.db, "covers.done")[0]["hidden"] == []


# -- COVER-PICKER-2, -14 --------------------------------------------------------------------


async def test_COVER_PICKER_2_album_cover_query(api: Api) -> None:
    album = await first_album(api)
    r = await api.client.get(f"/api/profiles/main/albums/{album['id']}/cover-query")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["query"]["album"] == "Album 0"
    assert body["query"]["folder"] is None
    assert body["art_sha256"] is None
    missing = await api.client.get("/api/profiles/main/albums/nope/cover-query")
    assert missing.status_code == 404


async def test_COVER_PICKER_14_search_by_album_takes_the_folder_from_the_library(
    api: Api, shop: Shop, images: respx.MockRouter
) -> None:
    album = await first_album(api)
    body = {"profile": "main", "query": {**Q, "folder": "/etc"}, "providers": ["shop"]}
    r = await post(api, "/api/covers/search", {**body, "album_id": album["id"]})
    assert r.status_code == 202, r.text
    await until(lambda: shop.queries)
    assert shop.queries[0].folder == album["path"]
    both = await post(api, "/api/covers/search", {**body, "album_id": "x", "review_id": "y"})
    assert both.status_code == 400


async def test_COVER_PICKER_22_a_held_choice_is_stored_not_set(
    api: Api, shop: Shop, images: respx.MockRouter
) -> None:
    album = await first_album(api)
    await post(api, "/api/covers/search", {"profile": "main", "query": Q, "providers": ["shop"]})
    await until(lambda: cover_events(api.state.db, "covers.done"))
    best = cover_events(api.state.db, "covers.done")[0]["ranked"][0]["id"]
    url = f"/api/profiles/main/albums/{album['id']}/cover"
    r = await post(api, url, {"candidate_id": best, "hold": True})
    assert r.status_code == 202, r.text
    held = r.json()
    assert held["sha256"] == sha256_hex(jpeg(1000, 1000))
    assert held["changeset_id"] is None
    assert held["job_id"] is None
    assert (await api.client.get("/api/profiles/main/changes")).json() == []  # nothing queued
    art = await api.client.get(f"/api/profiles/main/art/{held['sha256']}")
    assert art.status_code == 200
    assert sha256_hex(art.content) == held["sha256"]
    assert (await api.client.get("/api/profiles/main/art/" + "0" * 64)).status_code == 404
    assert (await api.client.get("/api/profiles/main/art/nope")).status_code == 400


async def test_COVER_PICKER_22_stored_art_thumbnail(api: Api) -> None:
    original = io.BytesIO()
    Image.new("RGB", (1000, 800)).save(original, format="JPEG")
    data = original.getvalue()
    sha, _ = api.state.covers.store("main").put(data)
    url = f"/api/profiles/main/art/{sha}"
    art = await api.client.get(url)
    assert (art.status_code, art.content) == (200, data)
    thumb = await api.client.get(url, params={"thumb": True})
    assert thumb.status_code == 200
    assert thumb.headers["etag"] != art.headers["etag"]
    with Image.open(io.BytesIO(thumb.content)) as preview:
        assert preview.size == (128, 102)


async def test_REVIEW_POLISH_8_stored_art_size_bounds_the_longest_side(api: Api) -> None:
    original = io.BytesIO()
    Image.new("RGB", (1000, 800)).save(original, format="JPEG")
    data = original.getvalue()
    sha, _ = api.state.covers.store("main").put(data)
    url = f"/api/profiles/main/art/{sha}"
    thumb = await api.client.get(url, params={"thumb": True})
    big = await api.client.get(url, params={"size": 600})
    assert big.status_code == 200, big.text
    assert big.headers["etag"] not in (thumb.headers["etag"], f'"{sha}"')
    with Image.open(io.BytesIO(big.content)) as preview:
        assert preview.size == (600, 480)
    # never upscaled: a size above the original returns the original
    same = await api.client.get(url, params={"size": 1200})
    assert same.content == data
    for bad in (10, 5000):
        assert (await api.client.get(url, params={"size": bad})).status_code in (400, 422)


async def test_COVER_PICKER_14_album_cover_is_an_undoable_manual_changeset(
    api: Api, shop: Shop, images: respx.MockRouter
) -> None:
    album = await first_album(api)
    await post(api, "/api/covers/search", {"profile": "main", "query": Q, "providers": ["shop"]})
    await until(lambda: cover_events(api.state.db, "covers.done"))
    best = cover_events(api.state.db, "covers.done")[0]["ranked"][0]["id"]
    r = await post(api, f"/api/profiles/main/albums/{album['id']}/cover", {"candidate_id": best})
    assert r.status_code == 202, r.text
    queued = r.json()
    assert queued["sha256"] == sha256_hex(jpeg(1000, 1000))
    job = await wait_job(api, queued["job_id"])
    assert job.state == "succeeded", job.error
    stored = AppChangeSets(api.state.db).get(queued["changeset_id"])
    assert stored is not None
    assert stored.state == "applied"
    (change,) = stored.changeset.targets[0].changes
    assert (change.field, change.new, change.old) == (ART_FIELD, queued["sha256"], None)
    assert stored.changeset.source.kind == "manual"
    (edit,) = (await api.client.get("/api/profiles/main/changes")).json()
    assert edit["changeset"]["id"] == queued["changeset_id"]
    assert edit["journal_id"] is not None

    # A cover changed meanwhile: the old one the user saw no longer matches.
    second = cover_events(api.state.db, "covers.done")[0]["ranked"][1]["id"]
    r = await post(
        api,
        f"/api/profiles/main/albums/{album['id']}/cover",
        {"candidate_id": second, "old_sha256": "f" * 64},
    )
    assert r.status_code == 202, r.text
    await wait_job(api, r.json()["job_id"])
    conflicted = AppChangeSets(api.state.db).get(r.json()["changeset_id"])
    assert conflicted is not None
    assert conflicted.state == "conflicted"


async def test_COVER_PICKER_14_refusals(
    api: Api, shop: Shop, images: respx.MockRouter, tmp_path: Path
) -> None:
    album = await first_album(api)
    url = f"/api/profiles/main/albums/{album['id']}/cover"
    unknown = await post(api, url, {"candidate_id": "abc"})
    assert unknown.status_code == 404
    elsewhere = tmp_path / "other.jpg"
    elsewhere.write_bytes(jpeg(800, 800))
    local = CoverCandidate.make("local", path=str(elsewhere), match_confidence=1)
    api.state.covers.cache(CoverSettings()).remember(local)
    r = await post(api, url, {"candidate_id": local.id})
    assert (r.status_code, r.json()["error"]["message"]) == (
        400,
        "a local image must be in the album's folder",
    )
    tiny = CoverCandidate.make("shop", image_url="https://covers.test/tiny.jpg", match_confidence=1)
    api.state.covers.cache(CoverSettings()).remember(tiny)
    r = await post(api, url, {"candidate_id": tiny.id})
    assert r.status_code == 202, r.text  # filtered, but a person may choose it (COVERS-SEARCH-21)


# -- COVER-PICKER-17, -18 -------------------------------------------------------------------


async def test_COVER_PICKER_18_upload_becomes_a_candidate(api: Api, shop: Shop) -> None:
    r = await upload(api, png(1200, 1200))
    assert r.status_code == 201, r.text
    candidate = r.json()["candidate"]
    assert (candidate["provider"], candidate["width"], candidate["height"]) == (
        "upload",
        1200,
        1200,
    )
    assert (candidate["score"], candidate["filtered"]) == (1.0, None)
    image = await api.client.get(f"/api/covers/image/{candidate['id']}", params={"profile": "main"})
    assert (image.status_code, image.content) == (200, png(1200, 1200))
    small = (await upload(api, jpeg(200, 200))).json()["candidate"]
    assert small["filtered"] == "small"  # accepted, shown as hidden


async def test_COVER_PICKER_18_upload_refusals(api: Api, shop: Shop) -> None:
    r = await upload(api, b"GIF89a not an image")
    assert (r.status_code, r.json()["error"]["message"]) == (422, "not a JPEG or PNG image")
    r = await api.client.post(
        "/api/covers/uploads", params={"profile": "main"}, json={"data": "***"}
    )
    assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_image")
    yaml = profile_dir(config_root(), "main") / "profile.yaml"
    yaml.write_text(yaml.read_text() + "covers:\n  max_bytes: 1KB\n")
    r = await upload(api, png(1200, 1200) + b"\0" * 4096)
    assert r.status_code == 413, r.text
    assert (r.status_code, r.json()["error"]["code"]) == (413, "too_large")
    r = await upload(api, png(10, 10), profile="nope")
    assert r.status_code == 404
    r = await api.client.post(
        "/api/covers/uploads",
        params={"profile": "main"},
        content=b64(png(10, 10)),
        headers={"content-type": "text/plain"},
    )
    assert r.status_code == 415  # JSON-only (F-SECURITY)


async def test_COVER_PICKER_17_uploaded_image_can_be_chosen_in_a_review(
    api: Api, shop: Shop
) -> None:
    seed_cover_review(api.state.db)
    candidate = (await upload(api, jpeg(900, 900))).json()["candidate"]
    r = await post(
        api,
        "/api/covers/reviews/v1/decision",
        {"decision": "choose", "candidate_id": candidate["id"]},
    )
    assert r.status_code == 202, r.text
    assert r.json()["sha256"] == sha256_hex(jpeg(900, 900))


# -- COVER-PICKER-10 ------------------------------------------------------------------------


PROFILE_COVERS = """\
covers:
  # weights the user tuned
  extensions: {JPEG: jpg}
  target_size: 1200
  providers:
    - name: itunes
      weight: 2   # keep this comment
      settings:
        size: 600
    - name: shop
"""


async def test_COVER_PICKER_10_save_provider_defaults(api: Api, shop: Shop) -> None:
    yaml = profile_dir(config_root(), "main") / "profile.yaml"
    yaml.write_text(yaml.read_text() + PROFILE_COVERS)
    api.state.covers.providers["itunes"] = shop  # registered under another name
    view = (await api.client.get("/api/profiles/main/covers")).json()
    assert [(p["name"], p["enabled"], p["weight"]) for p in view["providers"]] == [
        ("itunes", True, 2),
        ("shop", True, 1),
    ]
    assert view["registered"] == ["itunes", "shop"]
    body = {
        "providers": [
            {"name": "shop", "enabled": True, "weight": 3.5},
            {"name": "itunes", "enabled": False, "weight": 2},
        ],
        "profile_hash": view["profile_hash"],
    }
    r = await api.client.put("/api/profiles/main/covers/providers", json=body)
    assert r.status_code == 200, r.text
    saved = r.json()
    assert [(p["name"], p["enabled"], p["weight"]) for p in saved["providers"]] == [
        ("shop", True, 3.5),
        ("itunes", False, 2),
    ]
    text = yaml.read_text()
    assert "# weights the user tuned" in text
    assert "extensions: {JPEG: jpg}" in text
    assert saved["extensions"] == {"JPEG": "jpg"}
    assert "# keep this comment" in text
    assert "size: 600" in text
    assert "target_size: 1200" in text
    # The same hash again: the file changed since it was read.
    stale = await api.client.put("/api/profiles/main/covers/providers", json=body)
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "conflict")
    bad = await api.client.put(
        "/api/profiles/main/covers/providers",
        json={
            **body,
            "profile_hash": saved["profile_hash"],
            "providers": [{"name": "nosuch", "enabled": True, "weight": 1}],
        },
    )
    assert bad.status_code == 400
    twice = await api.client.put(
        "/api/profiles/main/covers/providers",
        json={
            **body,
            "profile_hash": saved["profile_hash"],
            "providers": [body["providers"][0], body["providers"][0]],
        },
    )
    assert twice.status_code == 400


async def test_COVER_PICKER_10_saved_weights_rank_the_next_search(
    api: Api, shop: Shop, images: respx.MockRouter
) -> None:
    view = (await api.client.get("/api/profiles/main/covers")).json()
    r = await api.client.put(
        "/api/profiles/main/covers/providers",
        json={
            "providers": [{"name": "shop", "enabled": True, "weight": 2}],
            "profile_hash": view["profile_hash"],
        },
    )
    assert r.status_code == 200, r.text
    await post(api, "/api/covers/search", {"profile": "main", "query": Q})
    await until(lambda: cover_events(api.state.db, "covers.done"))
    ranked = cover_events(api.state.db, "covers.done")[0]["ranked"]
    assert [c["score"] for c in ranked] == [2.0, 1.0]


# -- COVER-PICKER-16 ------------------------------------------------------------------------


async def test_COVER_PICKER_16_album_art_has_an_etag(
    api: Api, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    art = tmp_path / "cover.jpg"
    art.write_bytes(jpeg(600, 600))
    sha = sha256_hex(art.read_bytes())

    async def ask(*_: Any, **__: Any) -> dict[str, Any]:
        return {"path": str(art), "sha256": sha}

    monkeypatch.setattr("rifferr.api.routes.covers.ask", ask)
    r = await api.client.get("/api/albums/a1/art", params={"profile": "main"})
    assert r.status_code == 200
    assert r.headers["etag"] == f'"{sha}"'
    assert r.headers["cache-control"] == "private, max-age=3600"
    again = await api.client.get(
        "/api/albums/a1/art", params={"profile": "main"}, headers={"if-none-match": f'"{sha}"'}
    )
    assert (again.status_code, again.content) == (304, b"")


# -- COVER-PICKER-20, -21: manual search links --------------------------------------------


def test_COVER_PICKER_21_default_search_links_are_google_images_and_amazon() -> None:
    links = CoverSettings().search_links
    assert [link.name for link in links] == ["Google Images", "Amazon"]
    assert all(link.url.startswith("https://") and "{query}" in link.url for link in links)
    assert CoverSettings.model_validate({"search_links": []}).search_links == []


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert({query})",
        "ftp://example.com/?q={query}",
        "https://{artist}.example.com/",
        "https://example.com{album}/x",
        "https://example.com/?q={title}",
        "https://example.com/?q={query",
        "example.com/?q={query}",
    ],
)
def test_COVER_PICKER_21_bad_search_link_templates_are_refused(url: str) -> None:
    with pytest.raises(ValueError, match="search link"):
        CoverSettings.model_validate({"search_links": [{"name": "X", "url": url}]})


def test_COVER_PICKER_21_search_link_names_are_unique() -> None:
    link = {"name": "Shop", "url": "https://shop.example/?q={query}"}
    with pytest.raises(ValueError, match="once"):
        CoverSettings.model_validate({"search_links": [link, link]})


async def test_COVER_PICKER_21_covers_route_returns_the_search_links(api: Api) -> None:
    yaml = profile_dir(config_root(), "main") / "profile.yaml"
    yaml.write_text(
        yaml.read_text()
        + "covers:\n  search_links:\n"
        + '    - {name: Discogs, url: "https://www.discogs.com/search/?q={query}"}\n'
    )
    view = (await api.client.get("/api/profiles/main/covers")).json()
    assert view["search_links"] == [
        {"name": "Discogs", "url": "https://www.discogs.com/search/?q={query}"}
    ]


# -- COVER-PICKER-23 (B-237): the picker starts from the search name ----------------------


async def test_COVER_PICKER_23_album_query_is_the_search_name(api: Api) -> None:
    album = await first_album(api)
    path = profile_dir(config_root(), "main") / "profile.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "search:\n  album_strip: [' 0$']\n")
    body = (await api.client.get(f"/api/profiles/main/albums/{album['id']}/cover-query")).json()
    assert body["query"]["album"] == "Album"
    assert body["label"].endswith("Album 0")  # the album tag and label are unchanged


async def test_COVER_ADOPT_4_hidden_local_image_is_manually_choosable(
    api: Api, tmp_path: Path
) -> None:
    data = jpeg(128, 128)
    (tmp_path / "back.jpg").write_bytes(data)
    seed_cover_review(api.state.db, folder=str(tmp_path))
    r = await post(
        api,
        "/api/covers/search",
        {"profile": "main", "query": Q, "review_id": "v1", "providers": ["local"]},
    )
    assert r.status_code == 202, r.text
    await until(lambda: cover_events(api.state.db, "covers.done"))
    (candidate,) = cover_events(api.state.db, "covers.done")[0]["hidden"]
    assert (candidate["title"], candidate["filtered"]) == ("back.jpg", "small")
    image = await api.client.get(
        f"/api/covers/image/{candidate['id']}", params={"profile": "main", "review_id": "v1"}
    )
    assert image.content == data
    decided = await post(
        api,
        "/api/covers/reviews/v1/decision",
        {"decision": "choose", "candidate_id": candidate["id"]},
    )
    assert decided.status_code == 202, decided.text
    assert decided.json()["sha256"] == sha256_hex(data)
    job = api.state.db.job(decided.json()["job_id"])
    assert job
    assert job.payload["art_source"] == "back.jpg"


@pytest.mark.parametrize("local", [True, False])
async def test_COVER_ADOPT_5_picker_and_upload_keep_bytes(beets_env: BeetsEnv, local: bool) -> None:
    backend = beets_env.backend()
    album = imported(beets_env, backend)
    folder = Path(album.path or "")
    data = png(800, 800)
    async with real_api(beets_env.root, beets_env.beetsdir) as api:
        path = profile_dir(config_root(), "main") / "profile.yaml"
        path.write_text(path.read_text() + "covers:\n  extensions: {PNG: jpg}\n")
        if local:
            src = folder / "back.PNG"
            src.write_bytes(data)
            (folder / "A.png").write_bytes(data)
            candidate = CoverCandidate.make("local", path=str(src), match_confidence=1)
            api.state.covers.cache(CoverSettings()).remember(candidate)
            cid = candidate.id
        else:
            cid = (await upload(api, data)).json()["candidate"]["id"]
        response = await post(
            api, f"/api/profiles/main/albums/{album.id}/cover", {"candidate_id": cid}
        )
        assert response.status_code == 202, response.text
        job = await wait_job(api, response.json()["job_id"])
        assert job.state == "succeeded", job.error
        assert (folder / "cover.jpg").read_bytes() == data
        if local:
            assert not (folder / "back.PNG").exists()
            assert (folder / "A.png").exists()

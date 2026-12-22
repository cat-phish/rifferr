"""API tests for F-LIBRARY-HUB (LIBRARY-HUB-2 .. -11)."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from rifferr.backends.beets.snapshots import album_id
from rifferr.profile_store import config_root, create_profile, profile_dir
from tests.api.conftest import Api, real_api, stream
from tests.backends.beets.conftest import BeetsEnv, seed
from tests.backends.beets.conftest import beets_env as beets_env


async def test_LIBRARY_HUB_2_library_pagination_and_lazy_items_route(api: Api) -> None:
    r = await api.client.get(
        "/api/profiles/main/library",
        params={"limit": 2, "offset": 0, "include_items": False, "include_art_hash": False},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert [a["fields"]["album"] for a in body["albums"]] == ["Album 0", "Album 1"]
    assert body["matched"] == 3
    assert body["truncated"] is True
    assert body["offset"] == 0
    assert all(a["items"] == [] for a in body["albums"])
    assert all(body["item_counts"][a["id"]] >= 1 for a in body["albums"])

    r2 = await api.client.get(
        "/api/profiles/main/library",
        params={"limit": 2, "offset": 2, "include_items": False},
    )
    assert r2.status_code == 200, r2.text
    body2 = r2.json()
    assert [a["fields"]["album"] for a in body2["albums"]] == ["Album 2"]
    assert body2["truncated"] is False


async def test_LIBRARY_HUB_3_album_art_thumbnail_route(beets_env: BeetsEnv) -> None:
    backend = beets_env.backend()
    seed(backend, [{"album": "Live", "albumartist": "Band", "items": [{"title": "Song"}]}])
    art = beets_env.music / "cover.jpg"
    Image.new("RGB", (400, 200), color=(200, 50, 50)).save(art)
    with backend.library() as lib:
        album = next(iter(lib.albums()))
        album.artpath = bytes(art)
        album.store()

    async with real_api(beets_env.root, beets_env.beetsdir) as api:
        r = await api.client.get(
            f"/api/albums/{album_id(album)}/art", params={"profile": "main", "thumb": True}
        )
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "image/jpeg"
        with Image.open(io.BytesIO(r.content)) as thumb:
            assert thumb.size == (128, 64)
            assert thumb.getpixel((64, 32)) == pytest.approx((200, 50, 50), abs=3)


async def test_REVIEW_POLISH_8_album_art_size(beets_env: BeetsEnv) -> None:
    backend = beets_env.backend()
    seed(backend, [{"album": "Live", "albumartist": "Band", "items": [{"title": "Song"}]}])
    art = beets_env.music / "cover.jpg"
    Image.new("RGB", (400, 200), color=(200, 50, 50)).save(art)
    with backend.library() as lib:
        album = next(iter(lib.albums()))
        album.artpath = bytes(art)
        album.store()

    async with real_api(beets_env.root, beets_env.beetsdir) as api:
        url = f"/api/albums/{album_id(album)}/art"
        small = await api.client.get(url, params={"profile": "main", "size": 64})
        assert small.status_code == 200, small.text
        with Image.open(io.BytesIO(small.content)) as img:
            assert img.size == (64, 32)
        # smaller than the asked size: served as it is, not upscaled
        big = await api.client.get(url, params={"profile": "main", "size": 600})
        assert big.content == art.read_bytes()
        assert big.headers["etag"] != small.headers["etag"]


async def test_LIBRARY_HUB_4_stats_route(api: Api) -> None:
    r = await api.client.get("/api/profiles/main/library/stats")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["db_initialized"] is True
    assert body["albums"] == 3
    assert body["items"] == 3
    assert len(body["recent"]) == 3
    assert "attention" in body


@pytest.mark.parametrize(
    ("by", "titles"),
    [("album", ["Live", "Live"]), ("loose", ["Band's Best", "Bands Best"])],
)
async def test_LIBRARY_HUB_5_duplicates_route(
    beets_env: BeetsEnv, by: str, titles: list[str]
) -> None:
    backend = beets_env.backend()
    seed(
        backend,
        [
            {"album": title, "albumartist": "Band", "items": [{"title": "Song"}]}
            for title in [*titles, "Solo"]
        ],
    )
    async with real_api(beets_env.root, beets_env.beetsdir) as api:
        r = await api.client.get("/api/profiles/main/library/duplicates", params={"by": by})
        assert r.status_code == 200, r.text
        (group,) = r.json()
        assert sorted(entry["label"] for entry in group["entries"]) == [
            f"Band - {title}" for title in titles
        ]
        assert len({entry["id"] for entry in group["entries"]}) == 2


async def test_LIBRARY_HUB_6_path_drift_route(beets_env: BeetsEnv) -> None:
    backend = beets_env.backend()
    seed(backend, [{"album": "Misplaced", "albumartist": "Band", "items": [{"title": "Song"}]}])
    async with real_api(beets_env.root, beets_env.beetsdir) as api:
        r = await api.client.get("/api/profiles/main/library/path-drift")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["checked"] == body["drifted"] == 1
        (album,) = body["albums"]
        assert album["label"] == "Band - Misplaced"
        assert album["current_dir"] == "/fake/Misplaced"
        assert album["expected_dir"] == str(beets_env.music / "Band" / "Misplaced")


async def test_LIBRARY_HUB_7_prune_scan_route(api: Api) -> None:
    r = await api.client.post("/api/profiles/main/library/prune-scan", json={"query": ""})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["checked"] == 3
    assert len(body["missing"]) == 3  # fake paths don't exist on disk


async def test_LIBRARY_HUB_8_remove_albums_route(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RIFFERR_TEST_MAIN_LIBRARY", "1")
    aid = (await api.client.get("/api/profiles/main/library")).json()["albums"][0]["id"]
    async with stream(api, "/api/profiles/main/events") as until:
        r = await api.client.post(
            "/api/profiles/main/library/remove",
            json={"album_ids": [aid], "delete_files": False},
        )
        assert r.status_code == 202, r.text
        seen = await until("job.finished")
        done = seen[-1]["data"]["data"]
        assert done["state"] == "succeeded"
        assert done["result"]["removed"] == [aid]


async def test_LIBRARY_HUB_9_promote_targets_and_promote_validation(
    api: Api, tmp_path: Path
) -> None:
    create_profile(config_root(), "target")
    inbox = tmp_path / "target-inbox"
    inbox.mkdir()
    api.add_workflow(
        "watch",
        f"name: watch\non:\n  watch:\n    path: {inbox}\nsteps:\n  - id: a\n    uses: test.echo\n",
        profile="target",
    )
    r = await api.client.get("/api/profiles/main/library/promote-targets")
    assert r.status_code == 200, r.text
    assert r.json() == [{"profile": "target", "folder": str(inbox)}]

    # Arbitrary path not in watched folders is refused
    bad = await api.client.post(
        "/api/profiles/main/library/promote",
        json={
            "album_ids": ["album-1"],
            "target_profile": "target",
            "target_folder": str(tmp_path / "elsewhere"),
        },
    )
    assert (bad.status_code, bad.json()["error"]["code"]) == (400, "bad_request")

    # Same profile is refused
    same = await api.client.post(
        "/api/profiles/main/library/promote",
        json={
            "album_ids": ["album-1"],
            "target_profile": "main",
            "target_folder": str(inbox),
        },
    )
    assert same.status_code == 400


async def test_LIBRARY_HUB_10_action_runs_and_confirm_gates(api: Api) -> None:
    # Mutating beet_write requires confirm: true
    r = await api.client.post(
        "/api/profiles/main/library/actions/run",
        json={"kind": "beet_write", "query": "", "dry_run": False, "confirm": False},
    )
    assert (r.status_code, r.json()["error"]["code"]) == (400, "confirm_required")

    # Dry-run beet_write does not require confirm
    r2 = await api.client.post(
        "/api/profiles/main/library/actions/run",
        json={"kind": "beet_write", "query": "", "dry_run": True},
    )
    assert r2.status_code == 202, r2.text
    assert r2.json()["id"]

    # Confirm-gated beet_mbsync works when confirm: true
    r3 = await api.client.post(
        "/api/profiles/main/library/actions/run",
        json={"kind": "beet_mbsync", "query": "", "confirm": True},
    )
    assert r3.status_code == 202, r3.text

    # Plugin check rejected when plugin is not enabled in profile's beets config
    r4 = await api.client.post(
        "/api/profiles/main/library/actions/run",
        json={"kind": "plugin_check", "plugin": "missing"},
    )
    assert (r4.status_code, r4.json()["error"]["code"]) == (409, "plugin_not_enabled")

    # Non-mutating built-in workflows (move, covers, prune, adopt)
    for kind in ("move", "covers", "prune", "adopt"):
        resp = await api.client.post(
            "/api/profiles/main/library/actions/run", json={"kind": kind, "query": ""}
        )
        assert resp.status_code == 202, f"{kind}: {resp.text}"


async def test_LIBRARY_HUB_11_saved_queries_roundtrip_and_custom_command_trust(
    api: Api,
) -> None:
    yaml_path = profile_dir(config_root(), "main") / "profile.yaml"
    yaml_path.write_text(
        "# keep this comment\n"
        "backend: beets\n"
        "ui:\n"
        "  library_commands:\n"
        "    - name: List lossless\n"
        "      command: ls\n"
        "      args: ['-a']\n"
        "      read_only: true\n",
        encoding="utf-8",
    )

    # Save queries via API and check comment + library_commands survive round-trip
    r = await api.client.put(
        "/api/profiles/main/library/saved-queries",
        json={
            "saved_queries": [
                {"name": "Missing art", "query": "^artpath::.", "scope": "album"},
                {"name": "FLAC", "query": "format:FLAC", "scope": "item"},
            ]
        },
    )
    assert r.status_code == 200, r.text
    assert len(r.json()) == 2
    saved_text = yaml_path.read_text(encoding="utf-8")
    assert "# keep this comment" in saved_text
    assert "List lossless" in saved_text

    # Custom command starts untrusted and refuses to run
    cfg = (await api.client.get("/api/profiles/main/library/config")).json()
    assert cfg["commands_trusted"] is False
    assert len(cfg["commands_sha256"]) == 64

    refused = await api.client.post(
        "/api/profiles/main/library/actions/run",
        json={"kind": "custom_command", "command_name": "List lossless"},
    )
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "untrusted_commands")

    # Wrong hash refused
    bad_trust = await api.client.post(
        "/api/profiles/main/library/commands/trust",
        json={"sha256": "0" * 64},
    )
    assert (bad_trust.status_code, bad_trust.json()["error"]["code"]) == (409, "hash_mismatch")

    # Trust with real hash, then custom command runs
    trusted = await api.client.post(
        "/api/profiles/main/library/commands/trust",
        json={"sha256": cfg["commands_sha256"]},
    )
    assert trusted.status_code == 200, trusted.text
    assert trusted.json()["commands_trusted"] is True

    ok_run = await api.client.post(
        "/api/profiles/main/library/actions/run",
        json={"kind": "custom_command", "command_name": "List lossless"},
    )
    assert ok_run.status_code == 202, ok_run.text


# -- LIBRARY-HUB-14: "All N matching" for runs from the Browse page ---------------------------


def test_LIBRARY_HUB_14_select_step_takes_all_or_a_limit() -> None:
    from ruamel.yaml import YAML

    from rifferr.api.models import LibraryActionRunBody, ScriptLibraryRun
    from rifferr.api.routes.library import _select_step  # pyright: ignore[reportPrivateUsage]
    from rifferr.api.routes.scripts import library_run_source

    every = LibraryActionRunBody.model_validate({"kind": "move", "query": "x", "all": True})
    assert _select_step("x", every) == {
        "id": "select",
        "uses": "library.select",
        "with": {"query": "x", "all": True},
    }
    assert _select_step("x", LibraryActionRunBody(kind="move"))["with"] == {
        "query": "x",
        "limit": 200,
    }
    assert _select_step("x", LibraryActionRunBody(kind="move"), fallback=7)["with"] == {
        "query": "x",
        "limit": 7,
    }
    assert _select_step("x", LibraryActionRunBody(kind="move", limit=3), 7)["with"] == {
        "query": "x",
        "limit": 3,
    }

    def selected(limit: int | None) -> object:
        return YAML(typ="safe").load(library_run_source("ep.yaml", "q", limit))["steps"][0]["with"]

    assert selected(None) == {"query": "q", "all": True}
    assert selected(5) == {"query": "q", "limit": 5}
    assert "artist:Björk" in library_run_source("ep.yaml", "artist:Björk", 5)
    with pytest.raises(ValueError, match="either limit or all"):
        ScriptLibraryRun.model_validate({"query": "", "all": True, "limit": 5})


async def test_LIBRARY_HUB_14_all_and_limit_are_exclusive_over_http(api: Api) -> None:
    r = await api.client.post(
        "/api/profiles/main/library/actions/run",
        json={"kind": "move", "query": "", "all": True, "limit": 5},
    )
    assert r.status_code == 400
    ok = await api.client.post(
        "/api/profiles/main/library/actions/run", json={"kind": "move", "query": "", "all": True}
    )
    assert ok.status_code == 202, ok.text


# -- LIBRARY-HUB-15: Set/Delete field on every match, as a reviewed run ------------------------


async def _review_items(api: Api, run_id: str) -> list[dict[str, Any]]:
    for _ in range(300):
        run = (await api.client.get(f"/api/runs/{run_id}")).json()
        assert run["state"] not in ("failed", "cancelled"), run
        if run["state"] == "waiting_review":
            break
        await asyncio.sleep(0.05)
    queue = (await api.client.get("/api/review", params={"profile": "main"})).json()
    return [q for q in queue if q["kind"] == "changeset" and q["run_id"] == run_id]


async def test_LIBRARY_HUB_15_bulk_set_reviews_literal_values_on_every_match(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RIFFERR_TEST_MAIN_LIBRARY", "1")  # three EP albums in the worker
    r = await api.client.post(
        "/api/profiles/main/library/bulk-edit",
        json={"query": "albumtype:ep", "set": {"comments": "$5 50% {x}, y", "genres": ["A", "$b"]}},
    )
    assert r.status_code == 202, r.text
    items = await _review_items(api, r.json()["id"])
    assert len(items) == 3  # the fake library's three EP albums: all of them, no limit
    cs = (await api.client.get(f"/api/changesets/{items[0]['id']}")).json()["changeset"]
    [target] = cs["targets"]
    new = {c["field"]: c["new"] for c in target["changes"]}
    assert new == {"comments": "$5 50% {x}, y", "genres": ["A", "$b"]}


async def test_LIBRARY_HUB_15_bulk_delete_on_items(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RIFFERR_TEST_MAIN_LIBRARY", "1")  # three EP albums in the worker
    r = await api.client.post(
        "/api/profiles/main/library/bulk-edit",
        json={"query": "", "scope": "item", "delete": ["title"]},
    )
    assert r.status_code == 202, r.text
    items = await _review_items(api, r.json()["id"])
    assert len(items) == 3
    cs = (await api.client.get(f"/api/changesets/{items[0]['id']}")).json()["changeset"]
    assert [t["target"]["scope"] for t in cs["targets"]] == ["item"]
    assert [c["field"] for c in cs["targets"][0]["changes"]] == ["title"]


async def test_LIBRARY_HUB_15_bulk_edit_refusals(api: Api) -> None:
    url = "/api/profiles/main/library/bulk-edit"
    both = await api.client.post(url, json={"set": {"a": "1"}, "delete": ["a"]})
    assert both.status_code == 422
    assert (await api.client.post(url, json={"delete": ["a", "a"]})).status_code == 400
    fields = {f"f{i}": "x" for i in range(49)}
    assert (
        await api.client.post(url, json={"set": fields, "delete": ["a", "b"]})
    ).status_code == 400
    assert (await api.client.post(url, json={"set": fields, "delete": ["a"]})).status_code == 202
    neither = await api.client.post(url, json={"query": ""})
    assert neither.status_code == 400
    curly = await api.client.post(url, json={"query": "{{ vars.x }}", "delete": ["b"]})
    assert (curly.status_code, curly.json()["error"]["code"]) == (400, "bad_request")
    yaml_path = profile_dir(config_root(), "main") / "profile.yaml"
    yaml_path.write_text(yaml_path.read_text() + "changes:\n  protect: [year]\n", encoding="utf-8")
    prot = await api.client.post(url, json={"set": {"album": "other"}, "delete": ["year"]})
    assert (prot.status_code, prot.json()["error"]["code"]) == (409, "protected_field")


async def test_ALBUM_EDIT_4_LIBRARY_HUB_15_item_scope_keeps_only_matching_tracks(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RIFFERR_TEST_MAIN_LIBRARY", "1")
    literal = "{{ vars.x }} $album 50%"
    r = await api.client.post(
        "/api/profiles/main/library/bulk-edit",
        json={
            "scope": "item",
            "query": "title:a/b",
            "set": {"title": literal, "genres": ["A", literal]},
            "delete": ["track"],
        },
    )
    assert r.status_code == 202, r.text
    items = await _review_items(api, r.json()["id"])
    assert len(items) == 3
    cs = (await api.client.get(f"/api/changesets/{items[0]['id']}")).json()["changeset"]
    [target] = cs["targets"]
    assert target["target"]["scope"] == "item"
    assert {c["field"]: c["new"] for c in target["changes"]} == {
        "title": literal,
        "genres": ["A", literal],
        "track": None,
    }


async def test_ALBUM_EDIT_2_matching_fields_in_scope(api: Api) -> None:
    url = "/api/profiles/main/library/fields"
    albums = (await api.client.get(url)).json()
    assert albums["album"] == "text"
    assert "title" not in albums
    tracks = (await api.client.get(url, params={"scope": "item", "query": "title:a/b"})).json()
    assert tracks["track"] == "number"
    assert (await api.client.get(url, params={"query": "album:missing"})).json() == {}


# -- LIBRARY-HUB-16: one bulk review item for a big Library-page run -------------------------

_BIG = 55


async def _waiting(api: Api, run_id: str) -> None:
    for _ in range(600):
        run = (await api.client.get(f"/api/runs/{run_id}")).json()
        assert run["state"] not in ("failed", "cancelled", "succeeded"), run
        if run["state"] == "waiting_review":
            return
        await asyncio.sleep(0.05)
    raise AssertionError("run never waited for review")


async def test_ALBUM_EDIT_4_LIBRARY_HUB_16_library_run_is_one_bulk_item_with_paged_changes(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RIFFERR_TEST_MAIN_LIBRARY", "1")
    monkeypatch.setenv("RIFFERR_TEST_ALBUMS", str(_BIG))
    r = await api.client.post(
        "/api/profiles/main/library/bulk-edit",
        json={"query": "", "set": {"comments": "x"}, "delete": ["albumtype"]},
    )
    assert r.status_code == 202, r.text
    run_id = r.json()["id"]
    await _waiting(api, run_id)
    queue = (await api.client.get("/api/review", params={"profile": "main"})).json()
    mine = [q for q in queue if q["run_id"] == run_id]
    assert [q["kind"] for q in mine] == ["bulk"]
    bulk = mine[0]["bulk"]
    assert bulk["total"] == _BIG
    assert len(bulk["samples"]) == 20
    fields = {f["field"]: f for f in bulk["fields"]}
    assert fields["albumtype"]["count"] == _BIG
    field = fields["comments"]
    assert field["count"] == _BIG
    assert field["pairs"] == [{"op": "set", "old": None, "new": "x", "count": _BIG}]

    page = (await api.client.get(f"/api/runs/{run_id}/changes", params={"limit": 50})).json()
    assert page["total"] == _BIG
    assert len(page["items"]) == 50
    rest = (
        await api.client.get(f"/api/runs/{run_id}/changes", params={"offset": 50, "limit": 50})
    ).json()
    assert len(rest["items"]) == _BIG - 50

    # One album decided on its own; Accept all then decides only the rest.
    one = page["items"][0]["changeset"]["id"]
    d = await api.client.post(f"/api/changesets/{one}/decision", json={"decision": "reject"})
    assert d.status_code == 202, d.text
    for _ in range(300):
        got = (await api.client.get(f"/api/changesets/{one}")).json()
        if got["state"] == "rejected":
            break
        await asyncio.sleep(0.05)
    all_ = await api.client.post(f"/api/runs/{run_id}/decisions", json={"decision": "accept"})
    assert all_.status_code == 202
    assert len(all_.json()["job_ids"]) == _BIG - 1
    assert (await api.client.get(f"/api/runs/{run_id}/changes?offset=999")).json()["items"] == []
    missing = await api.client.get("/api/runs/nope/changes")
    assert missing.status_code == 404


async def test_LIBRARY_HUB_16_other_runs_keep_one_card_per_changeset(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RIFFERR_TEST_MAIN_LIBRARY", "1")
    monkeypatch.setenv("RIFFERR_TEST_ALBUMS", str(_BIG))
    from rifferr.api.models import LibraryBulkEditBody
    from rifferr.api.move_with import bulk_edit_source

    source, run_vars = bulk_edit_source(LibraryBulkEditBody(query="", set={"comments": "y"}))
    wf = profile_dir(config_root(), "main") / "workflows" / "big-tidy.yaml"
    wf.parent.mkdir(parents=True, exist_ok=True)
    wf.write_text(source.replace("library-bulk-edit", "big-tidy"), encoding="utf-8")
    r = await api.client.post(
        "/api/runs", json={"profile": "main", "workflow": "big-tidy", "vars": run_vars}
    )
    assert r.status_code == 201, r.text
    run_id = r.json()["id"]
    await _waiting(api, run_id)
    queue = (await api.client.get("/api/review", params={"profile": "main"})).json()
    kinds = [q["kind"] for q in queue if q["run_id"] == run_id]
    assert kinds == ["changeset"] * _BIG


def test_FIELD_SUGGEST_1_labels_in_file_order_safe_paths_and_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from rifferr.choice_rules import suggestion_labels

    rules = tmp_path / "rules"
    (rules / "sub").mkdir(parents=True)
    known = "target: genres\nrules:\n  - {label: Punk, actions: [{set: {genres: Different}}]}\n"
    (rules / "sub" / "z.yaml").write_text(known.replace("Punk", "Pop Punk"))
    (rules / "b.yml").write_text(known.replace("Punk", "Ska"))
    (rules / "a.yaml").write_text(
        known + "  - {label: Jazz, when: 'year:1990', actions: [{set: {genres: Jazz}}]}\n"
        "  - {label: Ska, actions: [{set: {genres: Ska}}]}\n"
    )
    (rules / "other.yaml").write_text(known.replace("genres", "mood"))
    (rules / "memory.yaml").write_text("remembered: {one: two}\n")
    (rules / "names.yaml").write_text("- a name\n")
    (rules / "bad.yaml").write_text("target: genres\nrules: [{label: Broken}]")
    (tmp_path / "outside.yaml").write_text(known.replace("Punk", "Secret"))
    (rules / "escape.yaml").symlink_to(tmp_path / "outside.yaml")
    assert suggestion_labels(tmp_path, "genres", "") == ["Punk", "Jazz", "Ska", "Pop Punk"]
    assert suggestion_labels(tmp_path, "genres", "uN") == ["Punk", "Pop Punk"]
    assert caplog.text.count("bad.yaml") == 1
    assert "memory.yaml" not in caplog.text
    assert "names.yaml" not in caplog.text
    (rules / "bad.yaml").write_text(known.replace("Punk", "Fixed"))
    assert suggestion_labels(tmp_path, "genres", "fix") == ["Fixed"]


async def test_FIELD_SUGGEST_1_3_profile_values_while_busy(api: Api) -> None:
    from tests.api.conftest import SLOW

    create_profile(config_root(), "other")
    for profile in ("main", "other"):
        rules = profile_dir(config_root(), profile) / "rules"
        rules.mkdir(exist_ok=True)
        (rules / "unused.yaml").write_text(
            f"target: album\nrules:\n  - label: {profile} Album\n"
            "    actions: [{set: {album: X}}]\n"
        )
    api.add_workflow("slow", SLOW)
    run = await api.start("slow")
    url = "/api/profiles/main/library/values"
    params = {"field": "album", "scope": "album", "q": "LbU", "limit": 1}
    try:
        response = await api.client.get(url, params=params)
        assert response.status_code == 200, response.text
        assert response.json() == {"rule_values": ["main Album"], "values": ["Album 0"]}
        assert (await api.client.get(f"/api/runs/{run}")).json()["state"] in ("queued", "running")
    finally:
        await api.client.post(f"/api/runs/{run}/cancel")
    other = await api.client.get(url.replace("main", "other"), params=params)
    assert other.json()["rule_values"] == ["other Album"]
    assert (await api.client.get(url.replace("main", "missing"), params=params)).status_code == 404
    for bad in (
        {"limit": 21},
        {"limit": 0},
        {"scope": "all"},
        {"field": "album; DROP TABLE albums"},
    ):
        assert (await api.client.get(url, params=params | bad)).status_code == 400


async def test_FIELD_SUGGEST_2_3_authenticated_profile_isolation(beets_env: BeetsEnv) -> None:
    seed(
        beets_env.backend(),
        [{"albumartist": "Band", "album": "Private", "items": [{"title": "Track"}]}],
    )
    empty = BeetsEnv(beets_env.root / "empty")
    empty.write_config()
    create_profile(config_root(), "empty", empty.beetsdir)
    async with real_api(beets_env.root, beets_env.beetsdir) as api:
        url = "/api/profiles/main/library/values?field=album&scope=album"
        denied = await api.client.get(url, headers={"authorization": "Bearer invalid"})
        assert denied.status_code == 401
        assert (await api.client.get(url)).json()["values"] == ["Private"]
        assert (await api.client.get(url.replace("main", "empty"))).json()["values"] == []
        assert not (empty.beetsdir / "library.db").exists()

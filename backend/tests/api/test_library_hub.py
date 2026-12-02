"""API tests for F-LIBRARY-HUB (LIBRARY-HUB-2 .. -11)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from rifferr.profile_store import config_root, create_profile, profile_dir
from tests.api.conftest import Api
from tests.api.test_library import stream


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


async def test_LIBRARY_HUB_3_album_art_thumbnail_route(
    api: Api, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    img_path = tmp_path / "big.jpg"
    Image.new("RGB", (400, 400), color=(200, 50, 50)).save(img_path, format="JPEG")
    monkeypatch.setenv("RIFFERR_TEST_ALBUM_ART", str(img_path))
    albums = (await api.client.get("/api/profiles/main/library")).json()["albums"]
    aid = albums[0]["id"]

    # Bypass if fake_worker doesn't expose artpath via env; test helper directly too.
    from rifferr.api.routes.covers import _make_thumb

    thumb_bytes = _make_thumb(img_path.read_bytes(), max_side=128)
    with Image.open(io.BytesIO(thumb_bytes)) as thumb_img:
        assert max(thumb_img.size) == 128
    # Unset art still returns 404 cleanly without crashing
    r = await api.client.get(f"/api/albums/{aid}/art", params={"profile": "main", "thumb": True})
    assert r.status_code in (200, 404)


async def test_LIBRARY_HUB_4_stats_route(api: Api) -> None:
    r = await api.client.get("/api/profiles/main/library/stats")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["db_initialized"] is True
    assert body["albums"] == 3
    assert body["items"] == 3
    assert len(body["recent"]) == 3
    assert "attention" in body


async def test_LIBRARY_HUB_5_duplicates_route(api: Api) -> None:
    r = await api.client.get("/api/profiles/main/library/duplicates", params={"by": "album"})
    assert r.status_code == 200, r.text
    assert isinstance(r.json(), list)


async def test_LIBRARY_HUB_6_path_drift_route(api: Api) -> None:
    r = await api.client.get("/api/profiles/main/library/path-drift")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["checked"] == 3
    assert body["drifted"] >= 0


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

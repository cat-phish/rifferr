"""F-WORKFLOW-EDIT: saving and checking workflow YAML from the browser."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from rifferr.engine.events import profile_stream
from rifferr.profile_store import WORKFLOWS_DIR, config_root, profile_dir
from tests.api.conftest import ECHO, Api

Q = {"profile": "main"}
COMMENTED = "# keep me\n" + ECHO
SHELL = "name: t\nsteps:\n  - {id: s, uses: shell, with: {run: [curl, 'https://x.test']}}\n"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def folder() -> Path:
    return profile_dir(config_root(), "main") / WORKFLOWS_DIR


async def test_WORKFLOW_EDIT_1_2_save_over_loaded_hash(api: Api) -> None:
    api.add_workflow("t", ECHO)
    loaded = (await api.client.get("/api/workflows/t", params=Q)).json()["sha256"]
    r = await api.client.put(
        "/api/workflows/t", params=Q, json={"yaml": COMMENTED, "sha256": loaded}
    )
    assert r.status_code == 200, r.text
    assert r.json()["sha256"] == sha(COMMENTED)
    assert (folder() / "t.yaml").read_text() == COMMENTED  # as typed, comment kept
    assert not list(folder().glob(".tmp-*"))


async def test_WORKFLOW_EDIT_2_hash_mismatch_writes_nothing(api: Api) -> None:
    path = api.add_workflow("t", ECHO)
    path.write_text(ECHO + "# edited elsewhere\n")
    r = await api.client.put(
        "/api/workflows/t", params=Q, json={"yaml": COMMENTED, "sha256": sha(ECHO)}
    )
    assert (r.status_code, r.json()["error"]["code"]) == (409, "hash_mismatch")
    assert path.read_text() == ECHO + "# edited elsewhere\n"


async def test_WORKFLOW_EDIT_3_create_and_exists(api: Api) -> None:
    r = await api.client.put("/api/workflows/new", params=Q, json={"yaml": ECHO, "sha256": None})
    assert r.status_code == 200, r.text
    assert (folder() / "new.yaml").read_text() == ECHO
    r = await api.client.put("/api/workflows/new", params=Q, json={"yaml": ECHO, "sha256": None})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "exists")


async def test_WORKFLOW_EDIT_3_save_with_hash_to_missing_file(api: Api) -> None:
    r = await api.client.put("/api/workflows/gone", params=Q, json={"yaml": ECHO, "sha256": "ab"})
    assert r.status_code == 404


@pytest.mark.parametrize("name", ["..x", ".hidden", "a\\b"])
async def test_WORKFLOW_EDIT_15_names_stay_in_workflows_folder(api: Api, name: str) -> None:
    r = await api.client.put(
        f"/api/workflows/{name}", params=Q, json={"yaml": ECHO, "sha256": None}
    )
    assert (r.status_code, r.json()["error"]["code"]) == (400, "invalid_workflow_name")
    r = await api.client.post("/api/workflows/check", params=Q, json={"name": name, "yaml": ECHO})
    assert r.status_code == 400


async def test_WORKFLOW_EDIT_4_invalid_text_is_saved_with_errors(api: Api) -> None:
    api.add_workflow("t", ECHO)
    bad = "name: t\nsteps:\n  - {id: a, uses: no.such.step}\n"
    r = await api.client.put("/api/workflows/t", params=Q, json={"yaml": bad, "sha256": sha(ECHO)})
    assert r.status_code == 200
    body = r.json()
    assert body["valid"] is False
    assert body["errors"]
    assert (folder() / "t.yaml").read_text() == bad


async def test_WORKFLOW_EDIT_5_too_large(api: Api) -> None:
    big = ECHO + "#" * (1024 * 1024)
    r = await api.client.put("/api/workflows/big", params=Q, json={"yaml": big, "sha256": None})
    assert (r.status_code, r.json()["error"]["code"]) == (413, "too_large")
    assert not (folder() / "big.yaml").exists()


async def test_WORKFLOW_EDIT_6_save_never_trusts(api: Api) -> None:
    path = api.add_workflow("t", ECHO)
    api.state.db.trust(sha(ECHO), str(path), "test", "main")
    assert (await api.client.get("/api/workflows/t", params=Q)).json()["trusted"] is True
    r = await api.client.put(
        "/api/workflows/t", params=Q, json={"yaml": COMMENTED, "sha256": sha(ECHO)}
    )
    assert r.json()["trusted"] is False
    assert (await api.client.get("/api/workflows/t", params=Q)).json()["trusted"] is False


async def test_WORKFLOW_EDIT_7_saved_event(api: Api) -> None:
    r = await api.client.put("/api/workflows/e", params=Q, json={"yaml": ECHO, "sha256": None})
    assert r.status_code == 200
    events = api.state.db.events_since(profile_stream("main"), 0)
    saved = [e for e in events if e.type == "workflow.saved"]
    assert [e.data for e in saved] == [{"profile": "main", "name": "e", "sha256": sha(ECHO)}]


async def test_WORKFLOW_EDIT_8_check_unsaved_text(api: Api) -> None:
    r = await api.client.post("/api/workflows/check", params=Q, json={"name": "t", "yaml": SHELL})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sha256"] == sha(SHELL)
    assert any(f["step_id"] == "s" for f in body["safety"])  # WORKFLOW-EDIT-11
    assert not (folder() / "t.yaml").exists()


async def test_WORKFLOW_EDIT_10_syntax_error_has_a_line(api: Api) -> None:
    text = "name: t\nsteps:\n  - id: a\n   uses: x\n"
    r = await api.client.post("/api/workflows/check", params=Q, json={"name": "t", "yaml": text})
    errors = r.json()["errors"]
    assert errors
    assert errors[0]["line"] is not None


async def test_WORKFLOW_EDIT_18_check_returns_warnings(api: Api) -> None:
    text = "name: t\nsteps:\n  - {id: s, uses: shell, when: 'genres:^$', with: {run: [ls]}}\n"
    r = await api.client.post("/api/workflows/check", params=Q, json={"name": "t", "yaml": text})
    assert r.status_code == 200, r.text
    (warning,) = r.json()["warnings"]
    assert warning.startswith("step 's': 'genres:^$' matches the text '^$'")
    r = await api.client.post("/api/workflows/check", params=Q, json={"name": "t", "yaml": SHELL})
    assert r.json()["warnings"] == []

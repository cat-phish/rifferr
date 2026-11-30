"""F-IN-PLACE through the API: the match count for Start run (IN-PLACE-9) and "Run on
library" for one script, switched on per script (IN-PLACE-10)."""

from __future__ import annotations

import pytest
import yaml

from rifferr.profile_store import config_root, profile_dir
from tests.api.conftest import Api

EP = "actions:\n  - set: { album: '$album (EP)' }\n"
SCRIPTS = "/api/profiles/main/scripts"


async def test_IN_PLACE_9_step_info_and_match_count(api: Api) -> None:
    api.add_workflow(
        "tidy",
        "name: tidy\nvars:\n  query: {default: 'albumtype:ep'}\nsteps:\n"
        "  - {id: select, uses: library.select, with: {query: '{{ vars.query }}', limit: 2}}\n",
    )
    r = await api.client.get("/api/workflows/tidy", params={"profile": "main"})
    assert r.status_code == 200, r.text
    assert r.json()["steps"][0]["select_query"] == "{{ vars.query }}"
    page = await api.client.get(
        "/api/profiles/main/library", params={"query": "albumtype:ep", "limit": 1}
    )
    assert page.status_code == 200, page.text
    assert page.json()["matched"] == 3
    assert page.json()["truncated"] is True


async def test_IN_PLACE_10_switched_on_per_script(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RIFFERR_TEST_MAIN_LIBRARY", "1")  # three albums in the worker
    for name in ("ep", "other"):
        assert (await api.client.put(f"{SCRIPTS}/{name}", json={"text": EP})).status_code == 200
    listed = {s["name"]: s for s in (await api.client.get(SCRIPTS)).json()}
    assert listed["ep"]["run_on_library"] is False
    refused = await api.client.post(f"{SCRIPTS}/ep/run-on-library", json={"query": ""})
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "not_enabled"

    r = await api.client.put(f"{SCRIPTS}/ep/run-on-library", json={"enabled": True})
    assert r.status_code == 200, r.text
    assert r.json()["run_on_library"] is True
    listed = {s["name"]: s for s in (await api.client.get(SCRIPTS)).json()}
    assert (listed["ep"]["run_on_library"], listed["other"]["run_on_library"]) == (True, False)
    stored = yaml.safe_load(
        (profile_dir(config_root(), "main") / "profile.yaml").read_text(encoding="utf-8")
    )
    assert stored["scripts"] == {"run_on_library": ["ep"]}

    bad = await api.client.post(f"{SCRIPTS}/ep/run-on-library", json={"query": "{{ x }}"})
    assert bad.status_code == 400
    started = await api.client.post(
        f"{SCRIPTS}/ep/run-on-library", json={"query": "albumtype:ep", "limit": 2}
    )
    assert started.status_code == 202, started.text
    run_id = started.json()["id"]

    async def waiting() -> bool:
        body = (await api.client.get(f"/api/runs/{run_id}")).json()
        assert body["state"] not in ("failed", "cancelled"), body
        return body["state"] == "waiting_review"

    import asyncio

    for _ in range(300):
        if await waiting():
            break
        await asyncio.sleep(0.05)
    run = (await api.client.get(f"/api/runs/{run_id}")).json()
    assert run["workflow"] == "script:ep"
    queue = (await api.client.get("/api/review", params={"profile": "main"})).json()
    assert len([q for q in queue if q["kind"] == "changeset" and q["run_id"] == run_id]) == 2

    off = await api.client.put(f"{SCRIPTS}/ep/run-on-library", json={"enabled": False})
    assert off.json()["run_on_library"] is False
    stored = yaml.safe_load(
        (profile_dir(config_root(), "main") / "profile.yaml").read_text(encoding="utf-8")
    )
    assert (stored.get("scripts") or {}).get("run_on_library", []) == []

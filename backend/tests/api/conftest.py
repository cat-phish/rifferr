from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from collections.abc import AsyncIterator, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from pydantic import JsonValue

from rifferr.api.app import ApiSettings, create_api
from rifferr.api.security import SecurityConfig, secure
from rifferr.api.state import ServerState
from rifferr.appdb import AppCoverReviews, AppDB, AppLanes, Job
from rifferr.core.changeset import ChangeSource, TargetRef
from rifferr.core.covers import CoverCandidate, CoverQuery, CoverReview, RankedCandidate
from rifferr.core.imports import FolderItem, ImportCandidate, ImportDecision
from rifferr.core.review import GateAlbum, ReviewGate
from rifferr.covers.http import CoverHttp
from rifferr.covers.service import CoverService
from rifferr.engine.events import profile_stream
from rifferr.engine.lanes import Hold, Lane
from rifferr.profile_store import WORKFLOWS_DIR, config_root, create_profile, profile_dir
from tests.conftest import until, wf
from tests.covers.images import jpeg, png
from tests.worker.fake_worker import registry

FAKE_WORKER = str(Path(__file__).parents[1] / "worker" / "fake_worker.py")
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"


ECHO = wf(
    "{id: a, uses: test.echo, with: {message: hi}}",
    "{id: b, uses: test.echo, with: {message: bye}}",
)
SLOW = wf("{id: a, uses: test.slow, with: {cooperative: true}}")


def settings(tmp_path: Path, **kw: Any) -> ApiSettings:
    db = tmp_path / "app.db"
    defaults: dict[str, Any] = {
        "port": PORT,
        "db_path": db,
        "frontend_dir": None,
        "worker_command": lambda p: [sys.executable, FAKE_WORKER, "--profile", p, "--db", str(db)],
        "preview_command": lambda p: [sys.executable, FAKE_WORKER, "--profile", p, "--read-only"],
        "registry": registry(),
        "keepalive": 0.2,
        "write_token": False,
    }
    return ApiSettings(**{**defaults, **kw})


@dataclass
class Api:
    app: FastAPI
    settings: ApiSettings
    client: httpx.AsyncClient

    @property
    def state(self) -> ServerState:
        return self.app.state.rifferr

    def add_workflow(
        self, name: str, text: str, profile: str = "main", suffix: str = ".yaml"
    ) -> Path:
        path = profile_dir(config_root(), profile) / WORKFLOWS_DIR / f"{name}{suffix}"
        path.write_text(text, encoding="utf-8")
        return path

    async def start(self, workflow: str, profile: str = "main", **vars: str) -> str:
        r = await self.client.post(
            "/api/runs", json={"profile": profile, "workflow": workflow, "vars": vars}
        )
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    async def wait_finished(self, run_id: str, timeout: float = 15) -> dict[str, Any]:
        async def poll() -> dict[str, Any]:
            while True:
                r = await self.client.get(f"/api/runs/{run_id}")
                body: dict[str, Any] = r.json()
                if body["state"] in ("succeeded", "failed", "cancelled"):
                    return body
                await asyncio.sleep(0.05)

        return await asyncio.wait_for(poll(), timeout)


def auth_client(app: Any, token: str, base: str = BASE) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=base,
        headers={"authorization": f"Bearer {token}", "origin": base},
    )


@contextlib.asynccontextmanager
async def serve_api(s: ApiSettings) -> AsyncIterator[Api]:
    app = create_api(s)
    async with (
        app.router.lifespan_context(app),
        auth_client(secure(app, s.security()), s.token) as client,
    ):
        yield Api(app, s, client)


@contextlib.asynccontextmanager
async def real_api(tmp_path: Path, beetsdir: Path, **kw: Any) -> AsyncIterator[Api]:
    create_profile(config_root(), "main", beetsdir)
    settings = ApiSettings(db_path=tmp_path / "app.db", write_token=False, **kw)
    async with serve_api(settings) as api:
        yield api


@pytest.fixture
async def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Api]:
    monkeypatch.setenv("RIFFERR_TEST_HEARTBEAT", "0.2")
    create_profile(config_root(), "main")
    async with serve_api(settings(tmp_path)) as api:
        yield api


def parse_sse(text: str) -> list[dict[str, Any]]:
    """SSE messages (comments dropped) as {id, event, data}."""
    out: list[dict[str, Any]] = []
    for block in text.split("\n\n"):
        msg: dict[str, Any] = {}
        for line in block.splitlines():
            if not line or line.startswith(":"):
                continue
            key, _, value = line.partition(": ")
            msg[key] = json.loads(value) if key == "data" else value
        if msg:
            out.append(msg)
    return out


@contextlib.asynccontextmanager
async def stream(api: Api, path: str, last_event_id: str | None = None) -> AsyncIterator[Any]:
    """An endless SSE response, read chunk by chunk (httpx would buffer it forever)."""
    app = secure(api.app, api.settings.security())
    chunks: asyncio.Queue[bytes] = asyncio.Queue()
    disconnect = asyncio.Event()

    async def receive() -> dict[str, Any]:
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            assert message["status"] == 200, message
        elif message.get("body"):
            await chunks.put(message["body"])

    headers = [
        (b"host", f"127.0.0.1:{PORT}".encode()),
        (b"authorization", f"Bearer {api.settings.token}".encode()),
    ]
    if last_event_id is not None:
        headers.append((b"last-event-id", last_event_id.encode()))
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", PORT),
    }
    task = asyncio.create_task(app(scope, receive, send))  # type: ignore[arg-type]

    async def until(event: str) -> list[dict[str, Any]]:
        seen: list[dict[str, Any]] = []
        async with asyncio.timeout(15):
            while not seen or seen[-1]["event"] != event:
                chunk = await chunks.get()
                seen.extend(parse_sse(chunk.decode()))
        return seen

    try:
        yield until
    finally:
        disconnect.set()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


T0 = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
SOURCE = ChangeSource(kind="step", name="tags.script")


def waiting_run(db: AppDB, holds: list[str] = (), gates: list[str] = ()) -> Job:  # type: ignore[assignment]
    """A run suspended for review, as the worker leaves it (RUN-14)."""
    job = db.submit("main", {"source": ECHO, "vars": {}}, workflow="tagging")
    assert db.claim_next("main") is not None
    lane_holds = [Hold("changeset", ref) for ref in holds] + [Hold("gate", ref) for ref in gates]
    AppLanes(db).save(job.run, [Lane("a1", "Band - Live", "waiting", None, lane_holds)])
    assert db.suspend(job.run, "p", list(holds), list(gates))
    return job


def gate(gate_id: str, run_id: str, *, minutes: int = 0, on_reject: str = "stop") -> ReviewGate:
    return ReviewGate(
        id=gate_id,
        profile="main",
        run_id=run_id,
        step_id="check",
        albums=[GateAlbum(target=TargetRef(scope="album", id="a1"), label="Band - Live")],
        on_reject=on_reject,  # type: ignore[arg-type]
        on_timeout="continue",
        created_at=T0 + timedelta(minutes=minutes),
        deadline=T0 + timedelta(days=30),
    )


async def post(api: Api, path: str, body: dict[str, Any] | None = None) -> Any:
    return await api.client.post(path, json=body if body is not None else {})


async def wait_job(api: Api, job_id: str, timeout: float = 15) -> Job:
    def finished() -> Job | None:
        job = api.state.db.job(job_id)
        if job is not None and job.state in ("succeeded", "failed", "cancelled"):
            return job
        return None

    return await until(finished, timeout, interval=0.05)


class Shop:
    name = "shop"
    hosts = frozenset({"covers.test"})
    needs = False

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.release.set()
        self.queries: list[CoverQuery] = []

    async def search(
        self, query: CoverQuery, settings: Mapping[str, JsonValue], http: CoverHttp
    ) -> AsyncIterator[CoverCandidate]:
        self.queries.append(query)
        yield CoverCandidate.make(
            "shop",
            image_url="https://covers.test/a.jpg",
            match_confidence=1.0,
            width=1000,
            height=1000,
            thumb_url="https://covers.test/a-thumb.jpg",
        )
        await self.release.wait()
        yield CoverCandidate.make(
            "shop",
            image_url="https://covers.test/b.jpg",
            match_confidence=0.5,
            width=1000,
            height=1000,
        )


@pytest.fixture
def shop(api: Api, tmp_path: Path) -> Shop:
    shop = Shop()
    api.state.covers = CoverService(
        {"shop": shop}, cache_root=tmp_path / "cache", art_root=lambda p: tmp_path / "art" / p
    )
    return shop


@pytest.fixture
def images() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://covers.test/a.jpg").respond(content=jpeg(1000, 1000))
        mock.get("https://covers.test/a-thumb.jpg").respond(content=jpeg(250, 250))
        mock.get("https://covers.test/b.jpg").respond(content=png(1000, 1000))
        mock.get("https://covers.test/tiny.jpg").respond(content=jpeg(100, 100))
        mock.route(host="test").pass_through()
        yield mock


def cover_events(db: AppDB, type_: str) -> list[dict[str, Any]]:
    return [e.data for e in db.events_since(profile_stream("main"), 0) if e.type == type_]


def cover_review(review_id: str, run_id: str, folder: str | None = None) -> CoverReview:
    return CoverReview(
        id=review_id,
        profile="main",
        run_id=run_id,
        step_id="art",
        album_id="album-1",
        label="Artist - Album",
        query=CoverQuery(artist="Artist", album="Album", folder=folder),
        candidates=[
            RankedCandidate(
                **CoverCandidate.make(
                    "shop", image_url="https://covers.test/tiny.jpg", match_confidence=1
                ).model_dump(),
                score=0.5,
            )
        ],
        created_at=T0,
    )


def seed_cover_review(db: AppDB, folder: str | None = None) -> str:
    job = waiting_run(db, holds=[])
    AppCoverReviews(db).add(cover_review("v1", job.run, folder))
    return job.run


Q = {"artist": "Artist", "album": "Album"}


@pytest.fixture
def shared_library(monkeypatch: pytest.MonkeyPatch) -> None:
    """The main fake worker starts with the read-only worker's albums."""
    monkeypatch.setenv("RIFFERR_TEST_MAIN_LIBRARY", "1")


async def security_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    """Stand-in for the F-API app: echoes the path; sends a CORS header to be stripped."""
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [
                (b"content-type", b"text/plain"),
                (b"access-control-allow-origin", b"*"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": scope["path"].encode()})


def security_client(config: SecurityConfig, base: str = BASE) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=secure(security_app, config))  # type: ignore[arg-type]
    return httpx.AsyncClient(transport=transport, base_url=base)


def import_decision(decision_id: str, run_id: str, *, minutes: int = 0) -> ImportDecision:
    return ImportDecision(
        id=decision_id,
        profile="main",
        run_id=run_id,
        step_id="import",
        kind="match",
        path="/inbox/Band - Live",
        fingerprint="fp",
        items=[FolderItem(path="/inbox/Band - Live/01.flac", tags={"title": "One"})],
        candidates=[
            ImportCandidate(id="MusicBrainz:c1", source="MusicBrainz", album="Live", distance=0.2)
        ],
        created_at=T0 + timedelta(minutes=minutes),
    )

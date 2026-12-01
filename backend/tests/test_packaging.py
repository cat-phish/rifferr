"""F-PACKAGING: version, bundled frontend, ``--await-password`` (PACKAGING-1, -5, -9a)."""

from __future__ import annotations

import importlib.metadata
from pathlib import Path
from typing import Any

import httpx
import pytest

import rifferr
from rifferr.api.app import create_api, frontend_dir
from rifferr.api.security import SecurityConfig, check_bind, generate_token, secure
from rifferr.passwords import PasswordCheck, set_password
from tests.api.conftest import settings
from tests.cli.conftest import cli

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"


async def echo(scope: dict[str, Any], receive: Any, send: Any) -> None:
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


# -- PACKAGING-5 ------------------------------------------------------------------------


def test_PACKAGING_5_version_comes_from_the_package_metadata() -> None:
    assert rifferr.__version__ == importlib.metadata.version("rifferr")


async def test_PACKAGING_5_healthz_reports_the_version(tmp_path: Path) -> None:
    app = create_api(settings(tmp_path))
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE) as c,
    ):
        r = await c.get("/healthz")
    assert r.json() == {"status": "ok", "version": rifferr.__version__}


# -- PACKAGING-1 ------------------------------------------------------------------------


def test_PACKAGING_1_repository_build_wins_over_the_bundled_copy(tmp_path: Path) -> None:
    repo, bundled = tmp_path / "repo", tmp_path / "web"
    bundled.mkdir()
    (bundled / "index.html").write_text("bundled")
    assert frontend_dir(repo, bundled) == bundled
    repo.mkdir()
    (repo / "index.html").write_text("repo")
    assert frontend_dir(repo, bundled) == repo
    assert frontend_dir(tmp_path / "none", tmp_path / "none2") is None


# -- PACKAGING-9a -----------------------------------------------------------------------


def test_PACKAGING_9a_await_password_allows_a_wide_bind() -> None:
    check_bind("0.0.0.0", await_password=True)


async def test_PACKAGING_9a_only_healthz_answers_until_a_password_exists(
    tmp_path: Path,
) -> None:
    token = generate_token()
    path = tmp_path / "auth.json"
    config = SecurityConfig(
        port=PORT, token=token, passwords=PasswordCheck(path), await_password=True
    )
    transport = httpx.ASGITransport(app=secure(echo, config))  # type: ignore[arg-type]
    bearer = {"authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(transport=transport, base_url=BASE) as c:
        assert (await c.get("/healthz")).status_code == 200
        for p in ("/", "/api/runs", "/auth/status", "/auth/exchange"):
            r = await c.get(p, headers=bearer)
            assert r.status_code == 503, p
            assert "rifferr passwd" in r.json()["error"]["message"]
        r = await c.get("/api/runs", headers={"host": "evil.example:8765"})
        assert r.status_code == 400  # the Host allowlist stays on
        set_password(path, "correct horse battery")
        assert (await c.get("/api/runs")).status_code == 401
        assert (await c.get("/api/runs", headers=bearer)).status_code == 200


def test_PACKAGING_9a_await_password_refused_with_no_auth(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli("serve", "--await-password", "--no-auth") == 2
    assert "--await-password" in capsys.readouterr().err

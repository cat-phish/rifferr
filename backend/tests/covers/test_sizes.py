"""Real pixel sizes for cover candidates that come without them (F-COVER-SIZES), from
bounded header reads mocked with respx: no network."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from rifferr.core.covers import CoverCandidate, CoverQuery, CoverSettings, ProviderSetting
from rifferr.covers.base import CoverProvider
from rifferr.covers.cache import CoverCache
from rifferr.covers.http import CoverHttp, CoverHttpError
from rifferr.covers.providers import BUILTINS
from rifferr.covers.search import download, search
from tests.covers.images import jpeg, png

REPLIES = Path(__file__).parent / "replies"
MBID = "11111111-2222-3333-4444-555555555555"
Q = CoverQuery(artist="Boards of Canada", album="Geogaddi", year=2002, mb_albumid=MBID)
CAA_FRONT = f"https://coverartarchive.org/release/{MBID}/1111.jpg"
ITUNES = "https://is1-ssl.mzstatic.com/image/thumb/Music/aa/bb/cc/source/1200x1200bb.jpg"
ITUNES_2 = "https://is2-ssl.mzstatic.com/image/thumb/Music/dd/ee/ff/source/1200x1200bb.jpg"
FIRST_RANGE = "bytes=0-65535"
REAL_SLEEP = asyncio.sleep  # the fixture below replaces asyncio.sleep itself


def reply(name: str) -> Any:
    return json.loads((REPLIES / name).read_text())


def providers() -> dict[str, CoverProvider]:
    return {p.name: p() for p in BUILTINS}


def settings(*names: str, **rest: Any) -> CoverSettings:
    return CoverSettings(providers=[ProviderSetting(name=n) for n in names], **rest)


def cache(tmp_path: Path) -> CoverCache:
    now = datetime(2026, 12, 17, tzinfo=UTC)
    return CoverCache(tmp_path / "cache", ttl=timedelta(days=7), max_bytes=10**7, clock=lambda: now)


@pytest.fixture(autouse=True)
def no_throttle_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Discogs waits 1 s between requests; record the waits instead of sleeping."""
    waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr("rifferr.covers.http.asyncio.sleep", fake_sleep)
    return waits


def sizes(out: Any) -> dict[str, tuple[int | None, int | None]]:
    return {c.image_url: (c.width, c.height) for c in out.candidates}


# -- COVER-SIZES-1: bounded Range probes, per provider -------------------------------


@respx.mock
async def test_COVER_SIZES_1_caa_and_itunes_candidates_are_probed_with_range() -> None:
    respx.get(f"https://coverartarchive.org/release/{MBID}").respond(json=reply("caa-release.json"))
    respx.get("https://itunes.apple.com/search").respond(json=reply("itunes-search.json"))
    caa = respx.get(CAA_FRONT).respond(206, content=jpeg(1500, 1500))
    it1 = respx.get(ITUNES).respond(206, content=jpeg(600, 600))
    it2 = respx.get(ITUNES_2).respond(206, content=png(1200, 1000))
    async with httpx.AsyncClient() as client:
        out = await search(Q, settings("coverartarchive", "itunes"), providers(), client)
    for route in (caa, it1, it2):
        assert route.calls.last.request.headers["range"] == FIRST_RANGE
        assert route.calls.last.request.headers["user-agent"].startswith("Rifferr/")
    found = sizes(out)
    assert found[CAA_FRONT] == (1500, 1500)
    assert found[ITUNES] == (600, 600)
    assert found[ITUNES_2] == (1200, 1000)


@respx.mock
async def test_COVER_SIZES_1_discogs_search_and_fanarttv_are_probed_on_their_throttle(
    no_throttle_sleep: list[float],
) -> None:
    rgid = MBID
    respx.get("https://api.discogs.com/database/search").respond(json=reply("discogs-search.json"))
    respx.get(f"https://webservice.fanart.tv/v3/music/albums/{rgid}").respond(
        json=reply("fanarttv-album.json")
    )
    d1 = respx.get("https://i.discogs.com/geogaddi.jpg").respond(206, content=jpeg(600, 600))
    d2 = respx.get("https://i.discogs.com/geogaddi-re.jpg").respond(206, content=jpeg(500, 500))
    fan = respx.get(url__regex=r"https://assets\.fanart\.tv/.*").respond(
        206, content=png(1000, 1000)
    )
    s = CoverSettings(
        providers=[
            ProviderSetting(name="discogs", settings={"secret": "d"}),
            ProviderSetting(name="fanarttv", settings={"secret": "f"}),
        ]
    )
    q = Q.model_copy(update={"mb_releasegroupid": rgid})
    async with httpx.AsyncClient() as client:
        out = await search(q, s, providers(), client, secret=lambda n: f"token-{n}")
    assert d1.calls.last.request.headers["range"] == FIRST_RANGE
    assert "authorization" not in d1.calls.last.request.headers  # provider auth stays on its API
    assert d2.called
    assert fan.call_count == 2
    assert sizes(out) == {
        "https://i.discogs.com/geogaddi.jpg": (600, 600),
        "https://i.discogs.com/geogaddi-re.jpg": (500, 500),
        "https://assets.fanart.tv/fanart/music/x/albumcover/many.jpg": (1000, 1000),
        "https://assets.fanart.tv/fanart/music/x/albumcover/few.jpg": (1000, 1000),
    }
    assert len([w for w in no_throttle_sleep if w > 0]) >= 2  # discogs probes waited their turn


@respx.mock
async def test_COVER_SIZES_1_jpeg_header_past_64kb_gets_one_256kb_retry() -> None:
    big_exif = b"\xff\xe1" + (65530).to_bytes(2, "big") + b"\x00" * 65528
    image = b"\xff\xd8" + big_exif + jpeg(1400, 1400)[2:] + b"\x00" * 300_000
    seen: list[str] = []

    def serve(request: httpx.Request) -> httpx.Response:
        rng = request.headers["range"]
        seen.append(rng)
        end = int(rng.rsplit("-", 1)[1])
        return httpx.Response(206, content=image[: end + 1])

    respx.get(CAA_FRONT).mock(side_effect=serve)
    respx.get(f"https://coverartarchive.org/release/{MBID}").respond(json=reply("caa-release.json"))
    async with httpx.AsyncClient() as client:
        out = await search(Q, settings("coverartarchive"), providers(), client)
    assert seen == [FIRST_RANGE, "bytes=0-262143"]
    assert sizes(out)[CAA_FRONT] == (1400, 1400)


@respx.mock
async def test_COVER_SIZES_1_COVER_SIZES_6_server_ignoring_range_is_read_to_the_cap() -> None:
    sent: list[int] = []

    class Endless(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield jpeg(900, 900)
            for _ in range(1000):  # 64 MB if read to the end
                sent.append(1)
                yield b"\x00" * 65536

    respx.get(f"https://coverartarchive.org/release/{MBID}").respond(json=reply("caa-release.json"))
    respx.get(CAA_FRONT).mock(return_value=httpx.Response(200, stream=Endless()))
    async with httpx.AsyncClient() as client:
        out = await search(Q, settings("coverartarchive"), providers(), client)
    assert sizes(out)[CAA_FRONT] == (900, 900)
    assert len(sent) <= 2


@respx.mock
async def test_COVER_SIZES_1_get_header_bytes_caps_and_checks_hosts() -> None:
    respx.get("https://img.example.org/a.jpg").respond(200, content=b"x" * 200_000)
    respx.get("https://img.example.org/r.jpg").respond(
        302, headers={"location": "https://evil.example/a.jpg"}
    )
    async with httpx.AsyncClient() as client:
        h = CoverHttp(client, {"img.example.org"}, max_bytes=10**6, timeout=5)
        data = await h.get_header_bytes("https://img.example.org/a.jpg", max_bytes=1000)
        assert len(data) == 1000
        with pytest.raises(CoverHttpError, match="isn't one this provider may use"):
            await h.get_header_bytes("https://img.example.org/r.jpg")


async def test_COVER_SIZES_1_at_most_four_probes_per_provider_at_once() -> None:
    running = 0
    peak = 0

    async def serve(request: httpx.Request) -> httpx.Response:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await REAL_SLEEP(0.01)
        running -= 1
        return httpx.Response(206, content=jpeg(700, 700))

    class Many:
        name, hosts, needs = "many", frozenset({"img.example.org"}), False

        async def search(
            self, query: CoverQuery, settings: Any, http: CoverHttp
        ) -> AsyncIterator[CoverCandidate]:
            for i in range(10):
                yield CoverCandidate.make(
                    "many", image_url=f"https://img.example.org/{i}.jpg", match_confidence=1
                )

    with respx.mock:
        respx.get(url__regex=r"https://img\.example\.org/.*").mock(side_effect=serve)
        async with httpx.AsyncClient() as client:
            out = await search(Q, settings("many"), {"many": Many()}, client)
    assert 1 < peak <= 4
    assert all((c.width, c.height) == (700, 700) for c in out.candidates)


async def test_COVER_SIZES_1_cancelling_the_search_stops_running_probes() -> None:
    started, stopped = asyncio.Event(), asyncio.Event()

    async def hang(request: httpx.Request) -> httpx.Response:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
        raise AssertionError("unreachable")

    with respx.mock:
        respx.get(f"https://coverartarchive.org/release/{MBID}").respond(
            json=reply("caa-release.json")
        )
        respx.get(CAA_FRONT).mock(side_effect=hang)
        async with httpx.AsyncClient() as client:
            task = asyncio.create_task(search(Q, settings("coverartarchive"), providers(), client))
            await asyncio.wait_for(started.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    assert stopped.is_set()


# -- COVER-SIZES-2: dimension cache ------------------------------------------------------


@respx.mock
async def test_COVER_SIZES_2_probed_sizes_are_cached_and_reused(tmp_path: Path) -> None:
    respx.get(f"https://coverartarchive.org/release/{MBID}").respond(json=reply("caa-release.json"))
    probe = respx.get(CAA_FRONT).respond(206, content=jpeg(1500, 1500))
    c = cache(tmp_path)
    async with httpx.AsyncClient() as client:
        await search(Q, settings("coverartarchive"), providers(), client, cache=c)
        assert c.dimensions(CAA_FRONT) == (1500, 1500)
        again = await search(
            Q, settings("coverartarchive"), providers(), client, cache=c, refresh=True
        )
    assert probe.call_count == 1
    assert sizes(again)[CAA_FRONT] == (1500, 1500)


def test_COVER_SIZES_2_dimension_cache_keys_and_expiry(tmp_path: Path) -> None:
    now = [datetime(2026, 12, 17, tzinfo=UTC)]
    c = CoverCache(tmp_path, ttl=timedelta(days=7), max_bytes=10**6, clock=lambda: now[0])
    c.store_dimensions("https://IMG.example.org/a.jpg#x", 800, 600)
    assert c.dimensions("https://img.example.org/a.jpg") == (800, 600)
    assert c.dimensions("https://img.example.org/b.jpg") is None
    now[0] += timedelta(days=8)
    assert c.dimensions("https://img.example.org/a.jpg") is None


@respx.mock
async def test_COVER_SIZES_2_full_downloads_fill_the_dimension_cache(tmp_path: Path) -> None:
    url = "https://e-cdns-images.dzcdn.net/ok.jpg"
    respx.get(url).respond(content=jpeg(1000, 1000))
    c = cache(tmp_path)
    cand = CoverCandidate.make("deezer", image_url=url, match_confidence=1)
    async with httpx.AsyncClient() as client:
        await download(cand, CoverSettings(), providers(), client, cache=c)
    assert c.dimensions(url) == (1000, 1000)


# -- COVER-SIZES-3: scores and hard filters use the real size ----------------------------


@respx.mock
async def test_COVER_SIZES_3_real_sizes_rerank_and_filter() -> None:
    respx.get(f"https://coverartarchive.org/release/{MBID}").respond(json=reply("caa-release.json"))
    respx.get("https://itunes.apple.com/search").respond(json=reply("itunes-search.json"))
    respx.get(CAA_FRONT).respond(206, content=jpeg(1500, 1500))
    respx.get(ITUNES).respond(206, content=jpeg(600, 600))
    respx.get(ITUNES_2).respond(206, content=jpeg(400, 400))
    s = settings("coverartarchive", "itunes", min_size=500, target_size=1000)
    async with httpx.AsyncClient() as client:
        out = await search(Q, s, providers(), client)
    ranked = {c.image_url: c for c in out.ranking.ranked}
    assert ranked[CAA_FRONT].size_score == 1.0
    assert ranked[ITUNES].size_score == 0.6
    assert [c.image_url for c in out.ranking.hidden] == [ITUNES_2]
    assert out.ranking.hidden[0].filtered == "small"
    assert out.ranking.dropped == {"itunes": {"small": 1}}


# -- COVER-SIZES-4: a failed probe changes nothing ---------------------------------------


@respx.mock
async def test_COVER_SIZES_4_probe_failures_keep_unknown_size() -> None:
    respx.get(f"https://coverartarchive.org/release/{MBID}").respond(json=reply("caa-release.json"))
    respx.get("https://itunes.apple.com/search").respond(json=reply("itunes-search.json"))
    respx.get(CAA_FRONT).respond(500)
    respx.get(ITUNES).mock(side_effect=httpx.ReadTimeout("slow"))
    respx.get(ITUNES_2).respond(206, content=b"<html>not an image</html>")
    s = settings("coverartarchive", "itunes")
    async with httpx.AsyncClient() as client:
        out = await search(Q, s, providers(), client)
    assert {st.name: st.state for st in out.statuses} == {
        "coverartarchive": "done",
        "itunes": "done",
    }
    assert set(sizes(out).values()) == {(None, None)}
    assert all(c.size_score == s.unknown_size_score for c in out.ranking.ranked)
    assert len(out.ranking.ranked) == 3

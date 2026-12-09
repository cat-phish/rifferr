"""Review flows through the API and a real worker with a temporary beets library."""

from __future__ import annotations

import pytest

from rifferr.core.notify import Notification, SendResult
from rifferr.core.profile import Secret
from rifferr.profile_store import PROFILE_FILE, config_root, profile_dir
from tests.api.conftest import real_api, stream
from tests.backends.beets.conftest import BeetsEnv, seed
from tests.conftest import until, wf


class RecordingNotifier:
    def __init__(self) -> None:
        self.sent: list[Notification] = []

    async def send(self, target: str, urls: Secret, n: Notification) -> SendResult:
        self.sent.append(n)
        return SendResult(target=target, ok=True)


async def test_LIBRARY_PRUNE_3_NOTIFY_9_real_review_sends_notification_and_sse(
    beets_env: BeetsEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = beets_env.backend()
    seed(backend, [{"album": "Gone", "albumartist": "Band", "items": [{"title": "Song"}]}])
    notifier = RecordingNotifier()
    monkeypatch.setenv("RIFFERR_TEST_PRUNE_NOTIFY", "ntfy://example.test/music")
    async with real_api(beets_env.root, beets_env.beetsdir, notifier=notifier) as api:
        profile = profile_dir(config_root(), "main") / PROFILE_FILE
        profile.write_text(
            profile.read_text().replace(
                "secrets: {}",
                """secrets: {phone_url: "env:RIFFERR_TEST_PRUNE_NOTIFY"}
notify:
  base_url: https://rifferr.test
  targets: {phone: phone_url}
  rules:
    - on: [review.needed]
""",
            )
        )
        api.add_workflow("prune", wf("{id: prune, uses: library.prune}"))
        async with stream(api, "/api/events") as next_event:
            run_id = await api.start("prune")
            requested = (await next_event("prune.requested"))[-1]["data"]
            assert requested["run_id"] == run_id

            response = await api.client.get("/api/review")
            assert response.status_code == 200, response.text
            (card,) = response.json()
            assert (card["kind"], card["run_id"]) == ("prune", run_id)
            assert card["prune_decision"]["albums"][0]["label"] == "Band - Gone"

            await until(lambda: notifier.sent)
            (notice,) = notifier.sent
            assert "library entries to drop" in notice.body
            assert notice.url == f"https://rifferr.test/review?item={card['id']}"

            response = await api.client.post(
                f"/api/prunes/{card['id']}/decision", json={"decision": "accept"}
            )
            assert response.status_code == 202, response.text
            resolved = (await next_event("prune.resolved"))[-1]["data"]
            assert resolved["run_id"] == run_id
            assert resolved["data"]["decision_id"] == card["id"]
            assert resolved["data"]["result"]["removed"] == 1
        assert (await api.wait_finished(run_id))["state"] == "succeeded"
        response = await api.client.get("/api/profiles/main/library")
        assert response.status_code == 200, response.text
        assert response.json()["albums"] == []


async def test_ARTIST_VARIANTS_10_real_import_offers_library_spelling(beets_env: BeetsEnv) -> None:
    (beets_env.beetsdir / "artist-variants.yaml").write_text('equivalent: [[" & ", " and "]]\n')
    backend = beets_env.backend("rifferr: {artist_variants: artist-variants.yaml}\n")
    old, new = "Tom & the Band", "Tom and the Band"
    seed(
        backend,
        [{"album": "Earlier", "albumartist": old, "items": [{"title": "Song", "artist": old}]}],
    )
    album = beets_env.inbox_album()
    source = wf(
        f"{{id: import, uses: beets.import, with: {{path: '{album}', mode: quiet, "
        f"set: {{albumartist: '{new}', artist: '{new}'}}}}}}",
        "{id: variants, uses: tags.choose, with: "
        "{options_from_variants: albumartist, move_with: move}}",
        "{id: move, uses: library.move, apply: auto}",
    )
    async with real_api(beets_env.root, beets_env.beetsdir) as api:
        api.add_workflow("variants", source)
        async with stream(api, "/api/events") as next_event:
            run_id = await api.start("variants")
            requested = (await next_event("choice.requested"))[-1]["data"]
            assert requested["run_id"] == run_id
        response = await api.client.get("/api/review")
        assert response.status_code == 200, response.text
        (card,) = response.json()
        assert (card["kind"], card["run_id"]) == ("choice", run_id)
        assert [o["label"] for o in card["choice_review"]["options"]] == [
            f"Use {old}",
            f"Keep {new}, rename 1 album(s)",
            "Different artists",
        ]

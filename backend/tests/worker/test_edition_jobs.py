"""F-EDITION-COMPARE in the worker: compare again, the AI, and renames after Keep both
(EDITION-COMPARE-7, -8, -9, -11)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from rifferr.ai.base import AIError
from rifferr.ai.tasks.edition_compare import EditionCompareTask
from rifferr.ai.testing import FakeAIProvider
from rifferr.appdb import AppChangeSets
from rifferr.worker import ai as worker_ai
from tests.worker.conftest import wf
from tests.worker.test_gates import RUN, serving
from tests.worker.test_imports import AFTER, ImportHarness, import_step, with_edition_rules

PROFILE_AI = (
    "\nai:\n  editions: {mode: %s}\n  providers:\n    - {name: fake, type: fake, model: m1}\n"
)
DUP_STEP = wf(import_step(options="{duplicate_action: ask}"), AFTER)


class Harness(ImportHarness):
    fake: FakeAIProvider

    async def duplicate(self, folder_name: str = "D [Vinyl]", album: str = "D") -> None:
        self.backend.add_album({"album": album, "albumartist": "Old", "items": [{"title": "d"}]})
        folder = self.inbox / folder_name
        folder.mkdir()
        dup = {"album": "D", "_duplicate": True, "_folder": str(folder), "items": [{"title": "d"}]}
        await self.waiting_import(DUP_STEP, dup)

    async def compare(self, source: str) -> None:
        job = await self.supervisor.compare_import(self.decision().id, source)
        assert await self.job_done(job) == "succeeded"

    def proposed(self) -> list[tuple[str, Any, Any]]:
        out: list[tuple[str, Any, Any]] = []
        for stored in AppChangeSets(self.db).for_run(RUN):
            if stored.state != "proposed":
                continue
            for t in stored.changeset.targets:
                out += [(t.target.id, c.old, c.new) for c in t.changes if c.field == "album"]
        return out


def make(mode: str | None) -> Any:
    @pytest.fixture
    async def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Harness]:
        fake = FakeAIProvider()
        monkeypatch.setattr(worker_ai, "load_providers", lambda: ({"fake": fake}, []))
        monkeypatch.setattr(
            worker_ai, "load_tasks", lambda: ({"edition.compare": EditionCompareTask()}, [])
        )
        harness = Harness(tmp_path)
        harness.fake = fake
        with_edition_rules(harness, None)
        if mode is not None:
            path = harness.worker.profile.root / "profile.yaml"
            path.write_text(path.read_text() + PROFILE_AI % mode)
        async with serving(harness):
            yield harness
        harness.db.close()

    return fixture


h = make("off")
unsure = make("unsure")
no_ai = make(None)


def answer(label: str | None, copy: str = "new") -> dict[str, Any]:
    return {"copies": [{"copy": copy, "label": label, "confidence": 0.8, "reason": "notes"}]}


async def test_EDITION_COMPARE_7_ask_ai_adds_an_answer_next_to_the_rules(h: Harness) -> None:
    await h.duplicate("D [24-96]")  # nothing the rules see
    assert h.decision().edition.reason == "no signal tells the copies apart"  # type: ignore[union-attr]
    h.fake.script(answer("vinyl"))
    await h.compare("ai")
    edition = h.decision().edition
    assert edition is not None
    assert edition.copies[0].label is None  # the rules verdict is kept
    assert edition.ai is not None
    assert [(a.copy_id, a.label, a.suffix) for a in edition.ai] == [("new", "Vinyl", " (Vinyl)")]
    assert edition.ai_request is not None
    assert edition.ai_request.task == "edition.compare"
    assert "D [24-96]" in h.fake.requests[0].user
    await h.compare("rules")  # comparing again by the rules keeps the AI answer
    assert h.decision().edition.ai is not None  # type: ignore[union-attr]


async def test_EDITION_COMPARE_9_ai_failure_is_a_note(h: Harness) -> None:
    await h.duplicate()
    h.fake.script(AIError("boom", retryable=False))
    await h.compare("ai")
    edition = h.decision().edition
    assert edition is not None
    assert edition.ai_error
    assert h.decision().state == "pending"


async def test_EDITION_COMPARE_9_no_ai_configured_is_a_note(no_ai: Harness) -> None:
    await no_ai.duplicate()
    assert no_ai.decision().edition.ai_available is False  # type: ignore[union-attr]
    await no_ai.compare("ai")
    assert no_ai.decision().edition.ai_error == "no AI provider is set up"  # type: ignore[union-attr]


async def test_EDITION_COMPARE_9_unsure_asks_on_its_own(unsure: Harness) -> None:
    unsure.fake.script(answer("Deluxe Edition"))
    await unsure.duplicate("D [24-96]")

    def ai_labels() -> list[str | None]:
        edition = unsure.decision().edition
        return [a.label for a in (edition.ai or [])] if edition is not None else []

    await unsure.until(lambda: ai_labels() != [])
    assert ai_labels() == ["Deluxe Edition"]


async def test_EDITION_COMPARE_9_unsure_leaves_a_sure_verdict_alone(unsure: Harness) -> None:
    await unsure.duplicate("D [Vinyl]")
    assert unsure.decision().edition.ai_available  # type: ignore[union-attr]
    assert unsure.decision().edition.sure  # type: ignore[union-attr]
    assert unsure.fake.requests == []


async def test_EDITION_COMPARE_7_only_pending_duplicates(h: Harness) -> None:
    await h.waiting_import()
    with pytest.raises(ValueError, match="isn't about a duplicate"):
        await h.supervisor.compare_import(h.decision().id, "rules")


async def test_EDITION_COMPARE_11_keep_both_proposes_renames_for_review(h: Harness) -> None:
    await h.duplicate()
    old = h.decision().duplicates[0].id
    job = await h.supervisor.decide_import(
        h.decision().id, "keep", by="ui", suffixes={"new": " (Vinyl)", old: " (CD)"}
    )
    assert await h.job_done(job) == "succeeded"
    renames = sorted(h.proposed(), key=lambda r: r[2])
    assert [(o, n) for _, o, n in renames] == [("D", "D (CD)"), ("D", "D (Vinyl)")]
    assert sorted(h.album_names()) == ["D", "D"]  # nothing renamed before review


async def test_EDITION_COMPARE_11_suffix_already_there_or_blank_is_not_proposed(
    h: Harness,
) -> None:
    await h.duplicate()
    old = h.decision().duplicates[0].id
    h.backend._albums[0].fields["album"] = "D (CD)"  # pyright: ignore[reportPrivateUsage]
    job = await h.supervisor.decide_import(
        h.decision().id, "keep", by="ui", suffixes={"new": " ", old: " (CD)"}
    )
    assert await h.job_done(job) == "succeeded"
    assert h.proposed() == []


async def test_EDITION_COMPARE_11_suffixes_only_with_keep_and_known_copies(h: Harness) -> None:
    await h.duplicate()
    with pytest.raises(ValueError, match="only with action 'keep'"):
        await h.supervisor.decide_import(h.decision().id, "skip", suffixes={"new": " (X)"})
    with pytest.raises(ValueError, match="not a copy of this decision"):
        await h.supervisor.decide_import(h.decision().id, "keep", suffixes={"999": " (X)"})

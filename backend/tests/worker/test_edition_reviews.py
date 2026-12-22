"""F-EDITION-RENAMES in the worker: a run-scoped Edition review holds one lane, and its
decision journals the run album's new title and keeps the library copies' new titles as
pending renames (EDITION-RENAMES-2, -3, -5, -6)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from rifferr.ai.tasks.edition_compare import EditionCompareTask
from rifferr.ai.testing import FakeAIProvider
from rifferr.appdb import AppChangeSets, AppDB, AppLanes
from rifferr.appdb_editions import AppEditionReviews
from rifferr.backends.base import RUN_MARKER
from rifferr.core.edition_reviews import EditionDecision, EditionRename, EditionReview
from rifferr.core.selection import Selection
from rifferr.engine import StepTypeRegistry
from rifferr.profile_store import config_root, load_profile
from rifferr.steps.library_editions import LibraryEditionsStep
from rifferr.steps.library_move import LibraryMoveStep
from rifferr.steps.review import ReviewStep
from rifferr.worker import ai as worker_ai
from rifferr.worker import review_jobs
from rifferr.worker.process import Worker
from tests.conftest import wf
from tests.engine.steps import ALL
from tests.worker.test_edition_jobs import PROFILE_AI
from tests.worker.test_gates import RUN, Harness, serving
from tests.worker.test_imports import with_edition_rules

EDITIONS = wf(
    "{id: editions, uses: library.editions, with: {scope: run, move_with: final}}",
    "{id: after, uses: test.echo, with: {message: 'after editions'}}",
    "{id: final, uses: library.move, with: {directory: /music}}",
)


class EditionHarness(Harness):
    fake: FakeAIProvider

    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        steps = [*ALL, ReviewStep(), LibraryEditionsStep(), LibraryMoveStep()]
        self.worker = Worker(
            load_profile(config_root(), "main"),
            self.db,
            StepTypeRegistry(steps),
            self.backend,
            self._send,
        )
        self.reviews = AppEditionReviews(self.db)

    def copy(self, title: str, *, run: bool = False) -> str:
        fields: dict[str, Any] = {"albumartist": "GBH", "album": title, "items": [{"title": "t"}]}
        return self.backend.add_album(fields | ({RUN_MARKER: RUN} if run else {})).id

    async def waiting_review(self) -> EditionReview:
        self.submit(EDITIONS)
        await self.until(lambda: self.state() == "waiting_review")
        (review,) = self.reviews.pending(run_id=RUN)
        return review

    async def decide(
        self, decision: EditionDecision, suffixes: dict[str, str] | None = None
    ) -> str:
        job_id = await review_jobs.decide_edition(
            self.supervisor, self.review().id, decision, suffixes, by="ui"
        )
        return await self.job_done(job_id)

    async def job_done(self, job_id: str) -> str:
        await self.until(
            lambda: (j := self.db.job(job_id)) is not None and j.state in ("succeeded", "failed")
        )
        job = self.db.job(job_id)
        assert job is not None
        return job.state

    def review(self) -> EditionReview:
        (review,) = [r for r in self.reviews.pending(run_id=RUN)] or [
            r for r in self._all() if r.run_id == RUN
        ]
        return review

    def _all(self) -> list[EditionReview]:
        rows = self.db._conn.execute("SELECT id FROM edition_reviews").fetchall()  # pyright: ignore[reportPrivateUsage]
        return [r for row in rows if (r := self.reviews.get(row["id"])) is not None]

    def title(self, album_id: str) -> Any:
        (album,) = self.backend.query(Selection(ids=(album_id,), scope="album"))
        return album.fields.get("album")


@pytest.fixture
async def h(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[EditionHarness]:
    fake = FakeAIProvider()
    monkeypatch.setattr(worker_ai, "load_providers", lambda: ({"fake": fake}, []))
    monkeypatch.setattr(
        worker_ai, "load_tasks", lambda: ({"edition.compare": EditionCompareTask()}, [])
    )
    harness = EditionHarness(tmp_path)
    harness.fake = fake
    with_edition_rules(harness, None)  # type: ignore[arg-type]
    path = harness.worker.profile.root / "profile.yaml"
    path.write_text(path.read_text() + PROFILE_AI % "off")
    async with serving(harness):
        yield harness
    harness.db.close()


async def test_EDITION_RENAMES_2_review_holds_only_its_lane_and_survives_restart(
    h: EditionHarness,
) -> None:
    new = h.copy("Grace", run=True)
    alone = h.copy("City Baby", run=True)
    h.copy("Grace")
    review = await h.waiting_review()
    assert review.album_id == new
    assert "edition.requested" in h.types()
    lanes = AppLanes(h.db).load(RUN)
    assert [(x.kind, x.ref) for x in lanes[new].holds] == [("edition", review.id)]
    assert lanes[alone].steps.get("after") == "succeeded"  # the other lane went on
    other = AppDB(h.tmp_path / "app.db")  # a restarted server reads the same review and hold
    assert AppEditionReviews(other).get(review.id) == review
    assert [x.kind for x in AppLanes(other).load(RUN)[new].holds] == ["edition"]
    other.close()


async def test_EDITION_RENAMES_5_apply_journals_the_title_and_keeps_library_renames(
    h: EditionHarness,
) -> None:
    new = h.copy("Grace", run=True)
    old = h.copy("Grace")
    await h.waiting_review()
    assert await h.decide("apply", {new: " (Legacy)", old: " (1994)"}) == "succeeded"
    assert h.title(new) == "Grace (Legacy)"
    assert h.title(old) == "Grace"  # waits for the named move (EDITION-RENAMES-6)
    review = h.review()
    assert (review.state, review.decided_by) == ("applied", "ui")
    assert review.renames == [
        EditionRename(album_id=old, label="GBH - Grace", old="Grace", new="Grace (1994)",
                      move_step_id="final")
    ]  # fmt: skip
    stored = AppChangeSets(h.db).get(review.changeset_id or "")
    assert stored is not None
    assert stored.state == "applied"
    assert stored.changeset.source.name == "library.editions"
    assert "edition.resolved" in h.types()
    await h.until(lambda: AppLanes(h.db).load(RUN)[new].steps.get("after") == "succeeded")
    found = h.reviews.with_pending_renames("main", album_id=new, move_step_id="final")
    assert [r.id for r in found] == [review.id]


async def test_EDITION_RENAMES_5_blank_suffix_and_no_double_suffix(h: EditionHarness) -> None:
    new = h.copy("Grace (Legacy)", run=True)
    old = h.copy("Grace (Legacy)")
    await h.waiting_review()
    assert await h.decide("apply", {new: " (Legacy)", old: "  "}) == "succeeded"
    review = h.review()
    assert (review.changeset_id, review.renames) == (None, [])
    assert (h.title(new), h.title(old)) == ("Grace (Legacy)", "Grace (Legacy)")


async def test_EDITION_RENAMES_5_keep_names_and_fail_album(h: EditionHarness) -> None:
    new = h.copy("Grace", run=True)
    h.copy("Grace")
    await h.waiting_review()
    assert await h.decide("keep") == "succeeded"
    assert (h.review().state, h.review().renames, h.title(new)) == ("kept", [], "Grace")
    await h.until(lambda: AppLanes(h.db).load(RUN)[new].steps.get("after") == "succeeded")


async def test_EDITION_RENAMES_5_fail_album_fails_the_lane(h: EditionHarness) -> None:
    new = h.copy("Grace", run=True)
    h.copy("Grace")
    await h.waiting_review()
    assert await h.decide("fail") == "succeeded"
    assert h.review().state == "failed"
    assert AppLanes(h.db).load(RUN)[new].state == "failed"


async def test_EDITION_RENAMES_5_a_changed_title_is_refused_and_stays_pending(
    h: EditionHarness,
) -> None:
    new = h.copy("Grace", run=True)
    old = h.copy("Grace")
    await h.waiting_review()
    moved_on = next(a for a in h.backend._albums if a.id == old)  # pyright: ignore[reportPrivateUsage]
    moved_on.fields["album"] = "Grace (Remaster)"  # changed by hand meanwhile
    assert await h.decide("apply", {new: " (Legacy)", old: " (1994)"}) == "failed"
    review = h.review()
    assert (review.state, review.renames, h.title(new)) == ("pending", [], "Grace")
    assert await h.decide("keep") == "succeeded"  # the claim was let go


async def test_EDITION_RENAMES_3_ask_ai_prefills_and_keeps_provenance(h: EditionHarness) -> None:
    h.copy("Grace", run=True)
    old = h.copy("Grace")
    review = await h.waiting_review()
    h.fake.script({"copies": [{"copy": old, "label": "1994", "confidence": 0.9, "reason": "CD"}]})
    job = await review_jobs.compare_edition(h.supervisor, review.id, "ai")
    assert await h.job_done(job) == "succeeded"
    fresh = h.review()
    assert fresh.suffixes[old] == " (1994)"
    assert fresh.verdict.ai_request is not None
    assert fresh.verdict.ai_available
    again = await review_jobs.compare_edition(h.supervisor, review.id, "rules")
    assert await h.job_done(again) == "succeeded"
    assert h.review().verdict.ai is not None  # Compare again keeps the AI's answer


async def test_EDITION_RENAMES_6_cancelling_the_run_drops_pending_renames(
    h: EditionHarness,
) -> None:
    new = h.copy("Grace", run=True)
    old = h.copy("Grace")
    await h.waiting_review()
    assert await h.decide("apply", {old: " (1994)"}) == "succeeded"
    await h.until(lambda: h.state() in ("waiting_review", "succeeded", "failed"))
    from rifferr.worker.gates import cancel_pending_items

    cancel_pending_items(h.db, RUN)
    assert [r.state for r in h.review().renames] == ["dropped"]
    assert h.reviews.with_pending_renames("main", album_id=new) == []
    assert h.title(old) == "Grace"


async def test_EDITION_RENAMES_6_reopening_at_the_review_drops_its_renames(
    h: EditionHarness,
) -> None:
    new = h.copy("Grace", run=True)
    old = h.copy("Grace")
    first = await h.waiting_review()
    assert await h.decide("apply", {new: " (Legacy)", old: " (1994)"}) == "succeeded"
    await h.until(lambda: AppLanes(h.db).load(RUN)[new].steps.get("final") is not None)
    await h.until(lambda: h.state() == "waiting_review")
    await h.supervisor.reopen(RUN, new, "editions", ["editions", "after", "final"], by="ui")
    await h.until(lambda: len(h.reviews.pending(run_id=RUN)) == 1)
    dropped = h.reviews.get(first.id)
    assert dropped is not None
    assert [r.state for r in dropped.renames] == ["dropped"]
    assert h.title(new) == "Grace"  # the journaled title change was undone
    assert h.title(old) == "Grace"

"""Keep both feeds a later run-scoped Edition review (F-EDITION-RENAMES EDITION-RENAMES-4).

When the run's stored workflow has a ``library.editions`` step with ``scope: run`` after the
import, Keep both saves its suffixes with the imported album instead of proposing renames,
and the album's Edition review starts from them. Without such a step, Keep both proposes
renames for review as before (EDITION-COMPARE-11).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from rifferr.ai.tasks.edition_compare import EditionCompareTask
from rifferr.ai.testing import FakeAIProvider
from rifferr.appdb import AppDB, AppImportDecisions
from rifferr.appdb_editions import AppEditionReviews
from rifferr.core.edition_reviews import EditionReview, prefill
from rifferr.engine import StepTypeRegistry
from rifferr.profile_store import config_root, load_profile
from rifferr.steps.beets_import import BeetsImportStep
from rifferr.steps.library_editions import LibraryEditionsStep
from rifferr.steps.library_move import LibraryMoveStep
from rifferr.steps.review import ReviewStep
from rifferr.worker import ai as worker_ai
from rifferr.worker import review_jobs
from rifferr.worker.process import Worker
from tests.conftest import wf
from tests.engine.steps import ALL
from tests.worker.test_edition_jobs import PROFILE_AI, Harness
from tests.worker.test_gates import RUN, serving
from tests.worker.test_imports import AFTER, import_step, with_edition_rules

IMPORT = import_step(options="{duplicate_action: ask}")
RUN_EDITIONS = "{id: editions, uses: library.editions, with: {scope: run, move_with: final}}"
FINAL = "{id: final, uses: library.move, with: {directory: /music}}"
FLOW = wf(IMPORT, RUN_EDITIONS, FINAL)


class KeepHarness(Harness):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        steps = [
            *ALL,
            ReviewStep(),
            BeetsImportStep(),
            LibraryEditionsStep(),
            LibraryMoveStep(),
        ]
        self.worker = Worker(
            load_profile(config_root(), "main"),
            self.db,
            StepTypeRegistry(steps),
            self.backend,
            self._send,
        )

    async def kept(self, source: str, suffixes: dict[str, str] | None) -> tuple[str, str]:
        """Import a second copy of "Old - D" with ``source``, press Keep both with
        ``suffixes`` (``old`` stands for the library copy's id). Returns (new, old) ids."""
        old = self.backend.add_album(
            {"album": "D", "albumartist": "Old", "items": [{"title": "d"}]}
        )
        folder = self.inbox / "D [Vinyl]"
        folder.mkdir()
        dup = {
            "album": "D",
            "albumartist": "Old",
            "_duplicate": True,
            "_folder": str(folder),
            "items": [{"title": "d"}],
        }
        await self.waiting_import(source, dup)
        given = (
            None
            if suffixes is None
            else {old.id if k == "old" else k: v for k, v in suffixes.items()}
        )
        job = await self.supervisor.decide_import(
            self.decision().id, "keep", by="ui", suffixes=given
        )
        assert await self.job_done(job) == "succeeded"
        new = self.decision().album_id
        assert new is not None
        return new, old.id

    async def edition_review(self) -> EditionReview:
        reviews = AppEditionReviews(self.db)
        await self.until(lambda: reviews.pending(run_id=RUN) != [])
        (review,) = reviews.pending(run_id=RUN)
        return review


@pytest.fixture
async def h(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[KeepHarness]:
    fake = FakeAIProvider()
    monkeypatch.setattr(worker_ai, "load_providers", lambda: ({"fake": fake}, []))
    monkeypatch.setattr(
        worker_ai, "load_tasks", lambda: ({"edition.compare": EditionCompareTask()}, [])
    )
    harness = KeepHarness(tmp_path)
    harness.fake = fake
    with_edition_rules(harness, None)
    path = harness.worker.profile.root / "profile.yaml"
    path.write_text(path.read_text() + PROFILE_AI % "off")
    async with serving(harness):
        yield harness
    harness.db.close()


async def test_EDITION_RENAMES_4_keep_both_saves_suffixes_for_the_later_review(
    h: KeepHarness,
) -> None:
    new, old = await h.kept(FLOW, {"new": " (LP)", "old": " (CD)"})
    assert h.decision().suffixes == {new: " (LP)", old: " (CD)"}  # "new" is now the album
    assert h.proposed() == []  # no separate rename proposals
    review = await h.edition_review()
    assert review.album_id == new
    assert review.suffixes == {new: " (LP)", old: " (CD)"}
    assert review.kept == {new: " (LP)", old: " (CD)"}
    assert sorted(h.album_names()) == ["D", "D"]  # nothing renamed before the review
    other = AppDB(h.tmp_path / "app.db")  # a restarted server reads the saved suffixes
    assert AppImportDecisions(other).get(h.decision().id).suffixes == review.kept  # type: ignore[union-attr]
    other.close()


async def test_EDITION_RENAMES_4_empty_saved_suffix_wins_over_the_prefill(h: KeepHarness) -> None:
    new, old = await h.kept(FLOW, {"new": ""})
    review = await h.edition_review()
    assert prefill(review.verdict)[new] != ""  # the rules would suggest one
    assert review.suffixes[new] == ""
    assert review.suffixes[old] == prefill(review.verdict)[old]  # an unsaved copy keeps it


async def test_EDITION_RENAMES_4_an_untouched_suggestion_is_not_saved(h: KeepHarness) -> None:
    # The card suggested " (Vinyl)" for the new folder; Keep both sends it back unchanged.
    new, old = await h.kept(FLOW, {"new": " (Vinyl)", "old": " (CD)"})
    assert h.decision().suffixes == {old: " (CD)"}  # only the box the person typed in
    review = await h.edition_review()
    assert review.kept == {old: " (CD)"}
    assert review.suffixes[new] == prefill(review.verdict)[new]  # the review's verdict fills it


async def test_EDITION_RENAMES_4_no_suffixes_leaves_the_prefill(h: KeepHarness) -> None:
    await h.kept(FLOW, None)
    assert h.decision().suffixes is None
    review = await h.edition_review()
    assert review.kept == {}
    assert review.suffixes == prefill(review.verdict)


async def test_EDITION_RENAMES_4_compare_again_keeps_saved_suffixes(h: KeepHarness) -> None:
    new, old = await h.kept(FLOW, {"new": ""})
    review = await h.edition_review()
    job = await review_jobs.compare_edition(h.supervisor, review.id, "rules")
    assert await h.job_done(job) == "succeeded"
    fresh = AppEditionReviews(h.db).get(review.id)
    assert fresh is not None
    assert fresh.suffixes[new] == ""
    assert fresh.suffixes[old] == prefill(fresh.verdict)[old]


async def test_EDITION_RENAMES_4_uses_the_runs_stored_workflow(h: KeepHarness) -> None:
    # The import waits; meanwhile the workflow file changes. The run keeps its own copy.
    workflows = h.worker.profile.root / "workflows"
    workflows.mkdir(parents=True, exist_ok=True)
    (workflows / "t.yaml").write_text(wf(IMPORT, AFTER))
    new, _ = await h.kept(FLOW, {"new": " (LP)"})
    assert h.proposed() == []
    assert (await h.edition_review()).suffixes[new] == " (LP)"


# A library-scope step can't follow an import in one workflow (validation refuses it).
@pytest.mark.parametrize(
    "source",
    [
        wf(IMPORT, AFTER),  # no editions step
        wf(RUN_EDITIONS, IMPORT, FINAL),  # run scope, but before the import
    ],
)
async def test_EDITION_RENAMES_4_without_a_later_run_review_keep_both_proposes(
    h: KeepHarness, source: str
) -> None:
    await h.kept(source, {"new": " (Vinyl)", "old": ""})
    assert h.decision().suffixes is None
    assert ("D", "D (Vinyl)") in [(o, n) for _, o, n in h.proposed()]

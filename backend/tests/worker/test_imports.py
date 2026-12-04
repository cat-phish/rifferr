"""F-IMPORT-UI in the worker and supervisor: decisions, lookups, timeouts, cancel."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from rifferr.appdb import AppImportDecisions, AppLanes, ImportResolvedError
from rifferr.core.imports import ImportDecision
from rifferr.core.selection import Selection
from rifferr.engine import StepTypeRegistry
from rifferr.profile_store import config_root, load_profile
from rifferr.steps.beets_import import BeetsImportStep
from rifferr.steps.review import ReviewStep
from rifferr.worker.process import Worker
from rifferr.worker.protocol import WorkerCommand
from tests.engine.steps import ALL
from tests.worker.conftest import wf
from tests.worker.test_gates import RUN, Harness, serving

AFTER = "{id: after, uses: test.per-album}"


def import_step(**params: str) -> str:
    extra = "".join(f", {k}: {v}" for k, v in params.items())
    return f"{{id: import, uses: beets.import, with: {{path: /inbox{extra}}}}}"


IMPORT_AFTER = wf(import_step(), AFTER)

STRONG = {"album": "A", "albumartist": "Artist", "items": [{"title": "a1"}]}
WEAK = {
    "album": "b-folder",
    "_rec": "weak",
    "_candidates": [
        {"id": "MusicBrainz:b1", "distance": 0.31, "fields": {"album": "B", "albumartist": "X"}},
        {"id": "MusicBrainz:b2", "distance": 0.45, "fields": {"album": "B2", "albumartist": "X"}},
    ],
    "items": [{"title": "b1"}],
}


class ImportHarness(Harness):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        self.worker = Worker(
            load_profile(config_root(), "main"),
            self.db,
            StepTypeRegistry([*ALL, ReviewStep(), BeetsImportStep()]),
            self.backend,
            self._send,
        )
        self.imports = AppImportDecisions(self.db)
        self.inbox = tmp_path / "inbox"
        self.inbox.mkdir()

    async def waiting_import(self, source: str = IMPORT_AFTER, *albums: dict[str, Any]) -> None:
        self.backend.add_import_fixture(self.inbox, list(albums) or [STRONG, WEAK])
        self.submit(source.replace("/inbox", str(self.inbox)))
        await self.until(lambda: self.state() == "waiting_review")

    def decision(self) -> ImportDecision:
        (decision,) = self.imports.for_run(RUN)
        return decision

    def lanes(self) -> dict[str, tuple[str, str]]:
        return {k: (lane.label, lane.state) for k, lane in AppLanes(self.db).load(RUN).items()}

    async def job_done(self, job_id: str) -> str:
        await self.until(
            lambda: (j := self.db.job(job_id)) is not None and j.state in ("succeeded", "failed")
        )
        job = self.db.job(job_id)
        assert job is not None
        return job.state

    def album_names(self) -> list[str]:
        return sorted(str(a.fields.get("album")) for a in self.backend.query(Selection()))


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[ImportHarness]:
    harness = ImportHarness(tmp_path)
    async with serving(harness):
        yield harness
    harness.db.close()


async def test_IMPORT_UI_5_weak_album_waits_in_a_pending_lane(h: ImportHarness) -> None:
    await h.waiting_import()
    decision = h.decision()
    assert decision.state == "pending"
    assert decision.path == f"{h.inbox}/b-folder"
    assert [c.id for c in decision.candidates] == ["MusicBrainz:b1", "MusicBrainz:b2"]
    lanes = h.lanes()
    assert lanes[decision.lane_key] == ("b-folder", "waiting")
    assert ("Artist - A", "done") in lanes.values()  # the strong album went on
    assert "processed A" in h.logs()


async def test_IMPORT_UI_6_import_requested_event(h: ImportHarness) -> None:
    await h.waiting_import()
    (event,) = h.events("import.requested")
    assert event.step_id == "import"
    assert event.data["decision_id"] == h.decision().id
    assert event.data["path"] == f"{h.inbox}/b-folder"
    assert event.data["kind"] == "match"


async def test_IMPORT_UI_12_candidate_imports_and_the_lane_goes_on(h: ImportHarness) -> None:
    await h.waiting_import()
    decision = h.decision()
    job = await h.supervisor.decide_import(
        decision.id, "candidate", candidate_id="MusicBrainz:b1", by="ui", note="looks right"
    )
    assert await h.job_done(job) == "succeeded"
    await h.until(lambda: h.state() == "succeeded")
    done = h.decision()
    assert done.state == "applied"
    assert (done.decided_by, done.note, done.action) == ("ui", "looks right", "candidate")
    assert done.album_id is not None
    assert done.decided_at is not None
    (resolved,) = h.events("import.resolved")
    assert resolved.data == {
        "decision_id": decision.id,
        "action": "candidate",
        "album_id": done.album_id,
    }
    lanes = h.lanes()
    assert decision.lane_key not in lanes
    assert lanes[done.album_id] == ("X - B", "done")  # renamed (LANES-14), then finished
    assert "processed B" in h.logs()
    assert h.album_names() == ["A", "B"]


async def test_IMPORT_UI_11_asis_imports_with_current_tags(h: ImportHarness) -> None:
    await h.waiting_import()
    job = await h.supervisor.decide_import(h.decision().id, "asis", by="ui")
    assert await h.job_done(job) == "succeeded"
    await h.until(lambda: h.state() == "succeeded")
    assert h.album_names() == ["A", "b-folder"]
    assert h.decision().state == "applied"


async def test_IMPORT_UI_17_skip_ends_the_lane_skipped(h: ImportHarness) -> None:
    await h.waiting_import()
    decision = h.decision()
    job = await h.supervisor.decide_import(decision.id, "skip", by="ui")
    assert await h.job_done(job) == "succeeded"
    await h.until(lambda: h.state() == "succeeded")
    assert h.decision().state == "skipped"
    assert h.lanes()[decision.lane_key] == ("b-folder", "skipped")
    assert h.album_names() == ["A"]
    assert h.events("run.finished")[-1].data == {"status": "succeeded"}


async def test_IMPORT_UI_17_all_lanes_skipped_ends_succeeded(h: ImportHarness) -> None:
    await h.waiting_import(IMPORT_AFTER, WEAK)
    job = await h.supervisor.decide_import(h.decision().id, "skip", by="ui")
    assert await h.job_done(job) == "succeeded"
    await h.until(lambda: h.state() == "succeeded")
    assert [state for _, state in h.lanes().values()] == ["skipped"]


async def test_IMPORT_UI_8_decided_once(h: ImportHarness) -> None:
    await h.waiting_import()
    decision = h.decision()
    job = await h.supervisor.decide_import(decision.id, "skip", by="ui")
    await h.job_done(job)
    with pytest.raises(ImportResolvedError):
        await h.supervisor.decide_import(decision.id, "asis", by="ui")


async def test_IMPORT_UI_8_rejects_bad_answers(h: ImportHarness) -> None:
    await h.waiting_import()
    decision = h.decision()
    with pytest.raises(KeyError):
        await h.supervisor.decide_import("nope", "skip")
    with pytest.raises(ValueError, match="isn't one of"):
        await h.supervisor.decide_import(decision.id, "candidate", candidate_id="MusicBrainz:zz")
    with pytest.raises(ValueError, match="choose a candidate_id"):
        await h.supervisor.decide_import(decision.id, "candidate")
    with pytest.raises(ValueError, match="doesn't answer a match"):
        await h.supervisor.decide_import(decision.id, "merge")
    assert h.decision().state == "pending"


async def test_IMPORT_UI_11_changed_folder_stays_pending(h: ImportHarness) -> None:
    await h.waiting_import()
    decision = h.decision()
    h.backend.change_folder(decision.path)
    job = await h.supervisor.decide_import(
        decision.id, "candidate", candidate_id="MusicBrainz:b1", by="ui"
    )
    assert await h.job_done(job) == "failed"
    after = h.decision()
    assert after.state == "pending"
    assert after.error == "the folder changed; look it up again"
    assert h.state() == "waiting_review"
    assert h.album_names() == ["A"]


async def test_IMPORT_UI_11_skip_works_after_the_folder_changed(h: ImportHarness) -> None:
    await h.waiting_import()
    decision = h.decision()
    h.backend.change_folder(decision.path)
    job = await h.supervisor.decide_import(decision.id, "skip", by="ui")
    assert await h.job_done(job) == "succeeded"
    await h.until(lambda: h.state() == "succeeded")
    assert h.decision().state == "skipped"
    assert h.lanes()[decision.lane_key] == ("b-folder", "skipped")


async def test_IMPORT_UI_19_a_newer_import_supersedes_an_older_runs_decision(
    h: ImportHarness,
) -> None:
    await h.waiting_import()
    old = h.decision()
    folder = Path(old.path)
    folder.mkdir(parents=True, exist_ok=True)
    h.backend.add_import_fixture(folder, [{"_folder": str(folder), "album": "B"}])
    newer = "01NEWERRUN0000000000000000"
    source = wf(import_step()).replace("/inbox", str(folder))
    h.db.submit("main", {"source": source, "source_name": "wf.yaml", "vars": {}}, run_id=newer)
    h.queue.put_nowait(WorkerCommand(kind="start_run", profile="main"))
    await h.until(lambda: (j := h.db.job_for_run(newer)) is not None and j.state == "succeeded")
    await h.until(lambda: h.state() == "succeeded")
    after = h.decision()
    assert after.state == "skipped"
    assert after.action == "skip"
    assert after.decided_by == "rifferr"
    assert after.note == f"superseded: run {newer} imported this folder"
    assert h.lanes()[old.lane_key] == ("b-folder", "skipped")
    assert h.events("import.resolved")[-1].data == {"decision_id": old.id, "action": "skip"}


async def test_IMPORT_UI_19_a_decided_import_supersedes_other_runs_decisions(
    h: ImportHarness,
) -> None:
    await h.waiting_import()
    old = h.decision()
    other = old.model_copy(update={"id": "01OTHERDECISION00000000000", "run_id": "01OTHERRUN"})
    h.imports.add(other)
    job = await h.supervisor.decide_import(
        old.id, "candidate", candidate_id="MusicBrainz:b1", by="ui"
    )
    assert await h.job_done(job) == "succeeded"
    stale = h.imports.get(other.id)
    assert stale is not None
    assert stale.state == "skipped"
    assert stale.note == f"superseded: run {RUN} imported this folder"
    assert h.decision().state == "applied"


async def test_IMPORT_UI_19_a_claimed_or_other_folder_decision_is_left_alone(
    h: ImportHarness,
) -> None:
    await h.waiting_import()
    old = h.decision()
    elsewhere = old.model_copy(
        update={"id": "01ELSEWHERE000000000000000", "run_id": "01OTHERRUN", "path": "/x/y"}
    )
    claimed = old.model_copy(update={"id": "01CLAIMED00000000000000000", "run_id": "01OTHERRUN"})
    h.imports.add(elsewhere)
    h.imports.add(claimed)
    h.imports.claim(claimed.id, "someone")
    job = await h.supervisor.decide_import(old.id, "asis", by="ui")
    assert await h.job_done(job) == "succeeded"
    for kept in (elsewhere, claimed):
        found = h.imports.get(kept.id)
        assert found is not None
        assert found.state == "pending"


async def test_IMPORT_UI_13_failure_logs_and_allows_a_retry(h: ImportHarness) -> None:
    await h.waiting_import()
    decision = h.decision()
    h.backend.fail_lookup = "MusicBrainz is unreachable"
    job = await h.supervisor.decide_import(
        decision.id, "candidate", candidate_id="MusicBrainz:b1", by="ui"
    )
    assert await h.job_done(job) == "failed"
    assert h.decision().error == "MusicBrainz is unreachable"
    assert any("MusicBrainz is unreachable" in line for line in h.logs())
    h.backend.fail_lookup = None
    job = await h.supervisor.decide_import(decision.id, "asis", by="ui")  # retry, another action
    assert await h.job_done(job) == "succeeded"
    await h.until(lambda: h.state() == "succeeded")
    assert h.decision().error is None


async def test_BEETS_IMPORT_19_no_metadata_source_warns_and_marks_the_decision(
    h: ImportHarness,
) -> None:
    h.backend.lookup_problem_text = "no metadata source"
    await h.waiting_import()
    assert "warning: no metadata source" in h.logs()
    assert h.decision().lookup_problem == "no metadata source"  # IMPORT-UI-20
    h.backend.lookup_problem_text = None  # the config was fixed; a lookup clears it
    job = await h.supervisor.lookup_import(h.decision().id)
    assert await h.job_done(job) == "succeeded"
    assert h.decision().lookup_problem is None


async def test_BEETS_IMPORT_20_plugins_that_failed_to_load_are_warned_about(
    h: ImportHarness,
) -> None:
    h.backend.plugin_problems_list = ["plugin `discogs` failed"]
    await h.waiting_import()
    assert "warning: plugin `discogs` failed" in h.logs()


async def test_BEETS_IMPORT_19_no_warning_with_a_metadata_source(h: ImportHarness) -> None:
    await h.waiting_import()
    assert not any(line.startswith("warning:") for line in h.logs())
    assert h.decision().lookup_problem is None


async def test_IMPORT_UI_9_lookup_by_id_adds_candidates(h: ImportHarness) -> None:
    await h.waiting_import()
    decision = h.decision()
    h.backend.add_lookup_candidate(
        {"id": "MusicBrainz:b9", "distance": 0.05, "fields": {"album": "B9", "albumartist": "Y"}}
    )
    job = await h.supervisor.lookup_import(decision.id, ids=["MusicBrainz:b9"])
    assert await h.job_done(job) == "succeeded"
    ids = [c.id for c in h.decision().candidates]
    assert ids == ["MusicBrainz:b1", "MusicBrainz:b2", "MusicBrainz:b9"]
    # Searching again finds nothing new and repeats nothing.
    job = await h.supervisor.lookup_import(decision.id, artist="Y", album="B9")
    assert await h.job_done(job) == "succeeded"
    assert [c.id for c in h.decision().candidates] == ids
    assert h.backend.lookup_calls[-1] == (f"{h.inbox}/b-folder", (), "Y", "B9")
    assert h.decision().state == "pending"
    # The added candidate can then be chosen.
    job = await h.supervisor.decide_import(decision.id, "candidate", candidate_id="MusicBrainz:b9")
    assert await h.job_done(job) == "succeeded"
    await h.until(lambda: h.state() == "succeeded")
    assert h.album_names() == ["A", "B9"]


async def test_IMPORT_UI_9_plain_lookup_replaces_and_refreshes(h: ImportHarness) -> None:
    await h.waiting_import()
    decision = h.decision()
    h.backend.add_lookup_candidate({"id": "MusicBrainz:b9", "distance": 0.05, "fields": {}})
    job = await h.supervisor.lookup_import(decision.id, ids=["MusicBrainz:b9"])
    await h.job_done(job)
    h.backend.change_folder(decision.path)
    job = await h.supervisor.lookup_import(decision.id)
    assert await h.job_done(job) == "succeeded"
    after = h.decision()
    assert [c.id for c in after.candidates] == ["MusicBrainz:b1", "MusicBrainz:b2"]
    assert after.fingerprint != decision.fingerprint  # a changed folder can be applied again
    job = await h.supervisor.decide_import(decision.id, "asis")
    assert await h.job_done(job) == "succeeded"


async def test_IMPORT_UI_10_timeout_decides_with_on_timeout(h: ImportHarness) -> None:
    await h.waiting_import(wf(import_step(decision_timeout="1h", on_timeout="asis"), AFTER))
    decision = h.decision()
    assert decision.deadline is not None
    assert await h.supervisor.decide_overdue_imports() == []  # not yet
    h.now = decision.deadline + timedelta(seconds=1)
    assert await h.supervisor.decide_overdue_imports() == [decision.id]
    await h.until(lambda: h.state() == "succeeded")
    done = h.decision()
    assert (done.state, done.action, done.decided_by) == ("applied", "asis", "timeout")


async def test_IMPORT_UI_10_no_timeout_waits(h: ImportHarness) -> None:
    await h.waiting_import()
    assert h.decision().deadline is None
    h.now = h.now + timedelta(days=3650)
    assert await h.supervisor.decide_overdue_imports() == []


async def test_IMPORT_UI_14_cancel_cancels_pending_decisions(h: ImportHarness) -> None:
    await h.waiting_import()
    decision = h.decision()
    await h.supervisor.cancel(RUN)
    assert h.state() == "cancelled"
    assert h.decision().state == "cancelled"
    assert h.lanes()[decision.lane_key] == ("b-folder", "cancelled")
    with pytest.raises(ImportResolvedError):
        await h.supervisor.decide_import(decision.id, "skip")


async def test_IMPORT_UI_3_duplicate_choice_keeps_both(h: ImportHarness) -> None:
    h.backend.add_album({"album": "D", "albumartist": "Old", "items": [{"title": "d"}]})
    dup = {"album": "D", "_duplicate": True, "items": [{"title": "d"}]}
    await h.waiting_import(wf(import_step(options="{duplicate_action: ask}"), AFTER), dup)
    decision = h.decision()
    assert decision.kind == "duplicate"
    assert [d.fields["album"] for d in decision.duplicates] == ["D"]
    with pytest.raises(ValueError, match="doesn't answer a duplicate"):
        await h.supervisor.decide_import(decision.id, "asis")
    job = await h.supervisor.decide_import(decision.id, "keep", by="ui")
    assert await h.job_done(job) == "succeeded"
    await h.until(lambda: h.state() == "succeeded")
    assert h.album_names() == ["D", "D"]


async def test_IMPORT_UI_21_applied_match_that_duplicates_becomes_a_duplicate_decision(
    h: ImportHarness,
) -> None:
    h.backend.add_album({"album": "b-folder", "albumartist": "X", "items": [{"title": "b"}]})
    await h.waiting_import(IMPORT_AFTER, {**WEAK, "_duplicate": True})
    decision = h.decision()
    assert decision.kind == "match"  # no duplicate_action: ask, so not asked up front
    job = await h.supervisor.decide_import(
        decision.id, "candidate", candidate_id="MusicBrainz:b1", by="ui"
    )
    assert await h.job_done(job) == "succeeded"
    again = h.decision()
    assert (again.state, again.kind, again.error) == ("pending", "duplicate", None)
    assert again.created_at > decision.created_at  # queued at the bottom again
    assert [c.id for c in again.candidates] == ["MusicBrainz:b1"]
    assert [d.fields["album"] for d in again.duplicates] == ["b-folder"]
    job = await h.supervisor.decide_import(again.id, "keep", by="ui")
    assert await h.job_done(job) == "succeeded"
    await h.until(lambda: h.state() == "succeeded")
    assert sorted(h.album_names()) == ["B", "b-folder"]


async def test_IMPORT_UI_8_job_results_go_on_the_runs_stream(h: ImportHarness) -> None:
    """``job.finished`` of decision and lookup jobs is on the run's stream, so it reaches
    ``/api/events`` and the queue refreshes (REVIEW-QUEUE-10)."""
    await h.waiting_import()
    decision = h.decision()
    lookup = await h.supervisor.lookup_import(decision.id)
    await h.job_done(lookup)
    job = await h.supervisor.decide_import(decision.id, "skip")
    await h.job_done(job)
    await h.until(lambda: len(h.events("job.finished")) == 2)
    finished = [e.data for e in h.events("job.finished")]
    assert [(d["job_id"], d["kind"]) for d in finished] == [
        (lookup, "import_lookup"),
        (job, "import_decision"),
    ]


async def test_UI_REFRESH_6_decision_carries_the_backends_match_thresholds(
    h: ImportHarness,
) -> None:
    await h.waiting_import()
    t = h.decision().match_thresholds
    assert t is not None
    assert (t.strong, t.medium) == (0.04, 0.25)
    h.backend.thresholds = None  # a lookup refreshes them
    job = await h.supervisor.lookup_import(h.decision().id)
    assert await h.job_done(job) == "succeeded"
    assert h.decision().match_thresholds is None


async def test_BEETS_IMPORT_21_source_field_reaches_strong_and_decided_imports(
    h: ImportHarness,
) -> None:
    await h.waiting_import(wf(import_step(source_field="source_folder"), AFTER))
    decision = h.decision()
    assert decision.source_field == "source_folder"
    job = await h.supervisor.decide_import(
        decision.id, "candidate", candidate_id="MusicBrainz:b1", by="ui"
    )
    assert await h.job_done(job) == "succeeded"
    folders = sorted(str(a.fields.get("source_folder")) for a in h.backend.query(Selection()))
    assert folders == ["A", "b-folder"]


def test_BEETS_IMPORT_21_source_field_cannot_be_a_fact() -> None:
    from pydantic import ValidationError

    from rifferr.steps.beets_import import BeetsImportParams

    with pytest.raises(ValidationError, match="can't start with rf_"):
        BeetsImportParams.model_validate({"path": "/in", "source_field": "rf_x"})


EDITION_RULES = Path(__file__).parents[3] / "examples" / "rules" / "editions.yaml"


def with_edition_rules(h: ImportHarness, rules: str | None) -> None:
    from ruamel.yaml import YAML

    from rifferr.core.folder_facts import FolderFact

    vinyl = YAML(typ="safe").load(
        (EDITION_RULES.parents[1] / "beets" / "vinyl-facts.yaml").read_text()
    )
    h.backend.folder_facts = {
        n: FolderFact.model_validate(s) for n, s in vinyl["rifferr"]["folder_facts"].items()
    }
    root = h.worker.profile.root
    (root / "rules").mkdir(parents=True, exist_ok=True)
    (root / "rules" / "editions.yaml").write_text(rules or EDITION_RULES.read_text())
    guidance = EDITION_RULES.parent / "editions-guidance.md"
    (root / "rules" / "editions-guidance.md").write_text(guidance.read_text())
    path = root / "profile.yaml"
    path.write_text(path.read_text() + "\neditions: { rules: rules/editions.yaml }\n")


async def test_EDITION_COMPARE_6_duplicate_decision_carries_the_rules_verdict(
    h: ImportHarness,
) -> None:
    with_edition_rules(h, None)
    h.backend.add_album({"album": "D", "albumartist": "Old", "items": [{"title": "d"}]})
    folder = h.inbox / "D [24-96]"
    folder.mkdir()
    (folder / "lineage.txt").write_text("Rega RP3 turntable, Ortofon 2M cartridge")
    dup = {"album": "D", "_duplicate": True, "_folder": str(folder), "items": [{"title": "d"}]}
    await h.waiting_import(wf(import_step(options="{duplicate_action: ask}"), AFTER), dup)
    edition = h.decision().edition
    assert edition is not None
    new, old = edition.copies
    assert (new.copy_id, new.label, new.suffix) == ("new", "Vinyl", " (Vinyl)")
    assert new.distinguishing[0].evidence == "vinyl_txt: 1"  # EDITION-COMPARE-2a
    assert old.notes == ["folder not found"]  # the fake album has no files on disk
    assert edition.sure


async def test_EDITION_COMPARE_6_no_rules_no_verdict_and_bad_rules_are_an_error(
    h: ImportHarness,
) -> None:
    h.backend.add_album({"album": "D", "albumartist": "Old", "items": [{"title": "d"}]})
    dup = {"album": "D", "_duplicate": True, "items": [{"title": "d"}]}
    await h.waiting_import(wf(import_step(options="{duplicate_action: ask}"), AFTER), dup)
    assert h.decision().edition is None
    with_edition_rules(h, "signals: [{name: x, label: X, when: {nope: 1}}]")
    h.worker._attach_edition(decision := h.decision())  # pyright: ignore[reportPrivateUsage]
    assert decision.edition is not None
    assert "unknown condition kind 'nope'" in (decision.edition.error or "")


async def test_EDITION_COMPARE_2a_unknown_folder_fact_is_a_rules_error(h: ImportHarness) -> None:
    with_edition_rules(h, "signals: [{name: x, label: X, when: {fact: nope_txt}}]")
    h.backend.add_album({"album": "D", "albumartist": "Old", "items": [{"title": "d"}]})
    dup = {"album": "D", "_duplicate": True, "items": [{"title": "d"}]}
    await h.waiting_import(wf(import_step(options="{duplicate_action: ask}"), AFTER), dup)
    edition = h.decision().edition
    assert edition is not None
    assert "fact nope_txt is not in the beets config" in (edition.error or "")


async def test_EDITION_COMPARE_6_applied_match_turned_duplicate_gets_a_verdict(
    h: ImportHarness,
) -> None:
    with_edition_rules(h, None)
    h.backend.add_album({"album": "b-folder", "albumartist": "X", "items": [{"title": "b"}]})
    await h.waiting_import(IMPORT_AFTER, {**WEAK, "_duplicate": True})
    job = await h.supervisor.decide_import(
        h.decision().id, "candidate", candidate_id="MusicBrainz:b1", by="ui"
    )
    assert await h.job_done(job) == "succeeded"
    edition = h.decision().edition
    assert edition is not None
    assert edition.reason == "no signal tells the copies apart"


def _bonus_album(**over: Any) -> dict[str, Any]:
    return {
        "album": "c-folder",
        "items": [{"title": "c1", "track": 1}, {"title": "bonus", "track": 1}],
        "_candidates": [
            {
                "id": "MusicBrainz:c1",
                "distance": 0.2,
                "fields": {"album": "C", "albumartist": "Y"},
                "extras": ["bonus"],
            }
        ],
        **over,
    }


def _tracks(h: ImportHarness, album: str) -> dict[str, dict[str, Any]]:
    (found,) = [a for a in h.backend.query(Selection()) if a.fields.get("album") == album]
    return {str(i.fields["title"]): dict(i.fields) for i in found.items}


async def test_IMPORT_EXTRAS_2_decided_match_numbers_extras_after_the_last_track(
    h: ImportHarness,
) -> None:
    await h.waiting_import(IMPORT_AFTER, STRONG, _bonus_album(_rec="weak"))
    decision = h.decision()
    job = await h.supervisor.decide_import(decision.id, "candidate", candidate_id="MusicBrainz:c1")
    assert await h.job_done(job) == "succeeded"
    await h.until(lambda: h.state() == "succeeded")
    tracks = _tracks(h, "C")
    assert (tracks["bonus"]["track"], tracks["bonus"]["tracktotal"]) == (2, 2)
    assert tracks["bonus"]["not_on_release"] == "1"  # IMPORT-EXTRAS-3
    assert (tracks["c1"]["track"], tracks["c1"]["tracktotal"]) == (1, 2)
    assert "not_on_release" not in tracks["c1"]
    # IMPORT-EXTRAS-4: one ChangeSet, applied through the journal, no review of its own
    assert len(h.events("changeset.applied")) == 1
    (cs,) = h.worker.changesets.for_run(RUN)
    assert (cs.state, cs.changeset.source.name) == ("applied", "beets.import")


async def test_IMPORT_EXTRAS_4_auto_match_numbers_extras_with_the_import(
    h: ImportHarness,
) -> None:
    h.backend.add_import_fixture(h.inbox, [_bonus_album()])
    h.submit(wf(import_step(mode="auto")).replace("/inbox", str(h.inbox)))
    await h.until(lambda: h.state() == "succeeded")
    tracks = _tracks(h, "C")
    assert (tracks["bonus"]["track"], tracks["bonus"]["not_on_release"]) == (2, "1")
    assert h.imports.for_run(RUN) == []

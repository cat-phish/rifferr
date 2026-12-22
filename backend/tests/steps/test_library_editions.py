"""S-LIBRARY-EDITIONS: the ``library.editions`` step through the engine with a FakeBackend
whose albums have folders under ``tmp_path``."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path
from typing import Any

import pytest

from rifferr.ai.tasks.edition_compare import EditionCompareTask
from rifferr.core.edition_reviews import EditionReview
from rifferr.core.folder_facts import FolderFact
from rifferr.core.profile import Redactor
from rifferr.core.workflow import load_workflow
from rifferr.engine import Run, RunState, StepTypeRegistry
from rifferr.engine.editions import InMemoryEditionStore
from rifferr.engine.executor import RunValidationError
from rifferr.steps.library_editions import EditionsParams, LibraryEditionsStep
from rifferr.steps.library_move import LibraryMoveStep
from rifferr.steps.library_select import LibrarySelectStep
from tests.ai.access import RuntimeAIAccess
from tests.engine.conftest import Harness
from tests.engine.steps import ALL

EXAMPLES = Path(__file__).parents[3] / "examples"
VINYL = {"vinyl_txt": FolderFact(glob="*.txt", contains="(?i)turntable|cartridge")}


class EditionsHarness(Harness):
    def __init__(self, root: Path) -> None:
        super().__init__()
        self.root = root
        self.engine.registry = StepTypeRegistry(
            [*ALL, LibraryEditionsStep(), LibrarySelectStep(), LibraryMoveStep()]
        )
        self.ai = RuntimeAIAccess(root, {"edition.compare": EditionCompareTask()})
        self.engine.ai = self.ai
        self.backend.folder_facts = dict(VINYL)
        rules = root / "rules"
        rules.mkdir()
        (rules / "editions.yaml").write_text((EXAMPLES / "rules" / "editions.yaml").read_text())
        guidance = EXAMPLES / "rules" / "editions-guidance.md"
        (rules / "editions-guidance.md").write_text(guidance.read_text())
        # the example names three vinyl facts; these tests define one, the others count 0
        self.backend.folder_facts |= {
            "vinyl_log": FolderFact(glob="*.log", contains="turntable"),
            "vinyl_nfo": FolderFact(glob="*.nfo", contains="turntable"),
        }

    def album(self, name: str, title: str, notes: dict[str, str] | None = None, **f: Any) -> str:
        folder = self.root / "music" / name
        folder.mkdir(parents=True)
        for file, text in (notes or {}).items():
            (folder / file).write_text(text)
        path = folder / "01.flac"
        path.write_bytes(b"fLaC")
        tracks = int(f.pop("tracks", 1))
        spec = {"albumartist": "GBH", "album": title, "path": str(folder), **f}
        items = [{"title": f"t{n}", "path": str(path)} for n in range(tracks)]
        return self.backend.add_album({**spec, "items": items}).id

    def start(self, apply: str = "review", **params: Any) -> Run:
        params = {"rules": "rules/editions.yaml", **params}
        return self._create(
            f"- id: editions\n  uses: library.editions\n  apply: {apply}\n"
            f"  with: {json.dumps(params)}\n"
        )

    def start_run(self, albums: list[str], apply: str = "review", **params: Any) -> Run:
        """Run scope: ``albums`` are the run's lanes, then a final library.move."""
        params = {"rules": "rules/editions.yaml", "scope": "run", "move_with": "final", **params}
        return self._create(
            f"- id: pick\n  uses: library.select\n  with: {json.dumps({'album_ids': albums})}\n"
            f"- id: editions\n  uses: library.editions\n  apply: {apply}\n"
            f"  with: {json.dumps(params)}\n"
            "- id: final\n  uses: library.move\n"
        )

    def _create(self, steps: str) -> Run:
        text = "name: editions\nsteps:\n" + textwrap.indent(steps, "  ")
        wf, doc = load_workflow(text, "wf.yaml")
        return self.engine.create_run(
            wf,
            text.encode(),
            profile_name="main",
            profile_vars={},
            backend=self.backend,
            doc=doc,
            redactor=Redactor([]),
            trusted=True,
            profile_dir=self.root,
        )

    def reviews(self) -> list[EditionReview]:
        store = self.engine.editions
        assert isinstance(store, InMemoryEditionStore)
        return list(store.items.values())

    def outputs(self, run: Run) -> dict[str, Any]:
        return dict(run.steps[0].outputs)

    def renames(self, run: Run) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for stored in self.engine.changesets.for_run(run.id):
            cs = stored.changeset
            for t in cs.targets:
                for c in t.changes:
                    out[t.target.id] = (c.new, stored.state, cs.ai_input is not None)
        return out


@pytest.fixture
def h(tmp_path: Path) -> EditionsHarness:
    return EditionsHarness(tmp_path)


async def test_LIBRARY_EDITIONS_1_2_3_vinyl_copy_gets_a_rename_for_review(
    h: EditionsHarness,
) -> None:
    vinyl = h.album("a", "Perfume and Piss", {"lineage.txt": "Rega turntable"})
    cd = h.album("b", "Perfume and Piss")
    h.album("c", "City Baby Attacked by Rats")
    run = h.start(match="exact")
    await h.engine.execute(run)
    assert h.renames(run) == {vinyl: ("Perfume and Piss (Vinyl)", "proposed", False)}
    assert cd not in h.renames(run)
    assert run.state is RunState.waiting_review  # the renamed album's lane waits
    assert h.outputs(run) == {
        "groups": 1,
        "proposed": 1,
        "unsure": 0,
        "skipped": 0,
        "possible_duplicates": 0,
        "warnings": 0,
    }
    assert any("gbh - perfume and piss: sure" in line for line in h.logs(run))


async def test_LIBRARY_EDITIONS_7_8_loose_group_nothing_tells_apart(h: EditionsHarness) -> None:
    h.album("a", "City Baby's Revenge")
    h.album("b", "City Babys Revenge")
    run = h.start()
    await h.engine.execute(run)
    assert run.state is RunState.succeeded
    assert h.renames(run) == {}
    out = h.outputs(run)
    assert (out["groups"], out["possible_duplicates"]) == (1, 1)
    assert any("possible duplicate" in line and "/music/a" in line for line in h.logs(run))


async def test_LIBRARY_EDITIONS_7_loose_ep_ending_and_exact_misses_it(h: EditionsHarness) -> None:
    h.album("a", "29:29 Split Vision (EP)", {"rip.txt": "turntable"})
    h.album("b", "29:29 Split Vision")
    loose = h.start()
    await h.engine.execute(loose)
    assert [n for n, *_ in h.renames(loose).values()] == ["29:29 Split Vision (EP) (Vinyl)"]
    exact = h.start(match="exact")
    await h.engine.execute(exact)
    assert h.outputs(exact)["groups"] == 0


async def test_LIBRARY_EDITIONS_8_similar_titles_are_listed_never_renamed(
    h: EditionsHarness,
) -> None:
    h.album("a", "Demolition War E.P. (EP)", {"rip.txt": "turntable"})
    h.album("b", "Demolition War 1-3", tracks=9)
    run = h.start()
    await h.engine.execute(run)
    assert h.renames(run) == {}
    assert h.outputs(run)["possible_duplicates"] == 1
    assert any("titles differ" in line for line in h.logs(run))


async def test_LIBRARY_EDITIONS_8_one_release_group_is_compared(h: EditionsHarness) -> None:
    a = h.album("a", "Midnight Madness", {"rip.txt": "turntable"}, mb_releasegroupid="rg")
    h.album("b", "Midnight Madness and Beyond", mb_releasegroupid="rg")
    run = h.start()
    await h.engine.execute(run)
    assert [n for n, *_ in h.renames(run).values()] == ["Midnight Madness (Vinyl)"]
    assert a in h.renames(run)


async def test_LIBRARY_EDITIONS_5_suffix_already_there_is_not_proposed_again(
    h: EditionsHarness,
) -> None:
    h.album("a", "Grace (Vinyl)", {"lineage.txt": "cartridge"})
    h.album("b", "Grace [Vinyl]")
    run = h.start()
    await h.engine.execute(run)
    assert h.renames(run) == {}
    assert h.outputs(run)["proposed"] == 0


async def test_LIBRARY_EDITIONS_4_ai_answer_becomes_a_reviewed_rename(h: EditionsHarness) -> None:
    a = h.album("a", "Leather Bristles")
    h.album("b", "Leather Bristles")
    answer = {"copies": [{"copy": a, "label": "Remaster", "confidence": 0.8, "reason": "2003"}]}
    h.ai.fake.script(answer)
    run = h.start(ai="unsure")
    await h.engine.execute(run)
    assert h.renames(run) == {a: ("Leather Bristles (Remaster)", "proposed", True)}


async def test_LIBRARY_EDITIONS_4_apply_auto_with_ai_is_a_validation_error(
    h: EditionsHarness,
) -> None:
    with pytest.raises(RunValidationError, match="use apply: review"):
        h.start(apply="auto", ai="unsure")
    h.start(apply="auto")  # rules only: fine


async def test_LIBRARY_EDITIONS_6_no_groups_and_missing_rules(h: EditionsHarness) -> None:
    h.album("a", "Only One")
    run = h.start()
    await h.engine.execute(run)
    assert run.state is RunState.succeeded
    assert h.outputs(run)["groups"] == 0
    assert "no duplicate groups" in h.logs(run)
    bad = h.start(rules="rules/nope.yaml")
    await h.engine.execute(bad)
    assert bad.state is RunState.failed


async def test_LIBRARY_EDITIONS_6_ai_failure_is_a_warning(h: EditionsHarness) -> None:
    from rifferr.ai.base import AIError

    h.album("a", "Leather Bristles")
    h.album("b", "Leather Bristles")
    h.ai.fake.script(*[AIError("down", retryable=False)] * 3)
    run = h.start(ai="always")
    await h.engine.execute(run)
    assert run.state is RunState.succeeded
    assert h.outputs(run)["warnings"] == 1


# -- run scope (F-EDITION-RENAMES) ----------------------------------------------------------


def test_EDITION_RENAMES_1_library_scope_is_the_default() -> None:
    assert EditionsParams().scope == "library"
    with pytest.raises(ValueError, match="move_with goes with scope: run"):
        EditionsParams(move_with="final")
    with pytest.raises(ValueError, match="scope: run needs move_with"):
        EditionsParams(scope="run")


async def test_EDITION_RENAMES_1_2_run_album_with_a_copy_gets_a_review_holding_its_lane(
    h: EditionsHarness,
) -> None:
    new = h.album("a", "Perfume and Piss", {"lineage.txt": "Rega turntable"})
    old = h.album("b", "Perfume and Piss")
    alone = h.album("c", "City Baby Attacked by Rats")
    run = h.start_run([new, alone])
    await h.engine.execute(run)
    [review] = h.reviews()
    assert (review.album_id, review.step_id, review.move_with) == (new, "editions", "final")
    assert [c.copy_id for c in review.copies] == [new, old]
    assert review.suffixes == {new: " (Vinyl)", old: ""}
    assert review.verdict.sure
    assert not review.possible_duplicate
    assert h.renames(run) == {}  # no ChangeSet until the review is decided
    lanes = h.engine.lanes.load(run.id)
    assert lanes[new].state == "waiting"
    assert [(x.kind, x.ref) for x in lanes[new].holds] == [("edition", review.id)]
    assert lanes[alone].steps["final"] == "succeeded"  # went on to the move
    assert old not in lanes  # the library copy is no lane of this run
    assert run.steps[1].outputs == {"reviews": 1, "passed": 1, "warnings": 0}
    assert any(e.type == "edition.requested" for e in h.events(run))


async def test_EDITION_RENAMES_1_exact_and_loose_match_against_the_whole_profile(
    h: EditionsHarness,
) -> None:
    new = h.album("a", "29:29 Split Vision (EP)", {"rip.txt": "turntable"})
    h.album("b", "29:29 Split Vision")
    other = h.album("c", "Midnight Madness (EP)", {"rip.txt": "turntable"})
    h.album("d", "Midnight Madness")
    exact = h.start_run([new], match="exact")
    await h.engine.execute(exact)
    assert h.reviews() == []
    loose = h.start_run([other])  # its own album: the first run's lane still holds ``new``
    await h.engine.execute(loose)
    assert [r.album_id for r in h.reviews()] == [other]


async def test_EDITION_RENAMES_1_several_copies_and_query_limit_are_ignored(
    h: EditionsHarness,
) -> None:
    h.album("x1", "Aaa")
    h.album("x2", "Aaa")  # a group that sorts first: library scope's limit 1 keeps only it
    new = h.album("a", "Grace", {"rip.txt": "turntable"})
    two = h.album("b", "Grace")
    three = h.album("c", "Grace", tracks=2)
    run = h.start_run([new], query="album:nothing", limit=1)
    await h.engine.execute(run)
    [review] = h.reviews()
    assert [c.copy_id for c in review.copies] == [new, two, three]


async def test_EDITION_RENAMES_2_possible_duplicate_still_asks(h: EditionsHarness) -> None:
    new = h.album("a", "Demolition War E.P. (EP)", {"rip.txt": "turntable"})
    h.album("b", "Demolition War 1-3", tracks=9)
    run = h.start_run([new])
    await h.engine.execute(run)
    [review] = h.reviews()
    assert review.possible_duplicate


async def test_EDITION_RENAMES_2_apply_auto_is_invalid_in_run_scope(h: EditionsHarness) -> None:
    with pytest.raises(RunValidationError, match="always asks in an Edition review"):
        h.start_run(["1"], apply="auto")


async def test_EDITION_RENAMES_3_ai_label_prefills_the_suffix(h: EditionsHarness) -> None:
    new = h.album("a", "Leather Bristles")
    old = h.album("b", "Leather Bristles")
    answer = {"copies": [{"copy": old, "label": "Remaster", "confidence": 0.8, "reason": "2003"}]}
    h.ai.fake.script(answer)
    run = h.start_run([new], ai="unsure")
    await h.engine.execute(run)
    [review] = h.reviews()
    assert review.suffixes == {new: "", old: " (Remaster)"}
    assert review.verdict.ai_request is not None  # provenance kept for the rename

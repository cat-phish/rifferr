"""Artist-variant reviews in ``tags.choose`` (F-ARTIST-VARIANTS ARTIST-VARIANTS-10 .. -14,
-12a .. -12e), on FakeBackend through the worker."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from rifferr.appdb import AppLanes
from rifferr.backends.base import RUN_MARKER
from rifferr.choice_memory import load_memory
from rifferr.core.artist_variants import VariantRules
from rifferr.core.choices import ChoiceReview
from rifferr.core.selection import Selection
from rifferr.engine import StepTypeRegistry
from rifferr.steps.library_move import LibraryMoveStep
from rifferr.steps.review import ReviewStep
from rifferr.steps.tags_choose import TagsChooseParams, TagsChooseStep
from rifferr.worker.process import Worker
from tests.engine.steps import ALL
from tests.worker.conftest import wf
from tests.worker.test_gates import RUN, serving
from tests.worker.test_tags_choose import AFTER, ChooseHarness, config_root, load_profile

OLD = "Merle Haggard & The Strangers"
NEW = "Merle Haggard and The Strangers"
VARIANTS = (
    "{id: variants, uses: tags.choose, with: {options_from_variants: albumartist, "
    "move_with: into, show: [albumartist]%s}}"
)
GENRE = (
    "{id: genre, uses: tags.choose, with: {query: 'album:nothing-matches', options: "
    "[{label: Country, actions: [{set: {genre: Country}}]}], "
    "remember: {file: artist-genres.yaml, by: albumartist}}}"
)
MOVE = "{id: into, uses: library.move, apply: auto, with: {directory: /library}}"


def flow(extra: str = "") -> str:
    return wf(VARIANTS % extra, GENRE, MOVE, AFTER)


class VariantHarness(ChooseHarness):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        self.backend.capabilities = self.backend.capabilities.model_copy(update={"move": True})
        self.worker = Worker(
            load_profile(config_root(), "main"),
            self.db,
            StepTypeRegistry([*ALL, ReviewStep(), TagsChooseStep(), LibraryMoveStep()]),
            self.backend,
            self._send,
        )
        self.backend.variant_rules = VariantRules(equivalent=[[" & ", " and "]])

    def library_album(
        self, artist: str = OLD, name: str = "Old", path: str | None = None, **fields: str
    ) -> None:
        """An album already in the library, in place under /library."""
        folder = path or f"/library/{artist}/{name}"
        album = self.backend.add_album(
            {
                "albumartist": artist,
                "album": name,
                "path": folder,
                **fields,
                "items": [{"title": "t", "track": 1, "path": f"{folder}/1 t.flac"}],
            }
        )
        self.backend.album_files(album.id)

    def incoming(self, artist: str = NEW) -> None:
        album = self.backend.add_album(
            {"album": "New", RUN_MARKER: RUN, "albumartist": artist,
             "items": [{"title": "n", "track": 1}]}
        )  # fmt: skip
        self.backend.album_files(album.id)

    def album_named(self, name: str) -> dict[str, object]:
        (album,) = [a for a in self.backend.query(Selection()) if a.fields["album"] == name]
        return {**album.fields, "_path": album.items[0].path}


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[VariantHarness]:
    harness = VariantHarness(tmp_path)
    async with serving(harness):
        yield harness
    harness.db.close()


async def waiting(h: VariantHarness, source: str) -> ChoiceReview:
    h.submit(source)
    await h.until(lambda: h.state() in ("waiting_review", "failed", "succeeded"))
    assert h.state() == "waiting_review", h.logs()
    return h.review()


def by_kind(review: ChoiceReview, kind: str):
    return next(o for o in review.options if o.variant is not None and o.variant.kind == kind)


def test_ARTIST_VARIANTS_11_params() -> None:
    base = {"options_from_variants": "albumartist", "move_with": "into"}
    TagsChooseParams.model_validate(base)
    for bad in ({"when_single": "auto"}, {"when_none": "skip"}):
        with pytest.raises(ValidationError, match="always waits"):
            TagsChooseParams.model_validate(base | bad)
    with pytest.raises(ValidationError, match="needs move_with"):
        TagsChooseParams.model_validate({"options_from_variants": "albumartist"})


async def test_ARTIST_VARIANTS_11_no_variant_no_review(h: VariantHarness) -> None:
    h.library_album("Abba")
    h.incoming()
    h.submit(flow())
    await h.until(lambda: h.state() == "succeeded")
    assert h.reviews.pending(run_id=RUN) == []


async def test_ARTIST_VARIANTS_10_offers_use_rename_different(h: VariantHarness) -> None:
    h.library_album()
    h.incoming()
    review = await waiting(h, flow())
    assert [o.label for o in review.options] == [
        f"Use {OLD}",
        f"Keep {NEW}, rename 1 album(s)",
        "Different artists",
    ]
    rename = by_kind(review, "rename").variant
    assert rename is not None
    assert rename.albums == [f"{OLD} - Old"]
    (move,) = rename.moves
    assert NEW in move.dst_dir
    assert OLD in move.src_dir
    assert rename.move_problems == []


async def test_ARTIST_VARIANTS_10_use_sets_the_album(h: VariantHarness) -> None:
    h.library_album()
    h.incoming()
    review = await waiting(h, flow())
    await h.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "use").key)
    await h.until(lambda: h.state() == "succeeded")
    assert h.album_named("New")["albumartist"] == OLD
    assert h.backend.variant_memory().preferred == {"merle haggard & the strangers": OLD}


async def test_ARTIST_VARIANTS_12a_rename_retags_and_moves_library_albums(
    h: VariantHarness,
) -> None:
    h.library_album()
    h.incoming()
    review = await waiting(h, flow())
    await h.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "rename").key)
    await h.until(lambda: h.state() == "succeeded")
    old = h.album_named("Old")
    assert old["albumartist"] == NEW
    assert f"/{NEW}/" in str(old["_path"])
    assert h.album_named("New")["albumartist"] == NEW


async def test_ARTIST_VARIANTS_12c_undo_moves_back_and_restores_tags(h: VariantHarness) -> None:
    h.library_album()
    before = h.album_named("Old")["_path"]
    h.incoming()
    review = await waiting(h, flow())
    await h.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "rename").key)
    await h.until(lambda: h.state() == "succeeded")
    lane = next(lane for lane in AppLanes(h.db).load(RUN))
    await h.supervisor.reopen(
        RUN, lane, "variants", ["variants", "genre", "into", "after"], by="ui"
    )
    await h.until(lambda: h.state() == "waiting_review")
    old = h.album_named("Old")
    assert old["albumartist"] == OLD
    assert old["_path"] == before
    # the album's own library.move has no stamp; it is undone too (undo matched only
    # field changes before)
    assert str(h.album_named("New")["_path"]).startswith("/fake/")


async def test_ARTIST_VARIANTS_12d_album_outside_the_library_cant_be_renamed(
    h: VariantHarness,
) -> None:
    h.library_album(path="/elsewhere/Old")
    h.incoming()
    review = await waiting(h, flow())
    rename = by_kind(review, "rename")
    assert rename.variant is not None
    assert any("outside the library folder" in p for p in rename.variant.move_problems)
    with pytest.raises(ValueError, match="can't move every folder"):
        await h.supervisor.decide_choice(review.id, "choose", option=rename.key)


async def test_ARTIST_VARIANTS_13_different_is_remembered(h: VariantHarness) -> None:
    h.library_album()
    h.incoming()
    review = await waiting(h, flow())
    await h.supervisor.decide_choice(review.id, "choose", option="vd")
    await h.until(lambda: h.state() == "succeeded")
    assert h.backend.variant_memory().different == [[NEW, OLD]]
    (album,) = [a for a in h.backend.query(Selection()) if a.fields["album"] == "New"]
    assert h.backend.album_facts(album)["rf_artist_variant"] == 0


async def test_ARTIST_VARIANTS_14_preferred_spelling_is_suggested(h: VariantHarness) -> None:
    h.library_album()
    h.incoming()
    h.backend.edit_variant_memory(preferred={"merle haggard & the strangers": NEW})
    review = await waiting(h, flow())
    chosen = next(o for o in review.options if o.key == review.suggested)
    assert chosen.variant is not None
    assert (chosen.variant.kind, chosen.remembered) == ("rename", 1)


async def test_ARTIST_VARIANTS_12e_rename_carries_memories(h: VariantHarness) -> None:
    h.library_album()
    h.incoming()
    h.rules.mkdir(exist_ok=True)
    memory = h.rules / "artist-genres.yaml"
    memory.write_text(f"remembered:\n  {OLD}: {{Country: 3}}\n")
    h.backend.add_artist_name(OLD)
    review = await waiting(h, flow())
    rename = by_kind(review, "rename")
    assert rename.variant is not None
    assert {c.kind for c in rename.variant.carry} == {"remember", "known_name"}
    await h.supervisor.decide_choice(review.id, "choose", option=rename.key)
    await h.until(lambda: h.state() == "succeeded")
    assert load_memory(memory) == {NEW: {"Country": 3}}
    assert NEW in h.backend.artist_names().names
    assert OLD not in h.backend.artist_names().names
    lane = next(lane for lane in AppLanes(h.db).load(RUN))
    await h.supervisor.reopen(
        RUN, lane, "variants", ["variants", "genre", "into", "after"], by="ui"
    )
    await h.until(lambda: h.state() == "waiting_review")
    assert load_memory(memory) == {OLD: {"Country": 3}}
    assert OLD in h.backend.artist_names().names


async def test_ARTIST_VARIANTS_10_sort_name_goes_with_the_spelling(h: VariantHarness) -> None:
    h.library_album(albumartist_sort="Haggard, Merle & The Strangers")
    h.incoming()
    review = await waiting(h, flow())
    use = by_kind(review, "use")
    assert use.variant is not None
    assert use.variant.sort == "Haggard, Merle & The Strangers"
    await h.supervisor.decide_choice(review.id, "choose", option=use.key)
    await h.until(lambda: h.state() == "succeeded")
    assert h.album_named("New")["albumartist_sort"] == "Haggard, Merle & The Strangers"

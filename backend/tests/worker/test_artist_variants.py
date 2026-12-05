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
from rifferr.core.artist_variants import FuzzyRules, VariantRules
from rifferr.core.choices import ChoiceReview
from rifferr.core.selection import Selection
from rifferr.engine import Lane, StepTypeRegistry
from rifferr.engine.choices import ChoiceDecisionError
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


def album_id(h: VariantHarness, name: str) -> str:
    (album,) = [a for a in h.backend.query(Selection()) if a.fields["album"] == name]
    return album.id


async def test_ARTIST_VARIANTS_12f_rename_keeps_a_label_and_renames_albumartists(
    h: VariantHarness,
) -> None:
    h.backend.variant_rules = VariantRules(
        fields=["albumartist", "albumartists"], equivalent=[[" & ", " and "]]
    )
    h.library_album("Collaboration", albumartists=[OLD, "George Jones"])  # type: ignore[arg-type]
    before = h.album_named("Old")["_path"]
    h.incoming()
    review = await waiting(h, flow())
    rename = by_kind(review, "rename")
    assert rename.variant is not None
    assert rename.variant.moves == []  # its folder is named by the label, not the artist
    await h.supervisor.decide_choice(review.id, "choose", option=rename.key)
    await h.until(lambda: h.state() == "succeeded")
    old = h.album_named("Old")
    assert old["albumartist"] == "Collaboration"
    assert old["albumartists"] == [NEW, "George Jones"]
    assert old["_path"] == before


async def test_ARTIST_VARIANTS_12f_use_changes_albumartists_under_a_label(
    h: VariantHarness,
) -> None:
    h.backend.variant_rules = VariantRules(
        fields=["albumartist", "albumartists"], equivalent=[[" & ", " and "]]
    )
    h.library_album()
    album = h.backend.add_album(
        {"album": "New", RUN_MARKER: RUN, "albumartist": "Collaboration",
         "albumartists": [NEW, "George Jones"], "items": [{"title": "n", "track": 1}]}
    )  # fmt: skip
    h.backend.album_files(album.id)
    review = await waiting(h, flow())
    await h.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "use").key)
    await h.until(lambda: h.state() == "succeeded")
    new = h.album_named("New")
    assert new["albumartist"] == "Collaboration"
    assert new["albumartists"] == [OLD, "George Jones"]


async def test_ARTIST_VARIANTS_12d_an_album_still_in_a_run_is_only_retagged(
    h: VariantHarness,
) -> None:
    h.library_album(path="/staging/Old")
    other = h.db.submit("main", {"source": flow(), "vars": {}}, workflow="w").run
    h.db._conn.execute(  # pyright: ignore[reportPrivateUsage]
        "UPDATE jobs SET state = 'waiting_review' WHERE run_id = ?", (other,)
    )
    AppLanes(h.db).save(other, [Lane(album_id(h, "Old"), "Old", "waiting", "genre")])
    h.incoming()
    review = await waiting(h, flow())
    rename = by_kind(review, "rename")
    assert rename.variant is not None
    assert (rename.variant.moves, rename.variant.move_problems) == ([], [])
    await h.supervisor.decide_choice(review.id, "choose", option=rename.key)
    await h.until(lambda: h.state() == "succeeded")
    old = h.album_named("Old")
    assert old["albumartist"] == NEW
    assert str(old["_path"]).startswith("/staging/Old/")


async def test_ARTIST_VARIANTS_13_only_the_picked_pairs_are_remembered(h: VariantHarness) -> None:
    other = "Merle Haggard + The Strangers"
    h.backend.variant_rules = VariantRules(equivalent=[[" & ", " and ", " + "]])
    h.library_album()
    h.library_album(other, "Other")
    h.incoming()
    review = await waiting(h, flow())
    different = by_kind(review, "different")
    assert different.variant is not None
    assert sorted(map(tuple, different.variant.pairs)) == [(NEW, OLD), (NEW, other)]
    with pytest.raises(ChoiceDecisionError, match="doesn't offer"):
        await h.supervisor.decide_choice(review.id, "choose", option="vd", different=[[NEW, "X"]])
    with pytest.raises(ChoiceDecisionError, match="at least one"):
        await h.supervisor.decide_choice(review.id, "choose", option="vd", different=[])
    await h.supervisor.decide_choice(review.id, "choose", option="vd", different=[[NEW, other]])
    await h.until(lambda: h.state() == "succeeded")
    assert h.backend.variant_memory().different == [[NEW, other]]


async def test_ARTIST_VARIANTS_5b_collaborations_with_legacy_mbid_not_offered(
    h: VariantHarness,
) -> None:
    h.backend.variant_rules = VariantRules(
        fields=["albumartist", "albumartists", "artist"], equivalent=[[" & ", " and "]]
    )
    h.library_album("Collaborations", "Taste of Wine", mb_albumartistid="merle")
    h.library_album("Collaborations", "How Fly", mb_albumartistid="currensy")
    h.library_album("Collaborations", "Golden Ring")
    h.library_album("Merle Haggard & The Strangers", "Sing Me Back Home")
    h.library_album("Merle Haggard And The Strangers", "Hag")
    album = h.backend.add_album(
        {
            "album": "Swinging Doors",
            RUN_MARKER: RUN,
            "albumartist": NEW,
            "albumartists": ["Merle Haggard", "The Strangers"],
            "mb_albumartistid": "merle",
            "mb_albumartistids": ["merle", "strangers"],
            "items": [{"title": "n", "track": 1}],
        }
    )
    h.backend.album_files(album.id)
    review = await waiting(h, flow())
    labels = [o.label for o in review.options]
    assert not any("Collaborations" in lbl for lbl in labels)
    assert "Use Merle Haggard & The Strangers" in labels
    assert "Use Merle Haggard And The Strangers" in labels
    for o in review.options:
        if o.variant and o.variant.kind == "rename":
            assert not any("Collaborations" in a for a in o.variant.albums)


async def test_ARTIST_VARIANTS_4a_ignore_skips_label_and_fixes_albumartists_in_place(
    h: VariantHarness,
) -> None:
    h.backend.variant_rules = VariantRules(
        fields=["albumartist", "albumartists"],
        equivalent=[[" & ", " and "]],
        ignore=["Collaboration", "Collaborations"],
    )
    # Even a single Collaborations album with Merle's MBID is ignored
    h.library_album("Collaborations", "Taste of Wine", mb_albumartistid="merle")
    # A Collaboration album holding OLD inside albumartists is still matched and fixed in place
    h.library_album("Collaboration", "Duet", albumartists=[OLD, "George Jones"])  # type: ignore[arg-type]
    before = h.album_named("Duet")["_path"]
    album = h.backend.add_album(
        {
            "album": "Swinging Doors",
            RUN_MARKER: RUN,
            "albumartist": NEW,
            "albumartists": ["Merle Haggard", "The Strangers"],
            "mb_albumartistid": "merle",
            "mb_albumartistids": ["merle", "strangers"],
            "items": [{"title": "n", "track": 1}],
        }
    )
    h.backend.album_files(album.id)
    review = await waiting(h, flow())
    labels = [o.label for o in review.options]
    assert not any("Collaborations" in lbl for lbl in labels)
    rename = by_kind(review, "rename")
    assert rename.variant is not None
    assert rename.variant.moves == []
    await h.supervisor.decide_choice(review.id, "choose", option=rename.key)
    await h.until(lambda: h.state() == "succeeded")
    duet = h.album_named("Duet")
    assert duet["albumartist"] == "Collaboration"
    assert duet["albumartists"] == [NEW, "George Jones"]
    assert duet["_path"] == before


async def test_ARTIST_VARIANTS_12f_track_only_and_non_holding_outside_library_dont_block_rename(
    h: VariantHarness,
) -> None:
    h.backend.variant_rules = VariantRules(
        fields=["albumartist", "albumartists", "artist"], equivalent=[[" & ", " and "]]
    )
    # 1. Real holding album in /library
    h.library_album(OLD, "Sing Me Back Home")
    # 2. Outside /library (and NOT in open_albums), matching ONLY on track artist (not album fields)
    track_only = h.backend.add_album(
        {
            "albumartist": f"{OLD} with special guests",
            "albumartists": ["Merle Haggard", "The Strangers", "Bonnie Owens"],
            "album": "The Land of Many Churches",
            "path": "/staging/Land",
            "items": [{"title": "t", "track": 1, "artist": OLD, "path": "/staging/Land/1 t.flac"}],
        }
    )
    h.backend.album_files(track_only.id)
    # 3. Outside /library (not in open_albums), holding OLD only in albumartists
    h.library_album(
        "Collaboration",
        "Staged Collab",
        path="/staging/Staged Collab",
        albumartists=[OLD, "George Jones"],  # type: ignore[arg-type]
    )
    h.incoming()
    review = await waiting(h, flow())
    rename = by_kind(review, "rename")
    assert rename.variant is not None
    # Track-only album excluded; holding + albumartists album included (2, not 3)
    assert len(rename.variant.album_ids) == 2
    assert track_only.id not in rename.variant.album_ids
    # Only the holding album moves; the non-holding staging album doesn't block rename
    assert rename.variant.move_problems == []
    assert len(rename.variant.moves) == 1
    await h.supervisor.decide_choice(review.id, "choose", option=rename.key)
    await h.until(lambda: h.state() == "succeeded")
    assert h.album_named("Sing Me Back Home")["albumartist"] == NEW
    assert f"/{NEW}/" in str(h.album_named("Sing Me Back Home")["_path"])
    staged = h.album_named("Staged Collab")
    assert staged["albumartist"] == "Collaboration"
    assert staged["albumartists"] == [NEW, "George Jones"]
    assert str(staged["_path"]).startswith("/staging/Staged Collab/")


async def test_ARTIST_VARIANTS_14a_single_key_library_match_is_suggested(h: VariantHarness) -> None:
    h.library_album()
    h.incoming()
    review = await waiting(h, flow())
    use = by_kind(review, "use")
    assert review.suggested == use.key
    assert use.remembered == 0


async def test_ARTIST_VARIANTS_14a_no_fallback_when_ambiguous_fuzzy_mbid_or_staging(
    tmp_path: Path,
) -> None:
    # 1. Competing library spellings -> nothing preselected
    h1 = VariantHarness(tmp_path / "ambiguous")
    h1.backend.variant_rules = VariantRules(equivalent=[[" & ", " and ", " + "]])
    async with serving(h1):
        h1.library_album(OLD, "A")
        h1.library_album("Merle Haggard + The Strangers", "B")
        h1.incoming()
        assert (await waiting(h1, flow())).suggested is None
    h1.db.close()

    # 2. Fuzzy match only -> nothing preselected
    h2 = VariantHarness(tmp_path / "fuzzy")
    h2.backend.variant_rules = VariantRules(fuzzy=FuzzyRules(threshold=0.9, min_length=6))
    async with serving(h2):
        h2.library_album("Merle Haggard", "A")
        h2.incoming("Merle Hagard")
        assert (await waiting(h2, flow())).suggested is None
    h2.db.close()

    # 3. MBID match only -> nothing preselected
    h3 = VariantHarness(tmp_path / "mbid")
    h3.backend.variant_rules = VariantRules()
    async with serving(h3):
        h3.library_album("Prince and the Revolution", "A", mb_albumartistid="p1")
        album = h3.backend.add_album(
            {
                "album": "New",
                RUN_MARKER: RUN,
                "albumartist": "Prince",
                "mb_albumartistid": "p1",
                "items": [{"title": "n", "track": 1}],
            }
        )
        h3.backend.album_files(album.id)
        assert (await waiting(h3, flow())).suggested is None
    h3.db.close()

    # 4. Album only in staging (outside /library) -> nothing preselected
    h4 = VariantHarness(tmp_path / "staging")
    async with serving(h4):
        h4.library_album(path="/staging/Old")
        h4.incoming()
        assert (await waiting(h4, flow())).suggested is None
    h4.db.close()

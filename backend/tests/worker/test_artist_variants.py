"""Artist-variant reviews in ``tags.choose`` (F-ARTIST-VARIANTS ARTIST-VARIANTS-10 .. -14,
-12a .. -12e), on FakeBackend through the worker."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from rifferr.appdb import AppJournal, AppLanes
from rifferr.backends.base import RUN_MARKER
from rifferr.choice_memory import load_memory
from rifferr.core.artist_variants import FuzzyRules, VariantRules
from rifferr.core.changeset import ChangeSet, ChangeSource, FieldChange, TargetChange, TargetRef
from rifferr.core.choices import ChoiceReview
from rifferr.core.ids import new_ulid
from rifferr.core.selection import Selection
from rifferr.engine import Lane, StepTypeRegistry
from rifferr.engine.choices import ChoiceDecisionError
from rifferr.steps.library_move import LibraryMoveStep
from rifferr.steps.review import ReviewStep
from rifferr.steps.tags_choose import TagsChooseParams, TagsChooseStep
from rifferr.worker.process import Worker
from rifferr.worker.protocol import WorkerCommand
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
MOVE_REVIEW = "{id: into, uses: library.move, apply: review, with: {directory: /library}}"


def flow(extra: str = "") -> str:
    return wf(VARIANTS % extra, GENRE, MOVE, AFTER)


def review_flow(extra: str = "") -> str:
    return wf(VARIANTS % extra, GENRE, MOVE_REVIEW, AFTER)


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


async def test_ARTIST_VARIANTS_12h_rename_deferred_until_move_with_accepted(
    h: VariantHarness,
) -> None:
    h.library_album()
    before_path = h.album_named("Old")["_path"]
    h.incoming()
    h.rules.mkdir(exist_ok=True)
    memory = h.rules / "artist-genres.yaml"
    memory.write_text(f"remembered:\n  {OLD}: {{Country: 3}}\n")
    h.backend.add_artist_name(OLD)

    review = await waiting(h, review_flow())
    rename = by_kind(review, "rename")
    assert rename.variant is not None
    assert rename.variant.move_step_id == "into"

    await h.supervisor.decide_choice(review.id, "choose", option=rename.key)
    await h.until(lambda: bool(h.changesets.waiting(run_id=RUN)))
    assert h.state() == "waiting_review"

    # Nothing in the library or memory files has changed yet!
    assert h.album_named("Old")["albumartist"] == OLD
    assert h.album_named("Old")["_path"] == before_path
    assert load_memory(memory) == {OLD: {"Country": 3}}
    assert OLD in h.backend.artist_names().names
    assert NEW not in h.backend.artist_names().names
    assert h.backend.variant_memory().preferred == {}

    # The FileChangeSet waiting at `into` carries the planned pending rename.
    (stored,) = h.changesets.waiting(run_id=RUN)
    cs = stored.changeset
    assert len(cs.variant_renames) == 1
    pending = cs.variant_renames[0]
    assert (pending.old, pending.new, pending.variant_step_id, pending.move_step_id) == (
        OLD,
        NEW,
        "variants",
        "into",
    )
    assert pending.albums == [f"{OLD} - Old"]
    assert len(pending.moves) == 1
    assert pending.move_problems == []
    assert pending.spelling_changed is False
    assert {c.kind for c in pending.carry} == {"remember", "known_name"}

    # Accepting the move executes everything together.
    await h.supervisor.decide(cs.id, accept=True, by="ui")
    await h.until(lambda: h.state() == "succeeded")
    assert h.album_named("Old")["albumartist"] == NEW
    assert f"/{NEW}/" in str(h.album_named("Old")["_path"])
    assert f"/{NEW}/" in str(h.album_named("New")["_path"])
    assert load_memory(memory) == {NEW: {"Country": 3}}
    assert NEW in h.backend.artist_names().names
    assert OLD not in h.backend.artist_names().names
    assert h.backend.variant_memory().preferred == {"merle haggard & the strangers": NEW}


async def test_ARTIST_VARIANTS_12h_reject_or_reopen_before_move_drops_pending_rename(
    tmp_path: Path,
) -> None:
    # 1. Rejecting the FileChangeSet at `into` drops the pending rename with nothing touched.
    h1 = VariantHarness(tmp_path / "reject")
    async with serving(h1):
        h1.library_album()
        before = h1.album_named("Old")["_path"]
        h1.incoming()
        review = await waiting(h1, review_flow())
        await h1.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "rename").key)
        await h1.until(lambda: bool(h1.changesets.waiting(run_id=RUN)))
        (stored,) = h1.changesets.waiting(run_id=RUN)
        await h1.supervisor.decide(stored.changeset.id, accept=False, by="ui")
        await h1.until(lambda: h1.state() == "succeeded")
        assert h1.album_named("Old")["albumartist"] == OLD
        assert h1.album_named("Old")["_path"] == before
        assert h1.backend.variant_memory().preferred == {}
        updated = h1.reviews.get(review.id)
        assert updated is not None
        assert updated.variant_rename_state == "dropped"
    h1.db.close()

    # 2. Reopening back to `variants` while waiting at `into` drops the pending rename.
    h2 = VariantHarness(tmp_path / "reopen")
    async with serving(h2):
        h2.library_album()
        before = h2.album_named("Old")["_path"]
        h2.incoming()
        review = await waiting(h2, review_flow())
        await h2.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "rename").key)
        await h2.until(lambda: bool(h2.changesets.waiting(run_id=RUN)))
        lane = next(iter(AppLanes(h2.db).load(RUN)))
        await h2.supervisor.reopen(
            RUN, lane, "variants", ["variants", "genre", "into", "after"], by="ui"
        )
        await h2.until(lambda: len(h2.reviews.pending(run_id=RUN)) == 1)
        assert h2.album_named("Old")["albumartist"] == OLD
        assert h2.album_named("Old")["_path"] == before
        assert h2.backend.variant_memory().preferred == {}
        old_review = h2.reviews.get(review.id)
        assert old_review is not None
        assert old_review.variant_rename_state == "dropped"
    h2.db.close()


async def test_ARTIST_VARIANTS_12h_batch_deduplication_and_idempotent_apply(
    h: VariantHarness,
) -> None:
    h.library_album()
    h.incoming()
    # Run 1 queues rename OLD -> NEW and waits at `into`.
    review1 = await waiting(h, review_flow())
    await h.supervisor.decide_choice(review1.id, "choose", option=by_kind(review1, "rename").key)
    await h.until(lambda: bool(h.changesets.waiting(run_id=RUN)))

    # Run 2 imports a second album with NEW while Run 1's lane is still open:
    # artist-variants treats OLD as already queued to become NEW and does NOT re-ask.
    run2 = "01RUNVARIANT00000000000002"
    album2 = h.backend.add_album(
        {
            "album": "New 2",
            RUN_MARKER: run2,
            "albumartist": NEW,
            "items": [{"title": "n2", "track": 1}],
        }
    )
    h.backend.album_files(album2.id)
    h.db.submit(
        "main", {"source": review_flow(), "source_name": "wf.yaml", "vars": {}}, run_id=run2
    )
    h.queue.put_nowait(WorkerCommand(kind="start_run", profile="main"))
    await h.until(lambda: bool(h.changesets.waiting(run_id=run2)))
    assert h.reviews.pending(run_id=run2) == []
    (cs2,) = h.changesets.waiting(run_id=run2)
    assert cs2.changeset.variant_renames == []

    # Accepting Run 1 executes the rename; accepting Run 2 moves New 2 cleanly.
    (cs1,) = h.changesets.waiting(run_id=RUN)
    await h.supervisor.decide(cs1.changeset.id, accept=True, by="ui")
    await h.until(lambda: h.state() == "succeeded")
    await h.supervisor.decide(cs2.changeset.id, accept=True, by="ui")
    await h.until(lambda: (j := h.db.job_for_run(run2)) is not None and j.state == "succeeded")
    assert h.album_named("Old")["albumartist"] == NEW
    assert f"/{NEW}/" in str(h.album_named("New 2")["_path"])


async def test_ARTIST_VARIANTS_12h_same_batch_duplicate_rename_not_requeued(
    tmp_path: Path,
) -> None:
    # 1. Deciding one card individually auto-releases another unclaimed card whose only
    #    variant was the same rename; only one pending rename is queued.
    h1 = VariantHarness(tmp_path / "individual")
    async with serving(h1):
        h1.library_album()
        for title in ("New A", "New B"):
            album = h1.backend.add_album(
                {
                    "album": title,
                    RUN_MARKER: RUN,
                    "albumartist": NEW,
                    "items": [{"title": "t", "track": 1}],
                }
            )
            h1.backend.album_files(album.id)
        h1.submit(review_flow())
        await h1.until(lambda: len(h1.reviews.pending(run_id=RUN)) == 2)
        r1, r2 = h1.reviews.pending(run_id=RUN)
        await h1.supervisor.decide_choice(r1.id, "choose", option=by_kind(r1, "rename").key)
        await h1.until(lambda: len(h1.changesets.waiting(run_id=RUN)) == 2)

        u1, u2 = h1.reviews.get(r1.id), h1.reviews.get(r2.id)
        assert u1 is not None
        assert u2 is not None
        assert u1.variant_rename_state == "pending"
        assert u2.state == "skipped"
        assert u2.variant_rename_state is None
        waiting_cs = h1.changesets.waiting(run_id=RUN)
        renaming = [s for s in waiting_cs if s.changeset.variant_renames]
        plain = [s for s in waiting_cs if not s.changeset.variant_renames]
        assert len(renaming) == 1
        assert len(plain) == 1
    h1.db.close()

    # 2. Group decision claiming both cards up-front deduplicates in `_apply_choice`.
    h2 = VariantHarness(tmp_path / "grouped")
    async with serving(h2):
        h2.library_album()
        for title in ("New A", "New B"):
            album = h2.backend.add_album(
                {
                    "album": title,
                    RUN_MARKER: RUN,
                    "albumartist": NEW,
                    "items": [{"title": "t", "track": 1}],
                }
            )
            h2.backend.album_files(album.id)
        h2.submit(review_flow())
        await h2.until(lambda: len(h2.reviews.pending(run_id=RUN)) == 2)
        r1, r2 = h2.reviews.pending(run_id=RUN)
        await h2.supervisor.decide_choice(
            r1.id, "choose", option=by_kind(r1, "rename").key, settle_run=False
        )
        await h2.supervisor.decide_choice(
            r2.id, "choose", option=by_kind(r2, "rename").key, settle_run=False
        )
        await h2.supervisor.settle_run(RUN, "main")
        await h2.until(lambda: len(h2.changesets.waiting(run_id=RUN)) == 2)

        u1, u2 = h2.reviews.get(r1.id), h2.reviews.get(r2.id)
        assert u1 is not None
        assert u2 is not None
        assert u1.state == "chosen"
        assert u2.state == "chosen"
        assert u1.variant_rename_state == "pending"
        assert u2.variant_rename_state is None  # deduplicated
        waiting_cs = h2.changesets.waiting(run_id=RUN)
        renaming = [s for s in waiting_cs if s.changeset.variant_renames]
        plain = [s for s in waiting_cs if not s.changeset.variant_renames]
        assert len(renaming) == 1
        assert len(plain) == 1
    h2.db.close()


async def test_ARTIST_VARIANTS_12h_live_refresh_other_waiting_cards(tmp_path: Path) -> None:
    # 1. Choosing "Use" updates preferred preselection on another waiting card.
    h1 = VariantHarness(tmp_path / "use_refresh")
    h1.backend.variant_rules = VariantRules(equivalent=[[" & ", " and ", " + "]])
    async with serving(h1):
        h1.library_album(OLD, "Old 1")
        h1.library_album("Merle Haggard + The Strangers", "Old 2")
        for title in ("New A", "New B"):
            album = h1.backend.add_album(
                {
                    "album": title,
                    RUN_MARKER: RUN,
                    "albumartist": NEW,
                    "items": [{"title": "t", "track": 1}],
                }
            )
            h1.backend.album_files(album.id)
        h1.submit(review_flow())
        await h1.until(lambda: len(h1.reviews.pending(run_id=RUN)) == 2)
        r1, r2 = h1.reviews.pending(run_id=RUN)
        assert r2.suggested is None
        use_old = next(o for o in r1.options if o.label == f"Use {OLD}")
        await h1.supervisor.decide_choice(r1.id, "choose", option=use_old.key)
        await h1.until(lambda: (r := h1.reviews.get(r2.id)) is not None and r.suggested is not None)
        refreshed = h1.reviews.get(r2.id)
        assert refreshed is not None
        picked = next(o for o in refreshed.options if o.key == refreshed.suggested)
        assert picked.label == f"Use {OLD}"
        assert picked.remembered == 1
    h1.db.close()

    # 2. Choosing "Keep ... rename" for one of two library spellings strips that spelling from
    #    the other waiting card while leaving the remaining unresolved spelling intact.
    h2 = VariantHarness(tmp_path / "partial_rename_refresh")
    other_spelling = "Merle Haggard And The Strangers"
    async with serving(h2):
        h2.library_album(OLD, "Old 1")
        h2.library_album(other_spelling, "Old 2")
        for title in ("New A", "New B"):
            album = h2.backend.add_album(
                {
                    "album": title,
                    RUN_MARKER: RUN,
                    "albumartist": NEW,
                    "items": [{"title": "t", "track": 1}],
                }
            )
            h2.backend.album_files(album.id)
        h2.submit(review_flow())
        await h2.until(lambda: len(h2.reviews.pending(run_id=RUN)) == 2)
        r1, r2 = h2.reviews.pending(run_id=RUN)
        rename_old = next(
            o
            for o in r1.options
            if o.variant and o.variant.kind == "rename" and o.variant.old == OLD
        )
        await h2.supervisor.decide_choice(r1.id, "choose", option=rename_old.key)
        await h2.until(
            lambda: (
                (r := h2.reviews.get(r2.id)) is not None
                and all(OLD not in o.label for o in r.options)
            )
        )
        refreshed = h2.reviews.get(r2.id)
        assert refreshed is not None
        assert refreshed.state == "pending"
        labels = [o.label for o in refreshed.options]
        assert f"Use {OLD}" not in labels
        assert f"Use {other_spelling}" in labels
        assert any(
            o.variant and o.variant.kind == "rename" and o.variant.old == other_spelling
            for o in refreshed.options
        )
    h2.db.close()

    # 3. Choosing "Different artists" auto-releases another waiting card with the same pair.
    h3 = VariantHarness(tmp_path / "different_refresh")
    async with serving(h3):
        h3.library_album()
        for title in ("New A", "New B"):
            album = h3.backend.add_album(
                {
                    "album": title,
                    RUN_MARKER: RUN,
                    "albumartist": NEW,
                    "items": [{"title": "t", "track": 1}],
                }
            )
            h3.backend.album_files(album.id)
        h3.submit(review_flow())
        await h3.until(lambda: len(h3.reviews.pending(run_id=RUN)) == 2)
        r1, r2 = h3.reviews.pending(run_id=RUN)
        await h3.supervisor.decide_choice(r1.id, "choose", option="vd")
        await h3.until(lambda: len(h3.changesets.waiting(run_id=RUN)) == 2)
        u2 = h3.reviews.get(r2.id)
        assert u2 is not None
        assert u2.state == "skipped"
    h3.db.close()


async def test_ARTIST_VARIANTS_12h_read_only_downstream_memory_and_known_name(
    h: VariantHarness,
) -> None:
    h.library_album()
    h.rules.mkdir(exist_ok=True)
    memory = h.rules / "artist-genres.yaml"
    memory.write_text(f"remembered:\n  {OLD}: {{Country: 3}}\n")
    h.backend.add_artist_name(OLD)

    album = h.backend.add_album(
        {
            "album": "New",
            RUN_MARKER: RUN,
            "albumartist": NEW,
            "albumartists": ["Merle Haggard", "The Strangers"],
            "items": [{"title": "n", "track": 1}],
        }
    )
    h.backend.album_files(album.id)
    album_kind = (
        "{id: kind, uses: tags.choose, with: {"
        "query: 'rf_count_albumartists:2.. rf_known_albumartist:0', "
        "options: [{label: Collaboration, actions: [{set: {albumartist: Collaboration}}]}]}}"
    )
    genre_live = (
        "{id: genre, uses: tags.choose, with: {options: ["
        "{label: Country, actions: [{set: {genre: Country}}]}, "
        "{label: Rock, actions: [{set: {genre: Rock}}]}], "
        "remember: {file: artist-genres.yaml, by: albumartist}}}"
    )
    source = wf(VARIANTS % "", album_kind, genre_live, MOVE_REVIEW, AFTER)
    review = await waiting(h, source)
    await h.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "rename").key)

    # `kind` is skipped (rf_known_albumartist treats NEW as known via OLD without writing file);
    # `genre` opens with Country preselected from OLD's 3 remembered decisions.
    await h.until(lambda: any(r.step_id == "genre" for r in h.reviews.pending(run_id=RUN)))
    assert OLD in h.backend.artist_names().names
    assert NEW not in h.backend.artist_names().names
    assert load_memory(memory) == {OLD: {"Country": 3}}

    (genre_review,) = [r for r in h.reviews.pending(run_id=RUN) if r.step_id == "genre"]
    country = next(o for o in genre_review.options if o.label == "Country")
    assert genre_review.suggested == country.key
    assert country.remembered == 3
    assert genre_review.remember is not None
    assert genre_review.remember.total == 3

    await h.supervisor.decide_choice(genre_review.id, "choose", option=country.key)
    await h.until(lambda: bool(h.changesets.waiting(run_id=RUN)))
    # Before `into` is accepted, OLD's 3 stay under OLD and the new choice is under NEW.
    assert load_memory(memory) == {OLD: {"Country": 3}, NEW: {"Country": 1}}

    (stored,) = h.changesets.waiting(run_id=RUN)
    await h.supervisor.decide(stored.changeset.id, accept=True, by="ui")
    await h.until(lambda: h.state() == "succeeded")
    # Carrying merges OLD's 3 onto NEW's 1 -> 4, and moves known name.
    assert load_memory(memory) == {NEW: {"Country": 4}}
    assert NEW in h.backend.artist_names().names
    assert OLD not in h.backend.artist_names().names


async def test_LIBRARY_MOVE_20_spelling_changed_detected_on_plan_and_replan(
    h: VariantHarness,
) -> None:
    h.library_album()
    h.incoming()
    review = await waiting(h, review_flow())
    await h.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "rename").key)
    await h.until(lambda: bool(h.changesets.waiting(run_id=RUN)))
    (stored,) = h.changesets.waiting(run_id=RUN)
    assert stored.changeset.variant_renames[0].spelling_changed is False

    # Simulate an edit to albumartist (e.g. from Tag Grid / manual edit while waiting at `into`).
    aid = album_id(h, "New")
    manual = ChangeSet(
        id=new_ulid(),
        profile="main",
        run_id=None,
        step_id=None,
        source=ChangeSource(kind="manual", name="tag-grid"),
        created_at=h.now,
        targets=[
            TargetChange(
                target=TargetRef(scope="album", id=aid),
                changes=[FieldChange(field="albumartist", old=NEW, new="Collaboration")],
            )
        ],
    )
    await h.supervisor.apply_manual("main", [manual], by="ui")
    await h.until(
        lambda: (
            (s := h.changesets.get(stored.changeset.id)) is not None
            and bool(s.changeset.variant_renames)
            and s.changeset.variant_renames[0].spelling_changed
        )
    )
    refreshed = h.changesets.get(stored.changeset.id)
    assert refreshed is not None
    pending = refreshed.changeset.variant_renames[0]
    assert pending.spelling_changed is True
    assert pending.current_value == "Collaboration"
    assert pending.variant_step_id == "variants"


async def test_LIBRARY_MOVE_20_rename_problem_blocks_accept(h: VariantHarness) -> None:
    h.library_album()
    before_old = h.album_named("Old")["_path"]
    h.incoming()
    review = await waiting(h, review_flow())
    await h.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "rename").key)
    await h.until(lambda: bool(h.changesets.waiting(run_id=RUN)))
    (stored,) = h.changesets.waiting(run_id=RUN)

    # Move the library album outside `/library` before `into` is accepted.
    old_id = album_id(h, "Old")
    old_album = next(a for a in h.backend._albums if a.id == old_id)  # pyright: ignore[reportPrivateUsage]
    old_album.path = "/elsewhere/Old"
    old_album.fields["path"] = "/elsewhere/Old"
    old_album.items[0].path = "/elsewhere/Old/1 t.flac"
    h.backend.album_files(old_id)

    job_id = await h.supervisor.decide(stored.changeset.id, accept=True, by="ui")
    await h.until(
        lambda: (j := h.db.job(job_id)) is not None and j.state in ("succeeded", "failed")
    )
    job = h.db.job(job_id)
    assert job is not None
    assert job.state == "failed"
    assert job.error is not None
    assert "outside the library folder" in job.error
    # Neither album moved or changed tags!
    assert h.album_named("Old")["albumartist"] == OLD
    assert str(h.album_named("New")["_path"]).startswith("/fake/")
    assert before_old != "/elsewhere/Old/1 t.flac"


async def test_LIBRARY_MOVE_20_unified_undo_at_move_reverts_everything(
    tmp_path: Path,
) -> None:
    # 1. Reopening at `into` reverts library rename + folder moves + album move + memories,
    #    and restores the pending rename so `into` sees it again!
    h1 = VariantHarness(tmp_path / "reopen_move")
    async with serving(h1):
        h1.library_album()
        before_old = h1.album_named("Old")["_path"]
        h1.incoming()
        h1.rules.mkdir(exist_ok=True)
        memory = h1.rules / "artist-genres.yaml"
        memory.write_text(f"remembered:\n  {OLD}: {{Country: 3}}\n")
        h1.backend.add_artist_name(OLD)
        review = await waiting(h1, review_flow())
        await h1.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "rename").key)
        await h1.until(lambda: bool(h1.changesets.waiting(run_id=RUN)))
        (stored,) = h1.changesets.waiting(run_id=RUN)
        await h1.supervisor.decide(stored.changeset.id, accept=True, by="ui")
        await h1.until(lambda: h1.state() == "succeeded")
        assert h1.album_named("Old")["albumartist"] == NEW

        lane = next(iter(AppLanes(h1.db).load(RUN)))
        await h1.supervisor.reopen(RUN, lane, "into", ["into", "after"], by="ui")
        await h1.until(lambda: bool(h1.changesets.waiting(run_id=RUN)))
        assert h1.album_named("Old")["albumartist"] == OLD
        assert h1.album_named("Old")["_path"] == before_old
        assert str(h1.album_named("New")["_path"]).startswith("/fake/")
        assert load_memory(memory) == {OLD: {"Country": 3}}
        assert OLD in h1.backend.artist_names().names
        assert NEW not in h1.backend.artist_names().names
        assert h1.backend.variant_memory().preferred == {}
        # The pending rename is re-attached to the new waiting move!
        (re_stored,) = h1.changesets.waiting(run_id=RUN)
        assert len(re_stored.changeset.variant_renames) == 1
    h1.db.close()

    # 2. Single journal-entry undo on the `into` FileChangeSet reverts everything as one unit.
    h2 = VariantHarness(tmp_path / "entry_undo")
    async with serving(h2):
        h2.library_album()
        before_old = h2.album_named("Old")["_path"]
        h2.incoming()
        h2.rules.mkdir(exist_ok=True)
        memory = h2.rules / "artist-genres.yaml"
        memory.write_text(f"remembered:\n  {OLD}: {{Country: 3}}\n")
        h2.backend.add_artist_name(OLD)
        review = await waiting(h2, review_flow())
        await h2.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "rename").key)
        await h2.until(lambda: bool(h2.changesets.waiting(run_id=RUN)))
        (stored,) = h2.changesets.waiting(run_id=RUN)
        await h2.supervisor.decide(stored.changeset.id, accept=True, by="ui")
        await h2.until(lambda: h2.state() == "succeeded")

        (entry,) = AppJournal(h2.db).for_changeset(stored.changeset.id)
        undo_job = await h2.supervisor.undo(entry_id=entry.id, by="ui")
        await h2.until(
            lambda: (j := h2.db.job(undo_job)) is not None and j.state in ("succeeded", "failed")
        )
        job = h2.db.job(undo_job)
        assert job is not None
        assert job.state == "succeeded", job.error
        assert h2.album_named("Old")["albumartist"] == OLD
        assert h2.album_named("Old")["_path"] == before_old
        assert str(h2.album_named("New")["_path"]).startswith("/fake/")
        assert load_memory(memory) == {OLD: {"Country": 3}}
        assert OLD in h2.backend.artist_names().names
        assert NEW not in h2.backend.artist_names().names
        assert h2.backend.variant_memory().preferred == {}
    h2.db.close()


async def test_LIBRARY_MOVE_20a_in_place_album_still_queues_the_rename(
    h: VariantHarness,
) -> None:
    h.library_album()
    before_old = h.album_named("Old")["_path"]
    h.library_album(NEW, "New", **{RUN_MARKER: RUN})  # already where `into` would put it
    review = await waiting(h, review_flow())
    await h.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "rename").key)
    await h.until(lambda: bool(h.changesets.waiting(run_id=RUN)))
    (stored,) = h.changesets.waiting(run_id=RUN)
    assert stored.changeset.files == []
    assert stored.changeset.targets == []
    assert len(stored.changeset.variant_renames) == 1
    assert h.album_named("Old")["albumartist"] == OLD  # nothing runs before accept

    await h.supervisor.decide(stored.changeset.id, accept=True, by="ui")
    await h.until(lambda: h.state() == "succeeded")
    assert h.album_named("Old")["albumartist"] == NEW
    assert h.album_named("Old")["_path"] != before_old  # its folder moved
    assert len(AppJournal(h.db).for_changeset(stored.changeset.id)) == 1


async def test_LIBRARY_MOVE_20a_rename_that_plans_to_nothing_refuses_accept(
    h: VariantHarness,
) -> None:
    h.library_album()
    h.library_album(NEW, "New", **{RUN_MARKER: RUN})
    review = await waiting(h, review_flow())
    await h.supervisor.decide_choice(review.id, "choose", option=by_kind(review, "rename").key)
    await h.until(lambda: bool(h.changesets.waiting(run_id=RUN)))
    (stored,) = h.changesets.waiting(run_id=RUN)

    old = next(a for a in h.backend._albums if a.id == album_id(h, "Old"))  # pyright: ignore[reportPrivateUsage]
    old.fields["albumartist"] = NEW  # renamed by hand while the card waited
    job_id = await h.supervisor.decide(stored.changeset.id, accept=True, by="ui")
    await h.until(
        lambda: (j := h.db.job(job_id)) is not None and j.state in ("succeeded", "failed")
    )
    job = h.db.job(job_id)
    assert job is not None
    assert job.state == "failed"
    assert "nothing left to move or rename" in (job.error or "")
    assert h.changesets.get(stored.changeset.id).state == "proposed"  # type: ignore[union-attr]

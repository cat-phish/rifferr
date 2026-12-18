"""Remembered choices and current values in ``tags.choose`` (F-CHOICE-MEMORY
CHOICE-MEMORY-1 to -6, -8a)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from rifferr.ai.base import TaskContext
from rifferr.ai.tasks.choice_suggest import ChoiceSuggestTask
from rifferr.appdb import AppLanes
from rifferr.choice_memory import favourite, load_memory, lookup, record
from rifferr.core.choices import ChoiceSuggestInput
from rifferr.steps.tags_choose import TagsChooseParams
from tests.conftest import wf
from tests.worker.test_gates import RUN, serving
from tests.worker.test_tags_choose import AFTER, RULES, ChooseHarness, waiting


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[ChooseHarness]:
    harness = ChooseHarness(tmp_path)
    async with serving(harness):
        yield harness
    harness.db.close()


STEP = (
    "{id: bucket, uses: tags.choose, with: {options_from: genres.yaml, rank_by: subgenres, "
    "custom: [genres]%s}}"
)
REMEMBER = ", remember: {file: artist-genres.yaml, by: albumartist%s}"


def bucket(extra: str = "") -> str:
    return wf(STEP % extra, AFTER)


def remembering(extra: str = "", when: str = "") -> str:
    return bucket(REMEMBER % when + extra)


def album(
    h: ChooseHarness, genres: list[str], *subgenres: str, artist: str = "Post Malone"
) -> None:
    h.backend.field_types["subgenres"] = list
    h.album_with(
        "G", [{"title": "a"}], subgenres=list(subgenres), genres=genres, albumartist=artist
    )
    h.rules.mkdir(exist_ok=True)
    (h.rules / "genres.yaml").write_text(RULES)


def memory_file(h: ChooseHarness) -> Path:
    return h.rules / "artist-genres.yaml"


def remember(h: ChooseHarness, text: str) -> None:
    h.rules.mkdir(exist_ok=True)
    memory_file(h).write_text(text)


# -- CHOICE-MEMORY-1, -2: the current value ------------------------------------------


async def test_CHOICE_MEMORY_1_offer_unchanged_marks_the_current_option(h: ChooseHarness) -> None:
    album(h, ["Rock"], "Punk")
    review = await waiting(h, bucket(", offer_unchanged: true"))
    (rock,) = review.options
    assert (rock.label, rock.current, rock.preview) == ("Rock", True, [])
    assert review.suggested == rock.key


async def test_CHOICE_MEMORY_1_without_it_the_current_option_is_left_out(
    h: ChooseHarness,
) -> None:
    album(h, ["Rock"], "Punk")
    review = await waiting(h, bucket())
    assert review.options == []  # only the custom fields are left


async def test_CHOICE_MEMORY_1_choosing_current_changes_nothing_and_goes_on(
    h: ChooseHarness,
) -> None:
    album(h, ["Rock"], "Punk")
    review = await waiting(h, bucket(", offer_unchanged: true"))
    await h.supervisor.decide_choice(review.id, "choose", option=review.options[0].key)
    await h.until(lambda: h.state() == "succeeded")
    assert h.changesets.for_run(RUN) == []
    assert h.fields("G")["genres"] == ["Rock"]
    assert h.logs()[-1] == "after choose"


async def test_CHOICE_MEMORY_2_only_current_options_count_as_none_for_when_none(
    h: ChooseHarness,
) -> None:
    album(h, ["Rock"], "Punk")
    h.submit(bucket(", offer_unchanged: true, when_none: skip"))
    await h.until(lambda: h.state() == "succeeded")
    assert h.reviews.pending(run_id=RUN) == []


# -- CHOICE-MEMORY-3, -4: remembering ------------------------------------------------


def test_CHOICE_MEMORY_3_the_file_stays_under_rules() -> None:
    base = {"options_from": "g.yaml", "rank_by": "subgenres", "custom": ["genres"]}
    with pytest.raises(ValidationError):
        TagsChooseParams.model_validate(base | {"remember": {"file": "../x.yaml"}})
    grouped = base | {"group_by": "albumartist", "remember": {"file": "m.yaml"}}
    params = TagsChooseParams.model_validate(grouped)
    assert params.remember is not None
    assert params.remember.by is None  # falls back to group_by


async def test_CHOICE_MEMORY_4_a_choice_is_counted_and_moved_last(h: ChooseHarness) -> None:
    album(h, [], "Trap")
    remember(h, "# mine\nremembered:\n  Post Malone: {Rock: 1, Hip Hop: 1}\n")
    review = await waiting(h, remembering())
    rock = next(o for o in review.options if o.label == "Rock")
    await h.supervisor.decide_choice(review.id, "choose", option=rock.key)
    await h.until(lambda: h.state() == "succeeded")
    text = memory_file(h).read_text()
    assert text.startswith("# mine")
    assert load_memory(memory_file(h)) == {"Post Malone": {"Hip Hop": 1, "Rock": 2}}
    stored = h.reviews.get(review.id)
    assert stored is not None
    assert stored.remembered == "Rock"


async def test_CHOICE_MEMORY_4_a_custom_value_is_remembered_by_its_value(
    h: ChooseHarness,
) -> None:
    album(h, [], "Trap")
    review = await waiting(h, remembering())
    await h.supervisor.decide_choice(
        review.id, "choose", option="custom", values={"genres": ["Hip Hop"]}
    )
    await h.until(lambda: h.state() == "succeeded")
    assert load_memory(memory_file(h)) == {"Post Malone": {"Hip Hop": 1}}


async def test_CHOICE_MEMORY_4_skip_remembers_nothing(h: ChooseHarness) -> None:
    album(h, [], "Punk")
    review = await waiting(h, remembering())
    await h.supervisor.decide_choice(review.id, "skip")
    await h.until(lambda: h.state() == "succeeded")
    assert not memory_file(h).exists()


async def test_CHOICE_MEMORY_3_albums_outside_when_are_not_remembered(h: ChooseHarness) -> None:
    album(h, [], "Punk", artist="Split")
    review = await waiting(h, remembering(when=", when: '^albumartist:Split'"))
    assert review.remember is None
    await h.supervisor.decide_choice(review.id, "choose", option=review.options[0].key)
    await h.until(lambda: h.state() == "succeeded")
    assert not memory_file(h).exists()


async def test_CHOICE_MEMORY_3_when_defaults_to_group_when(h: ChooseHarness) -> None:
    album(h, [], "Punk", artist="Split")
    review = await waiting(h, remembering(", group_when: '^albumartist:Split'"))
    assert (review.remember, review.grouped) == (None, False)


async def test_CHOICE_MEMORY_3_an_explicit_when_beats_group_when(h: ChooseHarness) -> None:
    album(h, [], "Punk", artist="Split")
    review = await waiting(
        h, remembering(", group_when: '^albumartist:Split'", when=", when: 'albumartist:Split'")
    )
    assert review.remember is not None


async def test_CHOICE_MEMORY_4_undo_from_here_takes_the_count_back(h: ChooseHarness) -> None:
    album(h, [], "Punk")
    review = await waiting(h, remembering())
    await h.supervisor.decide_choice(review.id, "choose", option=review.options[0].key)
    await h.until(lambda: h.state() == "succeeded")
    assert load_memory(memory_file(h)) == {"Post Malone": {"Rock": 1}}
    (lane,) = AppLanes(h.db).load(RUN)
    await h.supervisor.reopen(RUN, lane, "bucket", ["bucket"], by="ui")
    await h.until(lambda: h.state() == "waiting_review")
    assert load_memory(memory_file(h)) == {}
    stored = h.reviews.get(review.id)
    assert stored is not None
    assert stored.remembered is None


async def test_CHOICE_MEMORY_4_undoing_the_run_takes_the_count_back(h: ChooseHarness) -> None:
    album(h, [], "Punk")
    remember(h, "remembered:\n  Post Malone: {Rock: 2}\n")
    review = await waiting(h, remembering())
    await h.supervisor.decide_choice(review.id, "choose", option=review.options[0].key)
    await h.until(lambda: h.state() == "succeeded")
    assert load_memory(memory_file(h)) == {"Post Malone": {"Rock": 3}}
    await h.supervisor.undo(run_id=RUN)
    await h.until(lambda: load_memory(memory_file(h)) == {"Post Malone": {"Rock": 2}})


# -- CHOICE-MEMORY-5, -6: suggesting -------------------------------------------------


async def test_CHOICE_MEMORY_5_every_remembered_option_the_most_counted_preselected(
    h: ChooseHarness,
) -> None:
    album(h, [], "Punk")  # the rules suggest Rock
    remember(h, "remembered:\n  post malone: {Country: 1, Hip Hop: 5}\n")  # -6: any case
    review = await waiting(h, remembering())
    by_label = {o.label: o for o in review.options}
    assert {k: o.remembered for k, o in by_label.items()} == {
        "Rock": 0,
        "Country": 1,
        "Hip Hop": 5,
    }
    assert review.suggested == by_label["Hip Hop"].key
    # labels no option offers become their value set in the remembered field
    assert by_label["Hip Hop"].actions == [{"set": {"genres": ["Hip Hop"]}}]
    assert review.remember is not None
    assert (review.remember.value, review.remember.total) == ("Post Malone", 6)


async def test_CHOICE_MEMORY_5_a_tie_goes_to_the_most_recent(h: ChooseHarness) -> None:
    album(h, [], "Punk")
    remember(h, "remembered:\n  Post Malone: {Electronic: 2, Rock: 2}\n")
    review = await waiting(h, remembering())
    chosen = next(o for o in review.options if o.key == review.suggested)
    assert chosen.label == "Rock"
    electronic = next(o for o in review.options if o.label == "Electronic")
    assert electronic.rule  # a rules-file label keeps the rule's actions


async def test_CHOICE_MEMORY_5_a_remembered_current_value_is_offered(h: ChooseHarness) -> None:
    album(h, ["Country"], "Country")
    remember(h, "remembered:\n  Post Malone: {Country: 3}\n")
    review = await waiting(h, remembering())
    (country,) = [o for o in review.options if o.label == "Country"]
    assert (country.current, country.remembered) == (True, 3)
    assert review.suggested == country.key


def test_CHOICE_MEMORY_6_file_helpers(tmp_path: Path) -> None:
    path = tmp_path / "rules" / "m.yaml"
    assert load_memory(path) == {}  # a missing file remembers nothing
    record(path, "A", "Rock", +1)
    record(path, "a", "Pop", +1)  # same value, any case
    record(path, "A", "Rock", +1)
    counts = lookup(load_memory(path), "A")
    assert counts == {"Pop": 1, "Rock": 2}
    assert list(counts) == ["Pop", "Rock"]  # the last choice is last
    assert favourite({"Pop": 2, "Rock": 2}) == "Rock"
    assert favourite({"Pop": 3, "Rock": 2}) == "Pop"
    record(path, "A", "Pop", -1)
    record(path, "A", "Rock", -2)
    assert load_memory(path) == {}


# -- CHOICE-MEMORY-8a: the AI hears about earlier choices ----------------------------


def test_CHOICE_MEMORY_8a_the_prompt_lists_earlier_choices() -> None:
    task = ChoiceSuggestTask()
    inp = ChoiceSuggestInput(
        album="Post Malone - Austin",
        custom=["genres"],
        remembered={"Hip Hop": 5, "Country": 1},
        remembered_by="albumartist",
    )
    _, user = task.build(inp, TaskContext())
    assert "earlier choices for albums with the same albumartist: Hip Hop 5, Country 1" in user
    assert "earlier choices for the same albumartist" in task.sends(inp)
    _, plain = task.build(inp.model_copy(update={"remembered": {}}), TaskContext())
    assert "earlier choices" not in plain


async def test_CHOICE_MEMORY_9_the_review_carries_the_grouping_default(h: ChooseHarness) -> None:
    album(h, [], "Punk")
    review = await waiting(h, bucket(", group_by: albumartist, group_default: true"))
    assert review.group_default


async def test_CHOICE_MEMORY_5a_live_refresh_pending_remember_cards(h: ChooseHarness) -> None:
    album(h, [], "Punk", "Rock", artist="Merle Haggard")
    album(h, [], "Punk", "Rock", artist="Merle Haggard")
    h.submit(remembering())
    await h.until(lambda: len(h.reviews.pending(run_id=RUN)) == 2)
    r1, r2 = h.reviews.pending(run_id=RUN)
    assert r2.remember is not None
    assert r2.remember.total == 0
    rock = next(o for o in r1.options if o.label == "Rock")
    await h.supervisor.decide_choice(r1.id, "choose", option=rock.key)
    await h.until(
        lambda: (
            (r := h.reviews.get(r2.id)) is not None
            and r.remember is not None
            and r.remember.total == 1
        )
    )
    refreshed = h.reviews.get(r2.id)
    assert refreshed is not None
    assert refreshed.remember is not None
    assert refreshed.remember.total == 1
    picked = next(o for o in refreshed.options if o.key == refreshed.suggested)
    assert picked.label == "Rock"
    assert picked.remembered == 1


def test_CHOICE_MEMORY_4_cached_files_see_every_write(tmp_path: Path) -> None:
    """Rules and memory files are parsed once per (mtime, size), and each write through
    Rifferr is seen by the next load even when the file's stamp would not change."""
    from rifferr.choice_rules import append_rule, load_rules

    memory = tmp_path / "remember.yaml"
    assert load_memory(memory) == {}
    record(memory, "Post Malone", "Hip Hop", 1)
    loaded = load_memory(memory)
    assert loaded == {"Post Malone": {"Hip Hop": 1}}
    loaded["Post Malone"]["Hip Hop"] = 99  # a caller's change never reaches the cache
    record(memory, "Post Malone", "Hip Hop", 1)
    assert load_memory(memory) == {"Post Malone": {"Hip Hop": 2}}

    rules = tmp_path / "genres.yaml"
    rules.write_text("target: genre\nrules: []\n")
    assert load_rules(rules).rules == []
    append_rule(rules, "Rock", None, "genre", "Rock")
    assert [r.label for r in load_rules(rules).rules] == ["Rock"]


async def test_REVIEW_POLISH_6_a_remembered_favourite_highlights_no_suggest_when(
    h: ChooseHarness,
) -> None:
    h.album_with("V", [{"title": "a"}], albumartist="X", media="Vinyl", label="Sub Pop")
    remember(h, "remembered:\n  X: {Label: 3}\n")
    options = (
        "{label: Media, suggest: {when: 'media:Vinyl'}, actions: [{set: {comments: m}}]}, "
        "{label: Label, suggest: {when: 'label:Sub'}, actions: [{set: {comments: l}}]}"
    )
    step = (
        "{id: pick, uses: tags.choose, with: {show: [label, media], options: [%s], "
        "remember: {file: artist-genres.yaml, by: albumartist}}}"
    )
    review = await waiting(h, wf(step % options, AFTER))
    assert review.suggested == "o1"  # chosen by memory, not by o1's suggest.when
    assert review.matched_shown == []

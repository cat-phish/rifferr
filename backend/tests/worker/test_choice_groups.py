"""Grouped choice decisions and matching tracks in the worker (F-CHOICE-GROUPS
CHOICE-GROUPS-1, -6 to -8, -12, -13)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from rifferr.choice_rules import load_rules
from rifferr.core.choices import MATCHED_TRACKS_MAX
from rifferr.profile_store import config_root
from rifferr.steps.tags_choose import TagsChooseParams
from tests.conftest import wf
from tests.worker.test_gates import RUN, serving
from tests.worker.test_tags_choose import AFTER, RULES, ChooseHarness, bucket


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[ChooseHarness]:
    harness = ChooseHarness(tmp_path)
    async with serving(harness):
        yield harness
    harness.db.close()


def genre_albums(h: ChooseHarness, *albums: tuple[str, str, list[str]]) -> None:
    h.backend.field_types["subgenres"] = list
    for name, artist, subgenres in albums:
        h.album_with(name, [{"title": "a"}], albumartist=artist, subgenres=subgenres, genres=[])
    h.rules.mkdir(exist_ok=True)
    (h.rules / "genres.yaml").write_text(RULES)


async def waiting_all(h: ChooseHarness, source: str, count: int) -> list[Any]:
    h.submit(source)
    await h.until(lambda: h.state() == "waiting_review")
    assert len(h.reviews.pending(run_id=RUN)) == count
    return sorted(h.reviews.pending(run_id=RUN), key=lambda r: r.album or "")


# -- CHOICE-GROUPS-1: the group value is stored with the review ------------------------


async def test_CHOICE_GROUPS_1_group_value_is_stored_with_the_review(h: ChooseHarness) -> None:
    genre_albums(h, ("A", "Bad Religion", ["Punk"]), ("B", "", ["Techno"]))
    a, b = await waiting_all(h, bucket(", group_by: albumartist"), 2)
    assert (a.group_by, a.group_value, a.album) == ("albumartist", "Bad Religion", "A")
    assert b.group_value is None  # empty forms its own group (CHOICE-GROUPS-3)


async def test_CHOICE_GROUPS_1_group_by_another_field(h: ChooseHarness) -> None:
    h.backend.field_types["subgenres"] = list
    h.album_with("A", [{"title": "a"}], label="Epitaph", subgenres=["Punk"], genres=[])
    h.rules.mkdir(exist_ok=True)
    (h.rules / "genres.yaml").write_text(RULES)
    (review,) = await waiting_all(h, bucket(", group_by: label"), 1)
    assert (review.group_by, review.group_value) == ("label", "Epitaph")


async def test_REVIEW_POLISH_1_no_group_by_stores_none(h: ChooseHarness) -> None:
    genre_albums(h, ("A", "Bad Religion", ["Punk"]))
    (review,) = await waiting_all(h, bucket(), 1)
    assert (review.group_by, review.group_value) == (None, None)


def test_CHOICE_GROUPS_1_group_by_another_field_param() -> None:
    assert TagsChooseParams.model_validate(
        {"custom": ["genres"], "group_by": "label"}
    ).group_by == ("label")


# -- CHOICE-GROUPS-15/16: group_when keeps albums out of groups -----------------------


def profile_group_when(query: str) -> None:
    path = config_root() / "profiles" / "main" / "profile.yaml"
    path.write_text(path.read_text() + f"choices:\n  group_when: '{query}'\n")


def kinds(h: ChooseHarness) -> None:
    genre_albums(h, ("B", "Bad Religion", ["Punk"]))
    h.album_with(
        "A", [{"title": "a"}], albumartist="Collaboration", albumkind="collab",
        subgenres=["Punk"], genres=[],
    )  # fmt: skip


async def test_CHOICE_GROUPS_15_a_step_query_stores_unmatched_albums_ungrouped(
    h: ChooseHarness,
) -> None:
    kinds(h)
    a, b = await waiting_all(h, bucket(", group_by: albumartist, group_when: '^albumkind::.'"), 2)
    assert (a.grouped, a.group_value) == (False, "Collaboration")
    assert b.grouped is True


async def test_CHOICE_GROUPS_15_the_profile_default_applies(h: ChooseHarness) -> None:
    kinds(h)
    profile_group_when("^albumkind::.")
    a, b = await waiting_all(h, bucket(), 2)
    assert (a.grouped, b.grouped) == (False, True)


async def test_CHOICE_GROUPS_15_the_step_overrides_the_profile(h: ChooseHarness) -> None:
    kinds(h)
    profile_group_when("^albumkind::.")
    a, b = await waiting_all(h, bucket(", group_when: 'albumartist:Bad'"), 2)
    assert (a.grouped, b.grouped) == (False, True)


async def test_CHOICE_GROUPS_15_an_empty_step_value_turns_the_default_off(
    h: ChooseHarness,
) -> None:
    kinds(h)
    profile_group_when("^albumkind::.")
    a, b = await waiting_all(h, bucket(", group_when: ''"), 2)
    assert (a.grouped, b.grouped) == (True, True)


async def test_CHOICE_GROUPS_15_no_group_when_groups_everything(h: ChooseHarness) -> None:
    kinds(h)
    a, b = await waiting_all(h, bucket(), 2)
    assert (a.grouped, b.grouped) == (True, True)


async def test_CHOICE_GROUPS_16_a_bad_query_fails_the_album(h: ChooseHarness) -> None:
    kinds(h)
    h.submit(bucket(", group_when: 'bare'"))
    await h.until(lambda: h.state() == "failed")
    assert "bare" in " ".join(str(e.data) for e in h.events())


# -- CHOICE-GROUPS-6: grouped decisions run per album -----------------------------------


async def test_CHOICE_GROUPS_6_grouped_rationale_names_the_field(h: ChooseHarness) -> None:
    genre_albums(h, ("A", "Bad Religion", ["Punk"]))
    (review,) = await waiting_all(h, bucket(), 1)
    (rock,) = [o for o in review.options if o.label == "Rock"]
    await h.supervisor.decide_choice(
        review.id, "choose", option=rock.key, by="ui", grouped_by="albumartist"
    )
    await h.until(lambda: h.state() == "succeeded")
    (applied,) = h.changesets.for_run(RUN, "applied")
    assert applied.changeset.rationale == "Rock (chosen in review, grouped by albumartist)"
    assert h.fields("A")["genres"] == ["Rock"]


async def test_CHOICE_GROUPS_6_an_album_without_the_option_runs_its_actions(
    h: ChooseHarness,
) -> None:
    genre_albums(h, ("A", "Bad Religion", ["Techno"]))
    (review,) = await waiting_all(h, bucket(), 1)
    assert "Rock" not in [o.label for o in review.options]
    await h.supervisor.decide_choice(
        review.id,
        "choose",
        option="Rock",
        borrowed=("Rock", [{"set": {"genres": ["Rock"]}}]),
        grouped_by="albumartist",
    )
    await h.until(lambda: h.state() == "succeeded")
    assert h.fields("A")["genres"] == ["Rock"]


async def test_CHOICE_GROUPS_6_an_album_the_option_does_not_change_gets_no_changeset(
    h: ChooseHarness,
) -> None:
    genre_albums(h, ("A", "Bad Religion", ["Punk"]))
    h.backend.add_album({"album": "Z"})  # keeps the step's album selection non-trivial
    (review,) = await waiting_all(h, bucket(), 1)
    await h.supervisor.decide_choice(
        review.id,
        "choose",
        option="Electronic",
        borrowed=("Electronic", [{"set": {"genres": []}}]),
    )
    await h.until(lambda: h.state() == "succeeded")
    assert h.changesets.for_run(RUN, "applied") == []
    stored = h.reviews.get(review.id)
    assert stored is not None
    assert (stored.state, stored.changeset_id) == ("chosen", None)


# -- CHOICE-GROUPS-8: learn once from the union -----------------------------------------


async def test_CHOICE_GROUPS_8_learn_adds_one_rule_from_the_union(h: ChooseHarness) -> None:
    genre_albums(h, ("A", "Slowdive", ["Shoegaze"]), ("B", "Slowdive", ["Dream Pop", "Shoegaze"]))
    a, b = await waiting_all(h, bucket(", learn: true"), 2)
    values = {"genres": ["Dreamgaze"]}
    await h.supervisor.decide_choice(
        a.id, "choose", option="custom", values=values, learn_unmatched=["Shoegaze", "Dream Pop"]
    )
    await h.supervisor.decide_choice(b.id, "choose", option="custom", values=values, learn=False)
    await h.until(lambda: h.state() == "succeeded")
    learned = [r for r in load_rules(h.rules / "genres.yaml").rules if r.label == "Dreamgaze"]
    assert len(learned) == 1
    assert learned[0].when == "'subgenres::^Shoegaze$|^Dream Pop$'"
    assert h.fields("A")["genres"] == h.fields("B")["genres"] == ["Dreamgaze"]


# -- CHOICE-GROUPS-12, -13: matching tracks ---------------------------------------------

HOLIDAY = (
    "{id: holiday, uses: tags.choose, with: {query: 'rf_xmas:1..', show: [genres], "
    "show_tracks: %s, options: [{label: Christmas, actions: [{set: {genres: [Christmas]}}]}], "
    "custom: [genres]}}"
)


def holiday(show_tracks: str) -> str:
    return wf(HOLIDAY % show_tracks, AFTER)


def xmas_album(h: ChooseHarness, titles: list[str], name: str = "X") -> None:
    h.backend.fact_queries = {"xmas": "title::(?i)christmas|sleigh", "spooky": "title::(?i)spooky"}
    h.album_with(
        name,
        [{"title": t, "track": n} for n, t in enumerate(titles, 1)],
        albumartist="Bad Religion",
        genres=["Punk"],
    )


async def test_CHOICE_GROUPS_12_facts_list_the_matching_tracks(h: ChooseHarness) -> None:
    xmas_album(h, ["American Jesus", "Sleigh Ride", "Spooky Christmas"])
    (review,) = await waiting_all(h, holiday("{facts: [xmas, spooky]}"), 1)
    assert [(t.label, t.facts) for t in review.matched_tracks] == [
        ("2. Sleigh Ride", ["xmas"]),
        ("3. Spooky Christmas", ["xmas", "spooky"]),
    ]
    assert (review.matched_all, review.matched_more, review.matched_facts) == (
        False,
        0,
        ["xmas", "spooky"],
    )


async def test_CHOICE_GROUPS_12_every_track_matching_says_all(h: ChooseHarness) -> None:
    xmas_album(h, ["Christmas A", "Christmas B"])
    (review,) = await waiting_all(h, holiday("{facts: [xmas]}"), 1)
    assert review.matched_all


async def test_CHOICE_GROUPS_12_a_query_lists_tracks_without_fact_names(h: ChooseHarness) -> None:
    xmas_album(h, ["Sleigh Ride", "Other"])
    (review,) = await waiting_all(h, holiday("{query: 'title::Sleigh'}"), 1)
    assert [(t.label, t.facts) for t in review.matched_tracks] == [("1. Sleigh Ride", [])]


async def test_CHOICE_GROUPS_12_the_list_stops_at_the_maximum(h: ChooseHarness) -> None:
    xmas_album(h, [f"Christmas {n}" for n in range(MATCHED_TRACKS_MAX + 3)] + ["Other"])
    (review,) = await waiting_all(h, holiday("{facts: [xmas]}"), 1)
    assert (len(review.matched_tracks), review.matched_more) == (MATCHED_TRACKS_MAX, 3)


async def test_CHOICE_GROUPS_13_an_unknown_fact_fails_the_step(h: ChooseHarness) -> None:
    xmas_album(h, ["Christmas"])
    h.backend.fact_queries = {"xmas": "title::Christmas"}
    h.submit(wf("{id: holiday, uses: tags.choose, with: {show_tracks: {facts: [nope]}, "
                "custom: [genres]}}"))  # fmt: skip
    await h.until(lambda: h.state() == "failed")
    text = " ".join(str(e.data) for e in h.events())
    assert "unknown album fact nope" in text


@pytest.mark.parametrize(
    "show",
    [{}, {"query": "a", "facts": ["x"]}, {"facts": ["x", "x"]}],
)
def test_CHOICE_GROUPS_12_show_tracks_takes_exactly_one_form(show: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"query and facts|unique"):
        TagsChooseParams.model_validate({"custom": ["genres"], "show_tracks": show})

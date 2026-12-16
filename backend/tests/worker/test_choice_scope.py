"""No-change options and album scope in ``tags.choose`` (F-CHOICE-SCOPE CHOICE-SCOPE-1
to -3, -5, -7). The group card's sorting (-4) is tested in ChoiceGroupView.test.tsx."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from rifferr.choice_rules import load_rules
from rifferr.steps.tags_choose import TagsChooseParams
from tests.conftest import wf
from tests.worker.test_gates import RUN, serving
from tests.worker.test_tags_choose import AFTER, ChooseHarness, waiting


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[ChooseHarness]:
    harness = ChooseHarness(tmp_path)
    async with serving(harness):
        yield harness
    harness.db.close()


OPTIONS = (
    "{label: Christmas, suggest: {when: 'rf_share_xmas:50..'}, "
    "actions: [{set: {genres: [Christmas]}}]}, "
    "{label: Tracks, actions: [{scope: item, set: {comments: holiday}}]}, "
    "{label: Not a holiday album, suggest: {when: 'rf_xmas:1..'}, actions: []}"
)
HOLIDAY = (
    "{id: holiday, uses: tags.choose, with: {query: 'rf_xmas:1..', "
    "show_tracks: {facts: [xmas]}, options: [%s]%s}}"
)


def holiday(extra: str = "", options: str = OPTIONS) -> str:
    return wf(HOLIDAY % (options, extra), AFTER)


def xmas_album(h: ChooseHarness, titles: list[str]) -> None:
    h.backend.fact_queries = {"xmas": "title::(?i)christmas|sleigh"}
    h.album_with(
        "X",
        [{"title": t, "track": n} for n, t in enumerate(titles, 1)],
        albumartist="Bad Religion",
        genres=["Punk"],
    )


ONE_OF_FOUR = ["Sleigh Ride", "A", "B", "C"]


# -- CHOICE-SCOPE-1: offered always, preselected by its suggestion ---------------------


async def test_CHOICE_SCOPE_1_no_change_option_is_always_offered(h: ChooseHarness) -> None:
    xmas_album(h, ONE_OF_FOUR)
    review = await waiting(h, holiday())
    assert [o.label for o in review.options] == ["Christmas", "Tracks", "Not a holiday album"]
    none = review.options[-1]
    assert (none.no_change, none.current, none.preview, none.actions) == (True, False, [], [])
    assert review.suggested == none.key  # 1 of 4 tracks is under 50 %


async def test_CHOICE_SCOPE_1_most_tracks_matching_suggests_the_holiday(h: ChooseHarness) -> None:
    xmas_album(h, ["Sleigh Ride", "Christmas Eve", "C"])
    review = await waiting(h, holiday())
    assert review.suggested == review.options[0].key


def test_CHOICE_SCOPE_1_listed_options_may_have_no_actions() -> None:
    params = TagsChooseParams.model_validate(
        {"options": [{"label": "Keep", "actions": []}, {"label": "B", "actions": []}]}
    )
    assert [o.actions for o in params.options] == [[], []]


def test_CHOICE_SCOPE_1_rules_file_rules_still_need_actions(tmp_path: Path) -> None:
    path = tmp_path / "rules.yaml"
    path.write_text("target: genres\nrules:\n  - {label: Rock, when: 'a:b', actions: []}\n")
    with pytest.raises((ValidationError, ValueError)):
        load_rules(path)


# -- CHOICE-SCOPE-2: an ordinary choice that changes nothing ---------------------------


async def test_CHOICE_SCOPE_2_choosing_it_makes_no_changeset_and_goes_on(
    h: ChooseHarness,
) -> None:
    xmas_album(h, ONE_OF_FOUR)
    review = await waiting(h, holiday())
    key = review.options[-1].key
    await h.supervisor.decide_choice(review.id, "choose", option=key)
    await h.until(lambda: h.state() == "succeeded")
    assert h.changesets.for_run(RUN) == []
    assert h.fields("X")["genres"] == ["Punk"]
    stored = h.reviews.get(review.id)
    assert stored is not None
    assert (stored.state, stored.chosen) == ("chosen", key)
    assert h.logs()[-1] == "after choose"


async def test_CHOICE_SCOPE_2_it_is_not_remembered(h: ChooseHarness) -> None:
    xmas_album(h, ONE_OF_FOUR)
    h.rules.mkdir(exist_ok=True)
    memory = h.rules / "holiday.yaml"
    memory.write_text("# mine\nremembered: {}\n")
    review = await waiting(h, holiday(", remember: {file: holiday.yaml, by: albumartist}"))
    await h.supervisor.decide_choice(review.id, "choose", option=review.options[-1].key)
    await h.until(lambda: h.state() == "succeeded")
    assert memory.read_text() == "# mine\nremembered: {}\n"
    stored = h.reviews.get(review.id)
    assert stored is not None
    assert stored.remembered is None


# -- CHOICE-SCOPE-3: not a changing option ---------------------------------------------

ONLY_NONE = "{label: Not a holiday album, actions: []}"


async def test_CHOICE_SCOPE_3_when_single_auto_does_not_apply_it(h: ChooseHarness) -> None:
    xmas_album(h, ONE_OF_FOUR)
    review = await waiting(h, holiday(", when_single: auto", ONLY_NONE))
    assert [o.label for o in review.options] == ["Not a holiday album"]


async def test_CHOICE_SCOPE_3_with_one_changing_option_it_still_goes_to_review(
    h: ChooseHarness,
) -> None:
    # author, 2026-12-15: offering "no change" means a person decides, as with "current"
    xmas_album(h, ONE_OF_FOUR)
    options = "{label: Christmas, actions: [{set: {genres: [Christmas]}}]}, " + ONLY_NONE
    review = await waiting(h, holiday(", when_single: auto", options))
    assert [o.label for o in review.options] == ["Christmas", "Not a holiday album"]
    assert h.fields("X")["genres"] == ["Punk"]


async def test_CHOICE_SCOPE_3_when_none_skip_skips_it(h: ChooseHarness) -> None:
    xmas_album(h, ONE_OF_FOUR)
    h.submit(holiday(", when_none: skip", ONLY_NONE))
    await h.until(lambda: h.state() == "succeeded")
    assert h.reviews.pending(run_id=RUN) == []


# -- CHOICE-SCOPE-5, -7: track count and album scope -----------------------------------


async def test_CHOICE_SCOPE_5_the_review_stores_the_track_count(h: ChooseHarness) -> None:
    xmas_album(h, ONE_OF_FOUR)
    review = await waiting(h, holiday())
    assert review.tracks == 4


async def test_CHOICE_SCOPE_7_album_scope_only_for_album_field_changes(h: ChooseHarness) -> None:
    xmas_album(h, ONE_OF_FOUR)
    review = await waiting(h, holiday())
    assert [o.album_scope for o in review.options] == [True, False, False]


# -- CHOICE-SCOPE-6: title spans stored on each matched track ----------------------------


async def test_CHOICE_SCOPE_6_matched_tracks_store_title_spans(h: ChooseHarness) -> None:
    xmas_album(h, ["Sleigh Ride", "A", "Christmas Sleigh", "C"])
    review = await waiting(h, holiday())
    assert [(t.title, t.spans) for t in review.matched_tracks] == [
        ("Sleigh Ride", [[0, 6]]),
        ("Christmas Sleigh", [[0, 9], [10, 16]]),
    ]

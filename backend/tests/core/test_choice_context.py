"""What ``with.ai.context`` sends: album fields and ``tracks.<field>`` entries
(F-AI-SUGGEST AI-SUGGEST-16, -17)."""

from __future__ import annotations

import textwrap
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from rifferr.core.ai_context import ContextField, ai_context, track_values
from rifferr.core.snapshot import AlbumSnapshot, ItemSnapshot
from rifferr.core.workflow import load_workflow, validate
from rifferr.steps.registry import load_step_types


def album(*tracks: dict[str, Any], **fields: Any) -> AlbumSnapshot:
    items = [
        ItemSnapshot(id=f"i{n}", path=f"/music/VA/{n:02}.flac", fields=t)
        for n, t in enumerate(tracks, start=1)
    ]
    return AlbumSnapshot(id="a1", path="/music/VA", fields=fields, items=items)


def artists(*names: Any) -> AlbumSnapshot:
    return album(*({"artist": n} for n in names))


def test_AI_SUGGEST_16_most_tracks_first_ties_in_track_order() -> None:
    a = artists("Madness", "The Specials", "The Selecter", "The Specials", "Madness",
                "The Specials")  # fmt: skip
    assert track_values(a, "artist") == ["The Specials", "Madness", "The Selecter"]
    tie = artists("Madness", "The Specials", "The Specials", "Madness")
    assert track_values(tie, "artist") == ["Madness", "The Specials"]


def test_AI_SUGGEST_16_multi_values_count_once_per_track_and_empty_is_left_out() -> None:
    a = album(
        {"artists": ["Bad Manners", "Bad Manners", "The Beat"]},
        {"artists": ["The Beat", ""]},
        {"artists": []},
        {"artists": None},
        {"artists": "The Beat"},
        {"title": "no artists field"},
    )
    assert track_values(a, "artists") == ["The Beat", "Bad Manners"]


def test_AI_SUGGEST_16_at_most_20_then_and_n_more() -> None:
    a = artists(*(f"Artist {n:02}" for n in range(23)))
    got = track_values(a, "artist")
    assert got[:20] == [f"Artist {n:02}" for n in range(20)]
    assert got[20:] == ["and 3 more"]
    assert len(track_values(artists(*(f"A{n}" for n in range(20))), "artist")) == 20


def test_AI_SUGGEST_16_single_artist_album_still_sends_its_value() -> None:
    assert track_values(artists("GBH", "GBH", "GBH"), "artist") == ["GBH"]
    assert track_values(artists("", None), "artist") == []


def test_AI_SUGGEST_16_numbers_and_path() -> None:
    assert track_values(album({"year": 1979}, {"year": 1980}, {"year": 1979}), "year") == [
        "1979",
        "1980",
    ]
    assert track_values(album({}, {}), "path") == ["/music/VA/01.flac", "/music/VA/02.flac"]


def test_AI_SUGGEST_17_only_selected_fields_and_album_values_keep_their_types() -> None:
    a = album({"artist": "Madness", "title": "One Step Beyond"}, albumartist="Various Artists",
              year=1980, genres=["Ska", "2 Tone"], label="")  # fmt: skip
    assert ai_context(a, ["albumartist", "year", "genres", "tracks.artist"]) == {
        "albumartist": "Various Artists",
        "year": 1980,
        "genres": ["Ska", "2 Tone"],
        "tracks.artist": ["Madness"],
    }
    assert ai_context(a, []) == {}


@pytest.mark.parametrize("entry", ["albumartist", "tracks.artist", "tracks.mb_trackid"])
def test_AI_SUGGEST_16_context_selectors(entry: str) -> None:
    assert TypeAdapter(ContextField).validate_python(entry) == entry


@pytest.mark.parametrize("entry", ["tracks.", "tracks.Artist", "tracks.a.b", "items.artist", "x y"])
def test_AI_SUGGEST_16_bad_context_selectors(entry: str) -> None:
    with pytest.raises(ValidationError, match="context entry"):
        TypeAdapter(ContextField).validate_python(entry)


def test_AI_SUGGEST_16_workflow_error_names_the_step_and_field() -> None:
    src = textwrap.dedent(
        """\
        name: t
        steps:
          - id: bucket
            uses: tags.choose
            with:
              options: [{label: A, actions: []}]
              ai: {context: [albumartist, tracks.artist, tracks.Artist]}
        """
    )
    workflow, doc = load_workflow(src, "wf.yaml")
    errors = [str(e) for e in validate(workflow, load_step_types(), doc=doc)]
    assert len(errors) == 1
    assert "steps[0].with.ai.context[2]" in errors[0]
    assert "'tracks.Artist'" in errors[0]

"""F-EDITION-COMPARE pure core: rules loading and ``compare``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from ruamel.yaml import YAML

from rifferr.core.editions import (
    NO_SIGNAL,
    EditionFacts,
    EditionRules,
    EditionRulesError,
    LooseAlbum,
    compare,
    fact_names,
    loose_groups,
)

EXAMPLE = Path(__file__).parents[3] / "examples" / "rules" / "editions.yaml"


def example() -> EditionRules:
    data = YAML(typ="safe").load(EXAMPLE.read_text())
    return EditionRules.from_mapping(data, "editions.yaml")


def rules(*signals: dict[str, Any], **extra: Any) -> EditionRules:
    return EditionRules.from_mapping({"signals": list(signals), **extra}, "r.yaml")


def copy(
    cid: str,
    album: str = "Perfume and Piss",
    folder: str | None = None,
    tracks: int = 10,
    **kw: Any,
) -> EditionFacts:
    items = kw.pop("items", None) or [{"format": "FLAC", "bitdepth": 16}] * tracks
    fields = {"album": album, **kw.pop("fields", {})}
    return EditionFacts(copy=cid, label=cid, folder=folder, fields=fields, items=items, **kw)


def test_EDITION_COMPARE_1_pure_and_repeatable() -> None:
    copies = [copy("new", folder="GBH [Vinyl 24-96]", facts={"vinyl_txt": 1}), copy("3414")]
    assert compare(copies, example()) == compare(copies, example())


@pytest.mark.parametrize(
    ("signal", "message"),
    [
        (
            {"name": "x", "label": "X", "when": {"nope": "a"}},
            r"signal x: .*unknown condition kind 'nope'",
        ),
        (
            {"name": "x", "label": "X", "when": {"folder": "("}},
            r"r\.yaml: signal x: .*not a valid regex",
        ),
        (
            {"name": "x", "label": "X", "when": {"any": [{"log": "a"}, {"field": {"a": "["}}]}},
            "field.a",
        ),
        ({"name": "x", "label": "X", "when": {"more_tracks": 0}}, "more_tracks"),
        ({"name": "x", "label": "X", "when": {"folder": "a", "log": "b"}}, "a condition is one of"),
    ],
)
def test_EDITION_COMPARE_2_load_errors_name_file_and_signal(
    signal: dict[str, Any], message: str
) -> None:
    with pytest.raises(EditionRulesError, match=message):
        rules(signal)


def test_EDITION_COMPARE_2_duplicate_signal_name() -> None:
    sig = {"name": "v", "label": "V", "when": {"folder": "v"}}
    with pytest.raises(EditionRulesError, match="signal v: the name is used twice"):
        rules(sig, sig)


def test_EDITION_COMPARE_2_example_rules_load() -> None:
    assert [s.name for s in example().signals] == ["vinyl", "deluxe", "remaster"]


@pytest.mark.parametrize(
    ("when", "new", "old", "evidence"),
    [
        ({"files": r"\.cue$"}, {"files": ["a.cue"]}, {}, "file: a.cue"),
        ({"field": {"label": "(?i)rhino"}}, {"fields": {"label": "Rhino"}}, {}, "label: Rhino"),
        (
            {"field": {"format": "MP3"}},
            {"items": [{"format": "MP3"}] * 2 + [{"format": "FLAC"}]},
            {},
            "format: MP3",
        ),
        ({"higher": "bitdepth"}, {"items": [{"bitdepth": 24}]}, {}, "bitdepth: 24 (others: 16)"),
        (
            {"higher": "samplerate"},
            {"items": [{"samplerate": 96000}]},
            {"items": [{"samplerate": 44100}]},
            "samplerate: 96000",
        ),
        ({"more_tracks": 3}, {"tracks": 14}, {}, "14 tracks (others: 10)"),
        (
            {"all": [{"folder": "(?i)vinyl"}, {"higher": "bitdepth"}]},
            {"folder": "X [Vinyl]", "items": [{"bitdepth": 24}]},
            {},
            'folder: "Vinyl"; bitdepth: 24',
        ),
    ],
)
def test_EDITION_COMPARE_2_condition_kinds(
    when: dict[str, Any], new: dict[str, Any], old: dict[str, Any], evidence: str
) -> None:
    v = compare(
        [copy("new", **new), copy("old", **old)], rules({"name": "s", "label": "S", "when": when})
    )
    (hit,) = v.copies[0].distinguishing
    assert evidence in hit.evidence
    assert v.copies[1].distinguishing == []


def test_EDITION_COMPARE_2_differs_among_three_copies() -> None:
    r = rules({"name": "s", "label": "S", "when": {"differs": "year"}})
    old = [copy("a", fields={"year": 1983}), copy("b", fields={"year": 1983})]
    v = compare([copy("new", fields={"year": 2015}), *old], r)
    assert [h.evidence for h in v.copies[0].distinguishing] == ["year: 2015"]
    assert v.copies[1].distinguishing == []


def test_EDITION_COMPARE_2a_fact_condition_counts_one_or_more() -> None:
    r = rules({"name": "v", "label": "Vinyl", "when": {"fact": "vinyl_txt"}})
    v = compare([copy("new", facts={"vinyl_txt": 2}), copy("old", facts={"vinyl_txt": 0})], r)
    assert [h.evidence for h in v.copies[0].distinguishing] == ["vinyl_txt: 2"]
    assert v.copies[1].distinguishing == []


def test_EDITION_COMPARE_2a_fact_names_are_collected() -> None:
    assert fact_names(example()) == {"vinyl_txt", "vinyl_log", "vinyl_nfo"}


def test_EDITION_COMPARE_2_relative_kinds_need_another_copy() -> None:
    v = compare(
        [copy("new", tracks=20)], rules({"name": "s", "label": "S", "when": {"more_tracks": 1}})
    )
    assert v.copies[0].distinguishing == []


def test_EDITION_COMPARE_3_highest_priority_label_and_suffix() -> None:
    new = copy(
        "new", folder="GBH - Perfume And Piss (2010) [Vinyl 24-96] Remaster", facts={"vinyl_txt": 1}
    )
    v = compare([new, copy("3414")], example())
    assert [h.signal for h in v.copies[0].distinguishing] == ["vinyl", "remaster"]
    assert (v.copies[0].label, v.copies[0].suffix) == ("Vinyl", " (Vinyl)")
    assert (v.copies[1].label, v.copies[1].suffix) == (None, None)


def test_EDITION_COMPARE_3_tie_goes_to_the_earlier_signal_and_custom_suffix() -> None:
    r = rules(
        {"name": "a", "label": "A", "when": {"folder": "x"}},
        {"name": "b", "label": "B", "when": {"folder": "x"}},
        suffix=" [{label}]",
    )
    v = compare([copy("new", folder="x"), copy("old")], r)
    assert v.copies[0].suffix == " [A]"


def test_EDITION_COMPARE_3_shared_signal_is_not_distinguishing() -> None:
    v = compare([copy("new", folder="Vinyl"), copy("old", folder="vinyl")], example())
    assert v.copies[0].distinguishing == []
    assert [h.signal for h in v.copies[0].shared] == ["vinyl"]
    assert not v.sure
    assert v.reason == NO_SIGNAL


def test_EDITION_COMPARE_4_folder_not_found_note() -> None:
    v = compare([copy("new"), copy("old", notes=["folder not found"])], example())
    assert v.copies[1].notes == ["folder not found"]


def test_EDITION_COMPARE_5_sure_when_titles_differ() -> None:
    v = compare([copy("new", folder="[Vinyl]"), copy("old")], example())
    assert v.sure
    assert v.reason is None


def test_EDITION_COMPARE_5_unsure_on_a_tie_at_the_top() -> None:
    r = rules(
        {"name": "a", "label": "A", "when": {"folder": "x"}},
        {"name": "b", "label": "B", "when": {"folder": "x"}},
    )
    v = compare([copy("new", folder="x"), copy("old")], r)
    assert not v.sure
    assert "A and B tie at priority 0" in (v.reason or "")


def test_EDITION_COMPARE_5_unsure_when_titles_still_collide() -> None:
    # the new copy is distinguished, but the old album already carries that suffix
    v = compare(
        [copy("new", folder="[Vinyl]"), copy("old", album="Perfume and Piss (Vinyl)")], example()
    )
    assert not v.sure
    assert "same title" in (v.reason or "")


def test_EDITION_COMPARE_3_suffix_already_on_the_title_is_not_suggested() -> None:
    v = compare(
        [copy("new", album="Grace (Vinyl)", folder="[Vinyl]"), copy("old", album="Grace")],
        example(),
    )
    assert v.copies[0].label == "Vinyl"
    assert v.copies[0].suffix is None
    assert v.sure


def test_EDITION_COMPARE_1_json_uses_copy() -> None:
    v = compare([copy("new", folder="[Vinyl]"), copy("old")], example())
    assert v.model_dump()["copies"][0]["copy"] == "new"


words = st.sampled_from(["Vinyl", "Deluxe", "Remaster", "CD", "", "LP"])


@given(
    folders=st.lists(words, min_size=1, max_size=4),
    tracks=st.lists(st.integers(1, 20), min_size=4, max_size=4),
)
def test_EDITION_COMPARE_1_property_repeatable_and_suffix_once(
    folders: list[str], tracks: list[int]
) -> None:
    r = example()
    copies = [copy(str(n), folder=f, tracks=tracks[n]) for n, f in enumerate(folders)]
    first = compare(copies, r)
    assert first == compare(copies, r)
    # applying the suggested suffixes and comparing again never adds a suffix twice
    renamed = [
        copy(
            c.copy_id,
            album="Perfume and Piss" + (v.suffix or ""),
            folder=c.folder,
            tracks=tracks[n],
        )
        for n, (c, v) in enumerate(zip(copies, first.copies, strict=True))
    ]
    assert all(v.suffix is None for v in compare(renamed, r).copies)


# --- S-LIBRARY-EDITIONS loose groups ---------------------------------------------------

LOOSE = EditionRules.from_mapping(
    {
        "loose": {
            "ignore": [r"\s*[(\[](ep|e\.p\.|single|lp)[)\]]\s*$", r"\s+(ep|e\.p\.)\s*$"],
        }
    },
    "r.yaml",
).loose


def group(*titles: str, artist: str = "GBH", **kw: str) -> list[list[str]]:
    albums = [
        LooseAlbum(id=str(n), albumartist=artist, album=t, mb_releasegroupid=kw.get(str(n), ""))
        for n, t in enumerate(titles)
    ]
    return loose_groups(albums, LOOSE)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("City Baby's Revenge", "City Babys Revenge"),
        ("29:29 Split Vision (EP)", "29:29 Split Vision"),
        ("Demolition War E.P. (EP)", "Demolition War 1-3"),
        ("Time Flies + Rats", "Time Flies... But Aeroplanes Crash / Rats"),
        ("Perfume And Piss", "perfume and piss"),
    ],
)
def test_LIBRARY_EDITIONS_7_authors_loose_pairs(a: str, b: str) -> None:
    assert group(a, b) == [["0", "1"]]


def test_LIBRARY_EDITIONS_7_other_artists_and_short_titles_stay_apart() -> None:
    albums = [
        LooseAlbum(id="1", albumartist="Subhumans", album="Time Flies + Rats"),
        LooseAlbum(id="2", albumartist="The Subhumans", album="Time Flies + Rats"),
    ]
    assert loose_groups(albums, LOOSE) == []
    assert group("Live", "Live at Leeds") == []  # one token is below min_tokens


def test_LIBRARY_EDITIONS_7_release_group_ratio_and_connected_groups() -> None:
    assert group("A", "B", **{"0": "rg1", "1": "rg1"}) == [["0", "1"]]
    assert group("Grace Notes", "Grace Note") == []
    ratio = LOOSE.model_copy(update={"ratio": 0.9})
    albums = [
        LooseAlbum(id=str(n), albumartist="X", album=t)
        for n, t in enumerate(["Grace Notes", "Grace Note"])
    ]
    assert loose_groups(albums, ratio) == [["0", "1"]]
    # A~B (tokens) and B~C (tokens), A and C unlike: one group
    assert group("Rats Time", "Rats Time Flies Crash", "Flies Crash") == [["0", "1", "2"]]


def test_LIBRARY_EDITIONS_7_bad_ignore_regex_is_a_load_error() -> None:
    with pytest.raises(EditionRulesError, match="ignore"):
        EditionRules.from_mapping({"loose": {"ignore": ["("]}}, "r.yaml")

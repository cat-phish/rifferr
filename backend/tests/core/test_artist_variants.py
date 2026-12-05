# ruff: noqa: RUF001  (lookalike characters are the test data)
"""F-ARTIST-VARIANTS: spelling key, matching, memory (pure)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from rifferr.core.artist_variants import (
    ArtistIndex,
    ArtistRow,
    VariantMemory,
    VariantRules,
    album_variants,
    rows_of,
)

RULES = VariantRules.model_validate(
    dict(
        fields=["albumartist", "artist"],
        fold_accents=True,
        equivalent=[[" & ", " and ", " + ", " 'n' "], [" feat. ", " featuring ", " ft. "]],
        strip=[".", "'", ","],
        ignore_leading=["the "],
        lookalikes={"groups": [{"preferred": "'", "variants": ["’"]}]},
        fuzzy={"threshold": 0.92, "min_length": 6},
    )
)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Merle Haggard and The Strangers", "Merle Haggard & The Strangers"),
        ("Merle Haggard And The Strangers", "Merle Haggard & The Strangers"),
        ("R.E.M.", "REM"),
        ("Guns N’ Roses", "Guns N Roses"),
        ("Beyoncé", "Beyonce"),
        ("The Beatles", "Beatles"),
        ("A  feat.  B", "A featuring B"),
        ("AC / DC", "ac / dc"),
    ],
)
def test_ARTIST_VARIANTS_2_same_key(a: str, b: str) -> None:
    assert RULES.key(a) == RULES.key(b)


def test_ARTIST_VARIANTS_2_whole_words_only() -> None:
    rules = VariantRules(equivalent=[["&", "and"]])
    assert rules.key("Band and Sandy") == "band & sandy"


def test_ARTIST_VARIANTS_2_nothing_built_in_but_case() -> None:
    bare = VariantRules()
    assert bare.key("Merle Haggard AND x") == bare.key("merle haggard and X")
    assert bare.key("A & B") != bare.key("A and B")
    assert bare.key("The Beatles") != bare.key("Beatles")


text = st.text(alphabet=st.sampled_from(list("abAB &.'+tTheé n’")), max_size=30)


@given(text)
def test_ARTIST_VARIANTS_3_key_is_idempotent(value: str) -> None:
    once = RULES.key(value)
    assert RULES.key(once) == once


def test_ARTIST_VARIANTS_3_order_dependent_groups_are_rejected() -> None:
    with pytest.raises(ValidationError, match="another group"):
        VariantRules(equivalent=[["and", "&"], ["band", "and"]])


def index(*rows: tuple[str, str], rules: VariantRules = RULES) -> ArtistIndex:
    return ArtistIndex(rules, [ArtistRow(v, a) for v, a in rows])


def test_ARTIST_VARIANTS_5_key_match_and_counts() -> None:
    idx = index(("Merle Haggard & The Strangers", "1"), ("Merle Haggard & The Strangers", "2"))
    (found,) = idx.find("Merle Haggard and The Strangers")
    assert (found.value, found.albums, found.matched_by) == (
        "Merle Haggard & The Strangers",
        2,
        "key",
    )


def test_ARTIST_VARIANTS_5_equal_text_is_not_a_variant() -> None:
    assert index(("Merle Haggard", "1")).find("Merle Haggard") == []


def test_ARTIST_VARIANTS_5_mbid_and_sort() -> None:
    rows = [
        ArtistRow("Prince and the Revolution", "1", mbid="m1"),
        ArtistRow("Haggard, Merle x", "2", sort="Haggard, Merle"),
    ]
    idx = ArtistIndex(VariantRules(), rows)
    assert [v.matched_by for v in idx.find("Prince", mbids=["m1"])] == ["mbid"]
    assert [v.matched_by for v in idx.find("Merle H.", sorts=["Haggard, Merle"])] == ["sort"]


def test_ARTIST_VARIANTS_5a_a_joined_credit_has_no_mbid() -> None:
    # beets keeps only the first credited artist's ID in mb_albumartistid
    joined = {
        "albumartist": "Merle Haggard & George Jones",
        "mb_albumartistid": "merle",
        "mb_albumartistids": ["merle", "george"],
    }
    label = {**joined, "albumartist": "Collaboration"}
    solo = {"albumartist": "Merle Haggard", "mb_albumartistid": "merle"}
    assert [r.mbid for r in rows_of(joined, "albumartist", "1")] == [None]
    assert [r.mbid for r in rows_of(label, "albumartist", "2")] == [None]
    assert [r.mbid for r in rows_of(solo, "albumartist", "3")] == ["merle"]
    rows = [*rows_of(joined, "albumartist", "1"), *rows_of(label, "albumartist", "2")]
    assert ArtistIndex(VariantRules(), rows).find("Merle Haggard", mbids=["merle"]) == []


def test_ARTIST_VARIANTS_6_fuzzy_threshold_and_min_length() -> None:
    idx = index(("Merle Haggard", "1"), ("Hank Williams", "2"), ("Abba", "3"))
    (hit,) = idx.find("Merle Hagard")
    assert hit.matched_by == "fuzzy"
    assert hit.ratio is not None
    assert hit.ratio >= 0.92
    assert idx.find("Hank Williams Jr.") == []
    assert idx.find("Abbaa") == []  # shorter than min_length on one side
    assert VariantRules().fuzzy is None
    assert index(("Merle Haggard", "1"), rules=VariantRules()).find("Merle Hagard") == []


def test_ARTIST_VARIANTS_7_remembered_different_pair() -> None:
    idx = index(("Merle Haggard", "1"))
    memory = VariantMemory(different=[["merle haggard", "MERLE HAGARD"]])
    assert idx.find("Merle Hagard", memory=memory) == []


def test_ARTIST_VARIANTS_8_own_album_and_within() -> None:
    idx = index(("Merle Haggard and The Strangers", "7"))
    album = {"albumartist": "Merle Haggard and The Strangers"}
    items = [
        {"artist": "Merle Haggard and The Strangers"},
        {"artist": "Merle Haggard & The Strangers"},
    ]
    found = album_variants(idx, "7", album, items)
    assert found.library["Merle Haggard and The Strangers"] == []  # its own stored value
    assert [v.value for v in found.within["Merle Haggard and The Strangers"]] == [
        "Merle Haggard & The Strangers"
    ]
    assert found.any
    assert not album_variants(idx, "7", album, items[:1]).any


def test_ARTIST_VARIANTS_4_list_fields_entry_by_entry_and_known_names() -> None:
    rules = VariantRules(fields=["albumartists"], equivalent=[[" & ", " and "]])
    idx = ArtistIndex(rules, [ArtistRow("Simon & Garfunkel", "1"), ArtistRow("Abba", "2")])
    album = {
        "albumartists": ["Simon and Garfunkel", "Abba"],
        "mb_albumartistids": ["m1", "m2"],
    }
    found = album_variants(idx, "9", album, [])
    assert [v.value for v in found.library["Simon and Garfunkel"]] == ["Simon & Garfunkel"]
    assert found.library["Abba"] == []


def test_ARTIST_VARIANTS_4a_ignore_skips_label_values_not_albumartists() -> None:
    rules = VariantRules(
        fields=["albumartist", "albumartists"],
        equivalent=[[" & ", " and "]],
        ignore=["Collaboration", "Collaborations", "Split"],
    )
    rows = [
        ArtistRow("Collaborations", "1", mbid="merle"),
        ArtistRow("Merle Haggard & The Strangers", "1"),
        ArtistRow("The Split", "2"),
    ]
    idx = ArtistIndex(rules, rows)
    assert "Collaborations" not in idx.entries
    assert idx.find("Merle Haggard", mbids=["merle"]) == []
    assert idx.find("  collaborations ", mbids=["merle"]) == []
    # ignore matches exact folded text, not spelling key with ignore_leading
    assert "The Split" in idx.entries
    # other entries on the same album (albumartists) still match
    album = {
        "albumartist": "Collaboration",
        "albumartists": ["Merle Haggard and The Strangers", "George Jones"],
        "mb_albumartistid": "merle",
    }
    found = album_variants(idx, "9", album, [])
    assert found.library["Collaboration"] == []
    assert [v.value for v in found.library["Merle Haggard and The Strangers"]] == [
        "Merle Haggard & The Strangers"
    ]


def test_ARTIST_VARIANTS_5a_multi_albumartists_and_mismatched_lists_drop_mbid() -> None:
    legacy_collab = {
        "albumartist": "Collaborations",
        "albumartists": ["Collaborations", "Merle Haggard", "George Jones"],
        "mb_albumartistid": "merle",
        "mb_albumartistids": ["merle"],
    }
    (aa_row,) = rows_of(legacy_collab, "albumartist", "1")
    assert aa_row.mbid is None
    assert aa_row.multi_credit is True
    aas_rows = rows_of(legacy_collab, "albumartists", "1")
    assert [r.value for r in aas_rows] == ["Collaborations", "Merle Haggard", "George Jones"]
    assert [r.mbid for r in aas_rows] == [None, None, None]

    aligned = {
        "albumartists": ["Merle Haggard", "The Strangers"],
        "mb_albumartistids": ["merle", "strangers"],
    }
    assert [r.mbid for r in rows_of(aligned, "albumartists", "2")] == ["merle", "strangers"]


def test_ARTIST_VARIANTS_5b_mbid_and_sort_require_consensus() -> None:
    # Conflicting MBIDs & sorts across a bucket label -> neither matches
    disagree = ArtistIndex(
        VariantRules(),
        [
            ArtistRow("Collaborations", "1", mbid="merle", sort="Haggard, Merle"),
            ArtistRow("Collaborations", "2", mbid="dylan", sort="Dylan, Bob"),
        ],
    )
    assert disagree.find("Merle Haggard", mbids=["merle"]) == []
    assert disagree.find("Merle Haggard", sorts=["Haggard, Merle"]) == []

    # One legacy album carrying Merle's ID among untagged albums -> minority, dropped
    minority = ArtistIndex(
        VariantRules(),
        [
            ArtistRow("Collaborations", "1", mbid="merle", sort="Haggard, Merle"),
            ArtistRow("Collaborations", "2"),
            ArtistRow("Collaborations", "3"),
        ],
    )
    assert minority.find("Merle Haggard", mbids=["merle"]) == []
    assert minority.find("Merle Haggard", sorts=["Haggard, Merle"]) == []

    # Even if a majority had legacy MBIDs, any multi-credit row disqualifies MBID matching
    tainted = ArtistIndex(
        VariantRules(),
        [
            ArtistRow("Collaborations", "1", mbid="merle"),
            ArtistRow("Collaborations", "2", mbid="merle"),
            ArtistRow("Collaborations", "3", multi_credit=True),
        ],
    )
    assert tainted.find("Merle Haggard", mbids=["merle"]) == []

    # Real artist: 2 MB-tagged albums + 1 untagged album -> single ID with strict majority
    consensus = ArtistIndex(
        VariantRules(),
        [
            ArtistRow("Prince and the Revolution", "1", mbid="p1", sort="Prince"),
            ArtistRow("Prince and the Revolution", "2", mbid="p1", sort="Prince"),
            ArtistRow("Prince and the Revolution", "3"),
        ],
    )
    assert [v.matched_by for v in consensus.find("Prince", mbids=["p1"])] == ["mbid"]
    assert [v.matched_by for v in consensus.find("The Artist", sorts=["Prince"])] == ["sort"]

    # Conflicting sorts on a key match must not pick an arbitrary unrelated sort name
    mixed_sorts = ArtistIndex(
        VariantRules(equivalent=[[" & ", " and "]]),
        [
            ArtistRow("A & B", "1", sort="A, First"),
            ArtistRow("A & B", "2", sort="B, Second"),
        ],
    )
    (hit,) = mixed_sorts.find("A and B")
    assert hit.matched_by == "key"
    assert hit.sort is None

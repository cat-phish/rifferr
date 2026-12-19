"""The reference workflow's ``tags.choose`` steps (examples/workflows/main.yaml,
tests/fixtures/rules/genres.yaml): what each album-kind option does, and that choosing it twice
changes nothing more (S-TAGS-CHOOSE, AGENTS.md idempotence rule)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from ruamel.yaml import YAML

from rifferr.backends.base import RUN_MARKER
from rifferr.backends.fake import FakeBackend
from rifferr.choice_rules import load_rules
from rifferr.core.facts import ArtistNames
from rifferr.core.selection import Selection
from rifferr.steps.choice_offers import rule_offers
from rifferr.steps.tags_choose import TagsChooseParams
from rifferr.tagscript.evaluator import check_idempotence, run_script
from rifferr.tagscript.models import TagScript
from tests.tagscript.test_reference_scripts import SETTINGS, TYPES

EXAMPLES = Path(__file__).parents[3] / "examples"
LABELS = {
    "label_split": "Split",
    "label_collab": "Collaboration",
    "label_soundtrack": "Soundtrack",
    "label_compilation": "Compilation",
}


def step_params(step_id: str) -> TagsChooseParams:
    doc: Any = YAML(typ="safe").load((EXAMPLES / "workflows" / "main.yaml").read_text())
    (step,) = [s for s in doc["steps"] if s["id"] == step_id]
    text = YAML(typ="safe")
    del text
    raw = _interpolate(step["with"])
    return TagsChooseParams.model_validate(raw)


def _interpolate(value: Any) -> Any:
    if isinstance(value, str):
        for name, label in LABELS.items():
            value = value.replace("{{ vars.%s }}" % name, label)  # noqa: UP031
        return value
    if isinstance(value, list):
        return [_interpolate(v) for v in value]  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, dict):
        return {k: _interpolate(v) for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType]
    return value


def backend_for(albumartist: str, **fields: Any) -> FakeBackend:
    backend = FakeBackend.from_fixture(
        {
            "albums": [
                {
                    "album": "X",
                    "albumartist": albumartist,
                    RUN_MARKER: "r",
                    **fields,
                    "items": [{"title": "t", "track": 1}],
                }
            ]
        },
        field_types=TYPES,
    )
    backend.names = ArtistNames(joiners=(" & ", "/", ", "), names=("AC/DC",))
    return backend


def option(label: str) -> TagScript:
    params = step_params("album-kind")
    (found,) = [o for o in params.options if o.label == label]
    return TagScript(idempotence="fail", actions=list(found.actions))


def chosen(backend: FakeBackend, label: str) -> dict[str, Any]:
    script = option(label)
    (album,) = backend.query(Selection())
    result = run_script(script, album, backend)
    assert result.error is None, result.error
    check = check_idempotence(script, result, backend)
    assert check.ok, check.issues
    return {d.field: d.after for d in result.diffs() if d.target.id == album.id}


@pytest.mark.parametrize(
    ("albumartist", "albumartists", "label", "expected"),
    [
        (
            "A & B / C",
            [],
            "Split",
            {
                "albumkind": "split",
                "albumartist": "Split",
                "albumartist_sort": "Split",
                "albumartists": ["A", "B", "C"],
            },
        ),
        (
            "A & B",
            ["Alpha", "Beta"],  # from MusicBrainz: kept
            "Collaboration",
            {
                "albumkind": "collab",
                "albumartist": "Collaboration",
                "albumartist_sort": "Collaboration",
            },
        ),
        (
            "Various Artists",
            [],
            "Compilation",
            {
                "albumkind": "compilation",
                "albumartist": "Compilation",
                "albumartist_sort": "Compilation",
            },
        ),
    ],
)
def test_TAGS_CHOOSE_5_album_kind_options(
    albumartist: str, albumartists: list[str], label: str, expected: dict[str, Any]
) -> None:
    backend = backend_for(albumartist, albumartists=albumartists)
    assert chosen(backend, label) == expected


@SETTINGS
@given(
    st.lists(st.sampled_from(["A", "B", "C D"]), min_size=1, max_size=3),
    st.sampled_from([" & ", " / ", ", "]),
    st.sampled_from(["Split", "Collaboration", "Soundtrack", "Compilation", "Anthology"]),
    st.booleans(),
)
def test_TAGS_CHOOSE_5_album_kind_options_are_idempotent(
    names: list[str], joiner: str, label: str, from_mb: bool
) -> None:
    backend = backend_for(joiner.join(names), albumartists=names if from_mb else [])
    chosen(backend, label)


def test_TAGS_CHOOSE_5_anthology_replaces_the_compilation_suffix() -> None:
    backend = backend_for(
        "Modern Girlfriends", album="Tapes (Compilation)", albumtypes=["album", "compilation"]
    )
    assert chosen(backend, "Anthology") == {"album": "Tapes (Anthology)", "albumkind": "anthology"}


def test_TAGS_CHOOSE_5_compilation_drops_an_old_suffix() -> None:
    backend = backend_for("Various Artists", album="Hits (Compilation)", albumtypes=["compilation"])
    assert chosen(backend, "Compilation")["album"] == "Hits"
    backend = backend_for("Various Artists", album="Hits (Anthology)", albumtypes=["compilation"])
    assert chosen(backend, "Compilation")["album"] == "Hits"


def test_TAGS_CHOOSE_13_artist_names_remembers_one_artist_or_splits_several() -> None:
    params = step_params("artist-names")
    assert params.known_name == "albumartist"
    assert params.known_name_option == "One artist"
    (one,) = [o for o in params.options if o.label == "One artist"]
    assert one.actions == []
    (several,) = [o for o in params.options if o.label == "Several artists"]
    backend = backend_for("A & B / AC/DC")
    script = TagScript(idempotence="fail", actions=list(several.actions))
    (album,) = backend.query(Selection())
    result = run_script(script, album, backend)
    assert result.error is None
    assert check_idempotence(script, result, backend).ok
    assert {d.field: d.after for d in result.diffs()} == {"albumartists": ["A", "B", "AC/DC"]}


def test_TAGS_CHOOSE_13_album_kind_one_artist_remembers_the_name() -> None:
    """MusicBrainz credits one act as several artists, so artist-names never asked: album-kind
    offers One artist, and a remembered name isn't asked about again (author, 2026-12-03)."""
    params = step_params("album-kind")
    assert (params.known_name, params.known_name_option) == ("albumartist", "One artist")
    assert "rf_count_albumartists:2.. rf_known_albumartist:0" in (params.query or "")
    backend = backend_for(
        "Merle Haggard and The Strangers", albumartists=["Merle Haggard", "The Strangers"]
    )
    assert chosen(backend, "One artist") == {"albumartists": ["Merle Haggard and The Strangers"]}


@pytest.mark.parametrize(
    ("comp", "suggested"),
    [(True, "Compilation"), (False, "Anthology")],
)
def test_TAGS_CHOOSE_2_compilation_for_various_artists_anthology_for_one(
    comp: bool, suggested: str
) -> None:
    backend = backend_for("Someone", comp=comp, albumtypes=["album", "compilation"])
    (album,) = backend.query(Selection())
    params = step_params("album-kind")
    first = next(
        o.label
        for o in params.options
        if o.suggest is not None and backend.matches(o.suggest.when, album)
    )
    assert first == suggested


def test_TAGS_CHOOSE_9_genre_rules_file_parses_and_ranks() -> None:
    rules = load_rules(Path(__file__).parents[1] / "fixtures" / "rules" / "genres.yaml")
    assert rules.target == "genres"
    backend = FakeBackend.from_fixture(
        {
            "albums": [
                {
                    "album": "X",
                    "subgenres": ["Post-Punk", "Shoegaze", "Deep House"],
                    "genres": [],
                    "items": [{"title": "t"}],
                }
            ]
        },
        field_types={**TYPES, "subgenres": list},
    )
    (album,) = backend.query(Selection())
    offers, unmatched = rule_offers(rules, album, backend, "subgenres", set())
    assert [(o.label, o.matched) for o in offers] == [("Rock", 2), ("Electronic", 1)]
    assert unmatched == []


def test_TAGS_CHOOSE_9_example_genre_buckets_offer_only_their_labels() -> None:
    rules = load_rules(EXAMPLES / "rules" / "genres.yaml")
    assert rules.fallback is not None
    assert rules.fallback.only_labels  # B-234: a tree root that is no bucket isn't offered


def test_TAGS_CHOOSE_1_reference_steps_validate() -> None:
    for step_id in (
        "artist-names",
        "album-kind",
        "dates-missing",
        "genre-bucket",
        "holiday-check",
        "vinyl",
    ):
        step_params(step_id)


def vinyl_backend(album: str, files: list[dict[str, Any]], **fields: Any) -> FakeBackend:
    from rifferr.core.folder_facts import FolderFact

    backend = FakeBackend.from_fixture(
        {
            "albums": [
                {
                    "album": album,
                    "albumartist": "A",
                    **fields,
                    "files": files,
                    "items": [{"title": "t", "track": 1}],
                }
            ]
        },
        field_types=TYPES,
    )
    doc: Any = YAML(typ="safe").load((EXAMPLES / "beets" / "vinyl-facts.yaml").read_text())
    backend.folder_facts = {
        name: FolderFact.model_validate(spec)
        for name, spec in doc["rifferr"]["folder_facts"].items()
    }
    return backend


LINEAGE = [{"name": "Disc 1/lineage.txt", "text": "Audio-Technica cartridge, phono preamp"}]


def test_FOLDER_FACTS_7_vinyl_option_adds_the_suffix_once() -> None:
    backend = vinyl_backend("Grace", LINEAGE)
    (vinyl,) = step_params("vinyl").options
    script = TagScript(idempotence="fail", actions=list(vinyl.actions))
    (album,) = backend.query(Selection())
    result = run_script(script, album, backend)
    assert result.error is None, result.error
    assert check_idempotence(script, result, backend).ok
    assert {d.field: d.after for d in result.diffs()} == {"album": "Grace (Vinyl)"}


def test_FOLDER_FACTS_8_album_kind_offers_compilation_and_anthology_with_custom() -> None:
    params = step_params("album-kind")
    labels = [o.label for o in params.options]
    assert {"Compilation", "Anthology"} <= set(labels)
    assert params.custom


def test_CHOICE_SCOPE_8_holiday_check_suggests_by_share_then_no_change() -> None:
    params = step_params("holiday-check")
    assert params.query is not None
    assert "rf_christmas_hits:1.." in params.query
    by_label = {o.label: o for o in params.options}
    assert by_label["Christmas"].suggest is not None
    assert by_label["Christmas"].suggest.when == "rf_share_christmas_hits:50.."
    assert by_label["Halloween"].suggest is not None
    assert by_label["Halloween"].suggest.when == "rf_share_halloween_hits:50.."
    last = params.options[-1]
    assert (last.label, last.actions) == ("Not a holiday album", [])
    assert last.suggest is not None
    assert last.suggest.when == "rf_christmas_hits:1.. , rf_halloween_hits:1.."

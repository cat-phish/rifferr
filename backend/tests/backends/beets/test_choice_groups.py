"""F-CHOICE-GROUPS on beets: the reference workflow's holiday facts (examples/beets/
holiday-facts.yaml) as beets item queries, and the `holiday-check` query that combines them
with OR and NOT (CHOICE-GROUPS-12, Open question 2). Contract tests: they pin the beets
query behavior the example relies on."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

from rifferr.beets_config import inspect_config
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot
from rifferr.steps.tags_choose import with_facts
from tests.backends.beets.conftest import BeetsEnv, seed

EXAMPLES = Path(__file__).parents[4] / "examples"
EXAMPLE = EXAMPLES / "beets" / "holiday-facts.yaml"


def _holiday_query() -> str:
    """The reference workflow's own `holiday-check` query, so this pins the example."""
    doc: Any = YAML(typ="safe").load((EXAMPLES / "workflows" / "foobar-style.yaml").read_text())
    (step,) = [s for s in doc["steps"] if s["id"] == "holiday-check"]
    return str(step["with"]["query"])


QUERY = _holiday_query()


def album(env: BeetsEnv, name: str, titles: list[str], genres: list[str]) -> AlbumSnapshot:
    backend = env.backend(EXAMPLE.read_text())
    seed(
        backend,
        [
            {
                "albumartist": "Bad Religion",
                "album": name,
                "genres": genres,
                "items": [{"title": t, "track": n} for n, t in enumerate(titles, 1)],
            }
        ],
    )
    (found,) = [a for a in backend.query(Selection()) if a.fields["album"] == name]
    return found


@pytest.mark.parametrize(
    ("name", "titles", "christmas", "halloween"),
    [
        ("Christmas Songs", ["White Christmas", "American Jesus"], 2, 0),
        ("Recipe", ["Sleigh Ride", "Generator"], 1, 0),
        ("Recipe", ["Season's Greetings"], 1, 0),
        ("Recipe", ["Santa Monica", "Holiday", "Carol"], 0, 0),
        ("Recipe", ["This Is Halloween", "Trick or Treat"], 0, 2),
        ("Recipe", ["Ghost Town", "Zombie"], 0, 0),
        ("Christmas", ["Noël"], 1, 0),
    ],
)
def test_CHOICE_GROUPS_12_holiday_facts_count_titles_and_album_names(
    beets_env: BeetsEnv, name: str, titles: list[str], christmas: int, halloween: int
) -> None:
    found = album(beets_env, name, titles, ["Punk"])
    backend = beets_env.backend(EXAMPLE.read_text())
    facts = backend.album_facts(found)
    if name == "Christmas Songs" or name == "Christmas":
        christmas = len(titles)  # the album name matches on every item
    assert (facts["rf_christmas_hits"], facts["rf_halloween_hits"]) == (christmas, halloween)


@pytest.mark.parametrize(
    ("titles", "genres", "flagged"),
    [
        (["Silent Night"], ["Punk"], True),
        (["Silent Night"], ["Christmas"], False),
        (["Monster Mash"], ["Punk"], True),
        (["Monster Mash"], ["Halloween"], False),
        (["Monster Mash"], ["Christmas"], True),
        (["Generator"], ["Punk"], False),
    ],
)
def test_CHOICE_GROUPS_12_holiday_query_combines_or_and_not(
    beets_env: BeetsEnv, titles: list[str], genres: list[str], flagged: bool
) -> None:
    found = album(beets_env, "Recipe", titles, genres)
    backend = beets_env.backend(EXAMPLE.read_text())
    assert backend.matches(QUERY, with_facts(backend, found, QUERY)) is flagged


def test_CHOICE_GROUPS_12_fact_queries_come_from_the_beets_config(beets_env: BeetsEnv) -> None:
    backend = beets_env.backend(EXAMPLE.read_text())
    assert sorted(backend.album_fact_queries()) == ["christmas_hits", "halloween_hits"]
    assert inspect_config(beets_env.beetsdir).album_facts == ["christmas_hits", "halloween_hits"]

"""release-suffixes.yaml's likely-live step on beets: the `live_tracks` album fact
(examples/beets/live-facts.yaml) and likely-live.yaml's share threshold. Contract tests:
they pin the beets query behavior the example relies on."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.backends.beets.conftest import BeetsEnv, seed
from tests.tagscript.test_reference_scripts import changes, load

FACTS = Path(__file__).parents[4] / "examples" / "beets" / "live-facts.yaml"
LIVE = {"albumtypes": ["album", "live"]}


@pytest.mark.parametrize(
    ("name", "titles", "fields", "expected"),
    [
        ("Show", ["One (Live)", "Two [Live at Wembley]", "Three"], {}, LIVE),
        ("Show", ["One - Live 1999", "Two - Live 1999"], {}, LIVE),
        ("Live at Budokan", ["One", "Two"], {}, LIVE),
        ("MTV Unplugged", ["One"], {}, LIVE),
        ("Show", ["One (Live)", "Two", "Three"], {}, {}),  # a third isn't most
        ("Show", ["Live Forever", "Alive", "Live and Let Die"], {}, {}),
        ("Live Through This", ["Violet"], {}, {}),
        ("Show", ["One (Live)"], {"albumtypes": ["album", "live"]}, {}),  # already marked
        ("Show (Live)", ["One (Live)"], {}, {}),  # release-types.yaml handles the name
    ],
)
def test_ALBUM_FACTS_10_likely_live_from_track_share(
    beets_env: BeetsEnv,
    name: str,
    titles: list[str],
    fields: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    backend = beets_env.backend(FACTS.read_text())
    album = {"albumartist": "Band", "album": name, "albumtypes": ["album"], **fields}
    items = [{"title": t, "track": n} for n, t in enumerate(titles, 1)]
    seed(backend, [{**album, "items": items}])
    assert changes(backend, load("likely-live.yaml")) == expected


def test_ALBUM_FACTS_10_without_the_fact_nothing_is_proposed(beets_env: BeetsEnv) -> None:
    backend = beets_env.backend()
    seed(
        backend,
        [{"albumartist": "Band", "album": "Show", "items": [{"title": "One (Live)", "track": 1}]}],
    )
    assert changes(backend, load("likely-live.yaml")) == {}

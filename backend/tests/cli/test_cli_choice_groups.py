"""``rifferr validate --profile`` checks ``show_tracks`` fact names against the profile's
beets config (F-CHOICE-GROUPS CHOICE-GROUPS-13)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.cli.conftest import cli, make_profile
from tests.conftest import wf

FACTS = '\nrifferr:\n  album_facts:\n    christmas_hits: "title::(?i)christmas"\n'


def step(facts: str) -> str:
    return wf(
        "{id: holiday, uses: tags.choose, with: {query: 'rf_christmas_hits:1..', "
        f"show_tracks: {{facts: [{facts}]}}, custom: [genres]}}}}"
    )


def test_CHOICE_GROUPS_13_unknown_fact_is_a_validation_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_profile(tmp_path)
    config = tmp_path / "beets-main" / "config.yaml"
    config.write_text(config.read_text() + FACTS)
    good, bad = tmp_path / "good.yaml", tmp_path / "bad.yaml"
    good.write_text(step("christmas_hits"))
    bad.write_text(step("christmas_hits, halloween_hits"))
    assert cli("validate", "--profile", "main", str(good)) == 0
    assert cli("validate", "--profile", "main", str(bad)) == 1
    out = capsys.readouterr().out
    assert "unknown album fact 'halloween_hits'" in out
    assert "configured: christmas_hits" in out
    assert cli("validate", str(bad)) == 0  # without a profile the names aren't known

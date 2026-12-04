"""F-EDITION-COMPARE facts gathering: read-only, bounded, inside the album folder."""

from __future__ import annotations

import codecs
from pathlib import Path

import pytest

from rifferr.backends.edition_facts import folder_contents
from rifferr.core.editions import MAX_LOG_BYTES, MAX_LOG_FILES, EditionRules, EditionRulesError
from rifferr.edition_rules import load_rules

RULES = EditionRules()


def test_EDITION_COMPARE_4_bounded_reads(tmp_path: Path) -> None:
    for n in range(MAX_LOG_FILES + 5):
        (tmp_path / f"{n:02}.log").write_text("x")
    (tmp_path / "big.txt").write_text("a" * (MAX_LOG_BYTES + 10))
    (tmp_path / "01.flac").write_bytes(b"fLaC")
    files, logs, notes = folder_contents(str(tmp_path), RULES)
    assert len(logs) == MAX_LOG_FILES
    assert "01.flac" in files
    assert notes == []
    _, logs, _ = folder_contents(str(tmp_path), RULES.model_copy(update={"logs": ["*.TXT"]}))
    assert len(logs["big.txt"]) == MAX_LOG_BYTES


def test_EDITION_COMPARE_4_no_symlinks_out_and_utf16_notes(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("turntable")
    album = tmp_path / "album"
    (album / "Disc 1").mkdir(parents=True)
    (album / "link.txt").symlink_to(secret)
    (album / "Disc 1" / "lineage.txt").write_bytes(
        codecs.BOM_UTF16_LE + "Rega turntable".encode("utf-16-le")
    )
    files, logs, _ = folder_contents(str(album), RULES)
    assert "link.txt" not in files
    assert logs == {"Disc 1/lineage.txt": "Rega turntable"}


def test_EDITION_COMPARE_4_missing_folder_notes_it(tmp_path: Path) -> None:
    assert folder_contents(str(tmp_path / "gone"), RULES) == ([], {}, ["folder not found"])


def test_EDITION_COMPARE_2_rules_file_stays_in_the_profile(tmp_path: Path) -> None:
    with pytest.raises(EditionRulesError, match="leaves the profile folder"):
        load_rules(tmp_path, "../elsewhere.yaml", ())
    with pytest.raises(EditionRulesError, match=r"missing\.yaml"):
        load_rules(tmp_path, "missing.yaml", ())

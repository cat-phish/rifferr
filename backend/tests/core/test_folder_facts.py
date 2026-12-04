"""C-FOLDER-FACTS, pure part: globs, regexes, decoding, the album folder."""

from __future__ import annotations

import codecs

import pytest
from pydantic import ValidationError

from rifferr.core.folder_facts import MAX_BYTES, FolderFact, album_folder, count, decode

CHAIN = "(?i)turntable|cartridge|phono"
FACTS = {
    "vinyl_txt": FolderFact(glob="*.txt", contains=CHAIN),
    "logs": FolderFact(glob="*.LOG"),
}


def counts(files: dict[str, bytes]) -> dict[str, int]:
    return count(FACTS, list(files), lambda rel: files[rel])


def test_FOLDER_FACTS_1_glob_and_contains_case_insensitive() -> None:
    files = {
        "lineage.TXT": b"Rega RP3 TURNTABLE",
        "Disc 1/record info.txt": b"moving magnet cartridge",
        "notes.txt": b"ripped from CD",
        "rip.log": b"EAC",
    }
    assert counts(files) == {"vinyl_txt": 2, "logs": 1}


def test_FOLDER_FACTS_1_glob_matches_the_file_name_not_the_folder() -> None:
    assert counts({"x.txt/readme.md": b"turntable"}) == {"vinyl_txt": 0, "logs": 0}


def test_FOLDER_FACTS_1_bad_regex_is_rejected() -> None:
    with pytest.raises(ValidationError, match="not a valid regex"):
        FolderFact(glob="*.txt", contains="(unclosed")


def test_FOLDER_FACTS_2_album_folder_is_the_deepest_common_folder() -> None:
    assert album_folder(["/m/A/Disc 1/01.flac", "/m/A/Disc 2/01.flac"]) == "/m/A"
    assert album_folder(["/m/A/01.flac", "/m/A/02.flac"]) == "/m/A"


def test_FOLDER_FACTS_3_utf16_with_bom_and_latin1() -> None:
    utf16 = codecs.BOM_UTF16_LE + "Phono preamp".encode("utf-16-le")
    assert decode(utf16) == "Phono preamp"
    assert decode("Plattenspieler für Vinyl".encode("latin-1")) == "Plattenspieler für Vinyl"
    assert counts({"lineage.txt": utf16}) == {"vinyl_txt": 1, "logs": 0}


def test_FOLDER_FACTS_3_only_the_first_bytes_are_matched() -> None:
    late = b"x" * MAX_BYTES + b"turntable"
    assert counts({"a.txt": late}) == {"vinyl_txt": 0, "logs": 0}


def test_FOLDER_FACTS_3_unreadable_file_counts_as_no_match_and_is_noted() -> None:
    notes: list[str] = []

    def read(rel: str) -> bytes:
        raise PermissionError(13, "Permission denied")

    assert count(FACTS, ["a.txt", "b.log"], read, notes.append) == {"vinyl_txt": 0, "logs": 1}
    assert notes == ["folder facts: can't read a.txt: Permission denied"]


def test_FOLDER_FACTS_6_no_item_paths_means_no_folder() -> None:
    assert album_folder([]) is None

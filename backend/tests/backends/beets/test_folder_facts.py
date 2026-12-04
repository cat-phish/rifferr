"""C-FOLDER-FACTS on beets: config, typed facts in queries and templates, startup checks."""

from __future__ import annotations

from pathlib import Path

import pytest
from beets.library import Album, Item

from rifferr.backends.beets import BeetsBackend, config
from rifferr.core.selection import Selection
from rifferr.tagscript.evaluator import run_script
from rifferr.tagscript.loader import parse_script
from tests.backends.beets.conftest import BeetsEnv

CONFIG = """
rifferr:
  folder_facts:
    vinyl_txt: { glob: "*.txt", contains: "(?i)turntable|cartridge|phono" }
"""


def seed_on_disk(backend: BeetsBackend, folder: Path, notes: dict[str, str]) -> None:
    """One album whose two items sit in ``folder/Disc N`` with ``notes`` beside them."""
    paths = [folder / "Disc 1" / "01.flac", folder / "Disc 2" / "01.flac"]
    for p in paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"fLaC")
    for name, text in notes.items():
        (folder / name).write_text(text)
    with backend.library() as lib:
        items = [
            Item(path=str(p).encode(), album="Grace", albumartist="Jeff Buckley", title=f"t{n}")
            for n, p in enumerate(paths)
        ]
        album: Album = lib.add_album(items)
        album.store()


def changes(env: BeetsEnv, notes: dict[str, str], text: str) -> dict[str, object]:
    backend = env.backend(CONFIG)
    seed_on_disk(backend, env.root / "music" / "Grace", notes)
    script, errors = parse_script(text, "t.yaml", str)
    assert script is not None, errors
    (album,) = backend.query(Selection())
    result = run_script(script, album, backend)
    assert result.error is None, result.error
    return {d.field: d.after for d in result.diffs() if d.target.id == album.id}


WHEN = 'actions:\n  - when: "rf_vinyl_txt:1.."\n    set: { comments: vinyl? }\n'


def test_FOLDER_FACTS_1_FOLDER_FACTS_4_fact_in_a_when_query(beets_env: BeetsEnv) -> None:
    notes = {"Disc 1/lineage.txt": "Rega RP3 turntable"}
    assert changes(beets_env, notes, WHEN) == {"comments": "vinyl?"}


def test_FOLDER_FACTS_1_no_match_without_the_words(beets_env: BeetsEnv) -> None:
    assert changes(beets_env, {"info.txt": "EAC secure rip"}, WHEN) == {}


def test_FOLDER_FACTS_4_fact_in_a_template(beets_env: BeetsEnv) -> None:
    notes = {"a.txt": "phono", "b.txt": "cartridge"}
    script = "actions:\n  - set: { comments: '$rf_vinyl_txt notes' }\n"
    assert changes(beets_env, notes, script) == {"comments": "2 notes"}


def test_FOLDER_FACTS_6_album_without_files_on_disk_gets_zero(beets_env: BeetsEnv) -> None:
    backend = beets_env.backend(CONFIG)
    with backend.library() as lib:
        lib.add_album([Item(path=b"/nowhere/01.flac", album="X", albumartist="Y")])
    (album,) = backend.query(Selection())
    assert backend.album_facts(album)["rf_vinyl_txt"] == 0


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ('  folder_facts:\n    items: { glob: "*" }\n', r"folder_facts\.items has the same name"),
        (
            '  album_facts:\n    live: "title:x"\n  folder_facts:\n    share_live: { glob: "*" }\n',
            r"folder_facts\.share_live",
        ),
        ('  folder_facts:\n    x: { glob: "*", contains: "(" }\n', r"not a valid regex"),
    ],
)
def test_FOLDER_FACTS_5_bad_or_colliding_name_stops_startup(
    beets_env: BeetsEnv, extra: str, message: str
) -> None:
    with pytest.raises(config.BeetsConfigError, match=message):
        beets_env.backend("rifferr:\n" + extra)


EXAMPLES = Path(__file__).parents[4] / "examples"


def vinyl_step() -> tuple[str, str]:
    from ruamel.yaml import YAML

    doc = YAML(typ="safe").load((EXAMPLES / "workflows" / "foobar-style.yaml").read_text())
    (step,) = [s for s in doc["steps"] if s["id"] == "vinyl"]
    return step["with"]["query"], step["with"]["options"][0]["suggest"]["when"]


@pytest.mark.parametrize(
    ("album", "notes", "media", "source", "asked", "suggested"),
    [
        ("Grace", {"Disc 1/lineage.txt": "Audio-Technica cartridge"}, "", "", True, True),
        ("Grace", {"lineage.txt": "Parks Audio Budgie Phono Preamp"}, "", "", True, True),
        ("Grace", {"rip.log": "Exact Audio Copy, secure mode"}, "", "", False, False),
        # "phono" alone is CD release-note text, not a turntable chain
        ("Grace", {"info.nfo": "Phonographic Copyright (p) Phonogram"}, "", "", False, False),
        ("Grace", {}, "Vinyl", "", True, False),  # beets' media alone: asked, not suggested
        ("Grace", {"rip.log": "Exact Audio Copy V1.6"}, "Vinyl", "", False, False),  # CD log
        ("Grace", {}, "", "Grace [Vinyl 24-96]", True, True),  # BEETS-IMPORT-21 folder name
        ("Grace (Vinyl)", {"lineage.txt": "phono preamp"}, "", "", False, True),  # done already
    ],
)
def test_FOLDER_FACTS_7_reference_vinyl_review(
    beets_env: BeetsEnv,
    album: str,
    notes: dict[str, str],
    media: str,
    source: str,
    asked: bool,
    suggested: bool,
) -> None:
    from rifferr.steps.tags_choose import with_facts

    backend = beets_env.backend((EXAMPLES / "beets" / "vinyl-facts.yaml").read_text())
    seed_on_disk(backend, beets_env.root / "music" / "Grace", notes)
    with backend.library() as lib:
        (row,) = lib.albums()
        row["album"], row["media"] = album, media
        if source:
            row["source_folder"] = source
        row.store()
    (snap,) = backend.query(Selection())
    query, when = vinyl_step()
    assert backend.matches(query, with_facts(backend, snap, query)) is asked
    assert backend.matches(when, with_facts(backend, snap, when)) is suggested


def test_EDITION_COMPARE_2a_backend_lists_folder_fact_specs(beets_env: BeetsEnv) -> None:
    specs = beets_env.backend(CONFIG).folder_fact_specs()
    assert list(specs) == ["vinyl_txt"]
    assert specs["vinyl_txt"].glob == "*.txt"


def test_EDITION_COMPARE_4_backend_edition_facts_for_a_library_album(beets_env: BeetsEnv) -> None:
    from rifferr.core.editions import EditionRules

    backend = beets_env.backend(CONFIG)
    seed_on_disk(backend, beets_env.root / "music" / "Grace", {"lineage.txt": "Rega turntable"})
    (album,) = backend.query(Selection())
    rules = EditionRules.model_validate(
        {"signals": [{"name": "v", "label": "Vinyl", "when": {"fact": "vinyl_txt"}}]}
    )
    facts = backend.edition_facts(album, rules)
    assert facts.folder == "Grace"
    assert facts.facts == {"vinyl_txt": 1}
    assert facts.logs == {"lineage.txt": "Rega turntable"}
    assert "Disc 1/01.flac" in facts.files

"""S-TAGS-CHOOSE on beets: ``%genre_root`` (TAGS-CHOOSE-9) and "This is one artist"
writing the artist-name rules (TAGS-CHOOSE-13)."""

from __future__ import annotations

import pytest

from rifferr.backends.beets.genres import genre_root, tree_path
from rifferr.core.selection import Selection
from rifferr.tagscript.evaluator import run_script
from rifferr.tagscript.models import TagScript
from tests.backends.beets.conftest import BeetsEnv, seed

RULES = '# known bands\njoiners: [" & ", "/"]\nnames: [Simon & Garfunkel]  # duo\n'


def test_TAGS_CHOOSE_9_lastgenre_ships_its_genre_tree() -> None:
    path = tree_path()
    assert path is not None
    assert path.name == "genres-tree.yaml"


@pytest.mark.parametrize(
    ("value", "root"),
    [
        ("Deep House", "Electronic"),
        ("post-punk", "Rock"),
        ("Rock", "Rock"),
        ("Hip Hop", "Hip Hop"),
        ("Not A Genre", "Not A Genre"),
    ],
)
def test_TAGS_CHOOSE_9_genre_root(value: str, root: str) -> None:
    assert genre_root(value) == root


def test_TAGS_CHOOSE_9_genre_root_in_beets_templates(beets_env: BeetsEnv) -> None:
    backend = beets_env.backend("")
    seed(backend, [{"albumartist": "A", "album": "X", "items": [{"title": "t"}]}])
    (album,) = backend.query(Selection())
    assert backend.evaluate("%genre_root{Deep House}", album) == "Electronic"


def test_TAGS_CHOOSE_13_add_artist_name_keeps_comments(beets_env: BeetsEnv) -> None:
    path = beets_env.beetsdir / "artist-names.yaml"
    path.write_text(RULES)
    backend = beets_env.backend("rifferr:\n  artist_names: artist-names.yaml\n")
    assert backend.artist_names().has_joiner("AC/DC")
    assert "added 'AC/DC'" in backend.add_artist_name("AC/DC")
    text = path.read_text()
    assert text.startswith("# known bands")
    assert "# duo" in text
    assert not backend.artist_names().has_joiner("AC/DC")
    assert "already" in backend.add_artist_name("AC/DC")


def test_TAGS_CHOOSE_13_without_a_rules_file_says_how_to_set_one(beets_env: BeetsEnv) -> None:
    backend = beets_env.backend("")
    with pytest.raises(ValueError, match=r"rifferr\.artist_names"):
        backend.add_artist_name("AC/DC")


def test_ALBUM_FACTS_7a_remove_artist_name_keeps_comments_and_joiners(
    beets_env: BeetsEnv,
) -> None:
    path = beets_env.beetsdir / "artist-names.yaml"
    path.write_text(RULES)
    backend = beets_env.backend("rifferr:\n  artist_names: artist-names.yaml\n")
    backend.add_artist_name("AC/DC")
    assert "removed" in backend.remove_artist_name("  simon & GARFUNKEL ")  # case, spaces
    text = path.read_text()
    assert text.startswith("# known bands")
    assert backend.artist_names().names == ("AC/DC",)
    assert backend.artist_names().joiners == (" & ", "/")
    assert "not a known name" in backend.remove_artist_name("Nobody")
    assert backend.artist_names_file() == str(path)


def test_TAGSCRIPT_9_split_by_joiners_uses_the_profile_rules(beets_env: BeetsEnv) -> None:
    (beets_env.beetsdir / "artist-names.yaml").write_text(RULES)
    backend = beets_env.backend("rifferr:\n  artist_names: artist-names.yaml\n")
    seed(
        backend,
        [{"albumartist": "A & B/Simon & Garfunkel", "album": "X", "items": [{"title": "t"}]}],
    )
    (album,) = backend.query(Selection())
    script = TagScript.model_validate(
        {
            "actions": [
                {"copy": {"from": "albumartist", "to": "albumartists"}},
                {"split": {"field": "albumartists", "by_joiners": True}},
            ]
        }
    )
    result = run_script(script, album, backend)
    assert result.error is None
    (diff,) = [d for d in result.diffs() if d.field == "albumartists"]
    assert diff.after == ["A", "B", "Simon & Garfunkel"]

"""Named search-link lists and the Search links settings section (F-SEARCH-LINKS)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from rifferr.core.profile import ProfileLoadError
from rifferr.core.search_links import ChoiceSettings, builtin_link_lists
from rifferr.profile_store import create_profile, load_profile
from rifferr.settings import SECTIONS, SearchLinksSettings, file_hash, save_section

LINKS = SECTIONS["search_links"]
START = """\
# my profile
backend: beets
covers:
  min_size: 400  # small is fine
choices:
  search_links:
    # label pages
    labels:
      - {name: Discogs, url: "https://www.discogs.com/search/?q={query}&type=label"}  # keep
"""


@pytest.fixture
def root(tmp_path: Path) -> Path:
    root = tmp_path / "config"
    (tmp_path / "beets").mkdir()
    create_profile(root, "main", beetsdir=tmp_path / "beets")
    path(root).write_text(START, encoding="utf-8")
    return root


def path(root: Path) -> Path:
    return root / "profiles" / "main" / "profile.yaml"


def read(root: Path) -> SearchLinksSettings:
    value = LINKS.read(load_profile(root, "main", env={}))
    assert isinstance(value, SearchLinksSettings)
    return value


def save(root: Path, value: SearchLinksSettings) -> str:
    save_section(root, "main", LINKS, value, file_hash(path(root).read_bytes()), env={})
    return path(root).read_text(encoding="utf-8")


def test_SEARCH_LINKS_2_named_lists_validated_like_cover_links() -> None:
    ok = ChoiceSettings.model_validate(
        {"search_links": {"labels": [{"name": "X", "url": "https://x.example/?q={artist}"}]}}
    )
    assert ok.link_list("labels") is not None
    bad = [
        {"Bad Name": []},
        {"x": [{"name": "X", "url": "ftp://x.example/{artist}"}]},
        {"x": [{"name": "X", "url": "https://{artist}.example/"}]},
        {"x": [{"name": "X", "url": "https://x.example/?q={genre}"}]},
        {
            "x": [
                {"name": "X", "url": "https://a.example/"},
                {"name": "X", "url": "https://b.example/"},
            ]
        },
    ]
    for lists in bad:
        with pytest.raises(ValidationError):
            ChoiceSettings.model_validate({"search_links": lists})


def test_SEARCH_LINKS_2_profile_load_refuses_bad_entry(root: Path) -> None:
    path(root).write_text(
        "backend: beets\nchoices:\n  search_links:\n    x: [{name: X, url: 'http://{album}/'}]\n",
        encoding="utf-8",
    )
    with pytest.raises(ProfileLoadError, match=r"choices\.search_links"):
        load_profile(root, "main", env={})


def test_SEARCH_LINKS_3_builtin_artist_list_kept_unless_named() -> None:
    assert [link.name for link in ChoiceSettings().link_list("artist") or []] == [
        "Discogs",
        "RateYourMusic",
        "Last.fm",
    ]
    assert all("{artist}" in link.url for link in builtin_link_lists()["artist"])
    assert all("{query}" in link.url for link in builtin_link_lists()["release"])
    assert ChoiceSettings.model_validate({"search_links": {"artist": []}}).link_list("artist") == []
    assert ChoiceSettings().link_list("labels") is None


def test_SEARCH_LINKS_9_read_marks_defaults(root: Path) -> None:
    value = read(root)
    assert value.covers.default
    assert value.covers.builtin
    assert value.choices["artist"].default
    assert value.choices["artist"].builtin
    assert not value.choices["labels"].default
    assert not value.choices["labels"].builtin


def test_SEARCH_LINKS_10_remove_default_entry_writes_list_keeps_comments(root: Path) -> None:
    value = read(root)
    artist = value.choices["artist"]
    value.choices["artist"] = artist.model_copy(
        update={"links": [x for x in artist.links if x.name != "RateYourMusic"], "default": False}
    )
    text = save(root, value)
    assert "min_size: 400  # small is fine" in text
    assert "# label pages" in text
    assert "# keep" in text
    assert "covers:\n  min_size" in text
    assert "search_links:\n    # label" in text
    after = read(root)
    assert [x.name for x in after.choices["artist"].links] == ["Discogs", "Last.fm"]
    assert not after.choices["artist"].default


def test_SEARCH_LINKS_9_restore_defaults_drops_key_and_empty_stays_empty(root: Path) -> None:
    value = read(root)
    value.choices["artist"] = value.choices["artist"].model_copy(
        update={"links": [], "default": False}
    )
    value.covers = value.covers.model_copy(update={"links": [], "default": False})
    save(root, value)
    after = read(root)
    assert after.choices["artist"].links == []
    assert not after.choices["artist"].default
    assert after.covers.links == []
    assert not after.covers.default
    after.choices["artist"] = after.choices["artist"].model_copy(update={"default": True})
    after.covers = after.covers.model_copy(update={"default": True})
    text = save(root, after)
    assert "artist:" not in text
    assert "covers:\n  min_size: 400" in text
    assert "search_links:\n    # label" in text
    restored = read(root)
    assert restored.choices["artist"].default
    assert len(restored.choices["artist"].links) == 3
    assert restored.covers.default


def test_SEARCH_LINKS_8_delete_added_list_and_refuse_restore_without_builtin(root: Path) -> None:
    value = read(root)
    del value.choices["labels"]
    text = save(root, value)
    assert "choices" not in text
    with pytest.raises(ValidationError, match="no built-in entries"):
        SearchLinksSettings.model_validate(
            {"covers": {"default": True}, "choices": {"labels": {"default": True}}}
        )


def test_SEARCH_LINKS_15_album_strip_round_trips_and_empty_drops_the_key(root: Path) -> None:
    path(root).write_text(
        START + "search:\n  # trims\n  album_strip: ['\\s*\\(Deluxe\\)$']  # deluxe\n",
        encoding="utf-8",
    )
    value = read(root)
    assert value.album_strip == [r"\s*\(Deluxe\)$"]
    text = save(root, value)
    assert "# trims" in text
    assert "# deluxe" in text
    value.album_strip = [r"\s*\(Deluxe\)$", r"^The "]
    save(root, value)
    assert read(root).album_strip == [r"\s*\(Deluxe\)$", r"^The "]
    value.album_strip = []
    text = save(root, value)
    assert "\nsearch:" not in text
    assert "# label pages" in text

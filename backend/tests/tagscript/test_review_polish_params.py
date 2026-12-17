"""Opt-in ``group_by`` and list-valued ``search_links`` on ``tags.choose``, and their use in
the reference workflow (F-REVIEW-POLISH REVIEW-POLISH-1 to -3, -5)."""

from __future__ import annotations

import pytest

from rifferr.core.search_links import link_names
from rifferr.steps.tags_choose import TagsChooseParams
from tests.tagscript.test_reference_choices import step_params


def test_REVIEW_POLISH_1_group_by_is_unset_by_default() -> None:
    assert TagsChooseParams.model_validate({"custom": ["genres"]}).group_by is None


def test_REVIEW_POLISH_1_group_default_needs_group_by() -> None:
    with pytest.raises(ValueError, match="group_default needs group_by"):
        TagsChooseParams.model_validate({"custom": ["genres"], "group_default": True})
    ok = {"custom": ["genres"], "group_default": True, "group_by": "albumartist"}
    assert TagsChooseParams.model_validate(ok).group_default


def test_REVIEW_POLISH_1_remember_needs_by_without_group_by() -> None:
    remember = {"file": "memory.yaml"}
    with pytest.raises(ValueError, match="remember needs by"):
        TagsChooseParams.model_validate({"custom": ["genres"], "remember": remember})
    with_by = {"custom": ["genres"], "remember": {**remember, "by": "albumartist"}}
    assert TagsChooseParams.model_validate(with_by).remember is not None


def test_REVIEW_POLISH_2_main_yaml_groups_only_where_asked() -> None:
    grouped = {"genre-bucket": True, "holiday-check": False}
    grouped |= {"artist-variants": False, "artist-names": False}
    for step_id, default in grouped.items():
        p = step_params(step_id)
        assert (step_id, p.group_by, p.group_default) == (step_id, "albumartist", default)
    for step_id in ("album-kind", "vinyl", "dates-missing"):
        assert (step_id, step_params(step_id).group_by) == (step_id, None)


def test_REVIEW_POLISH_3_search_links_takes_one_name_or_a_list() -> None:
    def links(value: object) -> list[str]:
        p = TagsChooseParams.model_validate({"custom": ["g"], "search_links": value})
        return link_names(p.search_links)

    assert links("artist") == ["artist"]
    assert links(["release", "artist", "release"]) == ["release", "artist"]
    assert link_names(TagsChooseParams.model_validate({"custom": ["g"]}).search_links) == []
    for bad in ([], ["Bad Name"], "Bad Name"):
        with pytest.raises(ValueError, match="search_links"):
            links(bad)


def test_REVIEW_POLISH_5_main_yaml_shows_artist_and_release_links() -> None:
    for step_id in ("genre-bucket", "vinyl"):
        assert link_names(step_params(step_id).search_links) == ["artist", "release"]

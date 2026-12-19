"""The album search name: patterns from workflow actions, manual regexes and stripping
(F-SEARCH-LINKS SEARCH-LINKS-11 to -13)."""

from __future__ import annotations

from pathlib import Path

import pytest

from rifferr.core.covers import CoverQuery
from rifferr.core.profile import Profile, ProfileLoadError
from rifferr.core.search_name import DerivedPattern, action_patterns, album_pattern, search_name
from rifferr.profile_store import create_profile, load_profile
from rifferr.search_names import (
    album_patterns,
    derived_patterns,
    profile_patterns,
    search_album,
    search_query,
)

WORKFLOW = """\
name: tidy
vars:
  edition: {default: " (Remaster)"}
steps:
  - id: kind
    uses: tags.choose
    with:
      options:
        - label: Vinyl
          actions:
            - set: {album: "$album (Vinyl)"}
        - label: Plain
          actions: []
  - id: inline
    uses: tags.script
    with:
      actions:
        - set: {album: "$album{{ vars.edition }}"}
        - set: {album: "$kind_artists - $album"}
        - set: {album: "$album"}
  - id: file
    uses: tags.script
    with:
      script: types.yaml
"""
SCRIPT = """\
actions:
  - set: {album: "$album (EP)"}
"""


@pytest.fixture
def root(tmp_path: Path) -> Path:
    root = tmp_path / "config"
    (tmp_path / "beets").mkdir()
    folder = create_profile(root, "main", beetsdir=tmp_path / "beets")
    (folder / "workflows").mkdir(exist_ok=True)
    (folder / "workflows" / "tidy.yaml").write_text(WORKFLOW, encoding="utf-8")
    (folder / "scripts").mkdir(exist_ok=True)
    (folder / "scripts" / "types.yaml").write_text(SCRIPT, encoding="utf-8")
    return root


def profile(root: Path) -> Profile:
    return load_profile(root, "main")


@pytest.mark.parametrize(
    ("template", "pattern"),
    [
        ("$album (Vinyl)", r"\ \(Vinyl\)$"),
        ("Live: $album", r"^Live:\ "),
        ("[$album]", r"^\[|\]$"),
        ("${album}.", r"\.$"),
    ],
)
def test_SEARCH_LINKS_12_literal_prefix_and_suffix_escaped(template: str, pattern: str) -> None:
    assert album_pattern(template) == (pattern, None)


@pytest.mark.parametrize(
    "template", ["$kind_artists - $album", "$album%if{$year, ($year)}", "$album / $album"]
)
def test_SEARCH_LINKS_12_dynamic_templates_are_not_derived(template: str) -> None:
    pattern, reason = album_pattern(template)
    assert pattern is None
    assert reason


@pytest.mark.parametrize("template", ["$album", "$albumartist (x)", "Fixed name"])
def test_SEARCH_LINKS_12_album_alone_or_absent_contributes_nothing(template: str) -> None:
    assert album_pattern(template) == (None, None)


def test_SEARCH_LINKS_12_profile_variables_fill_before_deriving() -> None:
    actions = [{"set": {"album": "$album{{ vars.x }}"}}, {"set": {"album": "$album{{ vars.y }}"}}]
    found = action_patterns(actions, "s", {"x": " [Live]"})
    assert found[0] == DerivedPattern(
        source="s, action 1", template="$album [Live]", pattern=r"\ \[Live\]$"
    )
    assert found[1].pattern is None
    assert "vars.y" in (found[1].reason or "")


def test_SEARCH_LINKS_12_workflows_scripts_and_choice_actions_in_order(root: Path) -> None:
    found = derived_patterns(profile(root))
    assert [(d.source, d.pattern) for d in found] == [
        ("workflows/tidy.yaml: step kind, option Vinyl, action 1", r"\ \(Vinyl\)$"),
        ("workflows/tidy.yaml: step inline, action 1", r"\ \(Remaster\)$"),
        ("workflows/tidy.yaml: step inline, action 2", None),
        ("scripts/types.yaml, action 1", r"\ \(EP\)$"),
    ]
    assert found[2].reason


def test_SEARCH_LINKS_12_edited_files_reach_the_next_search(root: Path) -> None:
    p = profile(root)
    assert search_album(p, "Help (EP)") == "Help"
    (p.root / "scripts" / "types.yaml").write_text(
        'actions:\n  - set: {album: "$album (Single)"}\n', encoding="utf-8"
    )
    assert search_album(p, "Help (EP)") == "Help (EP)"
    assert search_album(p, "Help (Single)") == "Help"


def test_SEARCH_LINKS_11_stacked_patterns_repeat_until_none_matches() -> None:
    assert search_name("A (EP) (Vinyl) (EP)", [r"\ \(Vinyl\)$", r"\ \(EP\)$"]) == "A"


def test_SEARCH_LINKS_11_manual_patterns_run_first(root: Path) -> None:
    text = (root / "profiles/main/profile.yaml").read_text(encoding="utf-8")
    (root / "profiles/main/profile.yaml").write_text(
        text + "search:\n  album_strip: ['^Best ']\n", encoding="utf-8"
    )
    (root / "profiles/main/scripts/types.yaml").write_text(
        'actions:\n  - set: {album: "Best of $album"}\n', encoding="utf-8"
    )
    p = profile(root)
    assert album_patterns(p)[0] == "^Best "
    # The manual "^Best " goes first and leaves "of X", which the derived "^Best of " misses.
    assert search_album(p, "Best of X") == "of X"


def test_SEARCH_LINKS_11_empty_result_keeps_the_name() -> None:
    assert search_name(" (Vinyl)", [r"\ \(Vinyl\)$"]) == " (Vinyl)"


def test_SEARCH_LINKS_13_zero_length_match_removes_nothing() -> None:
    assert search_name("Abbey Road", [r"(?=Road)", "x*"]) == "Abbey Road"


def test_SEARCH_LINKS_13_invalid_regex_is_refused_with_its_path(root: Path) -> None:
    path = root / "profiles/main/profile.yaml"
    path.write_text(
        path.read_text(encoding="utf-8") + "search:\n  album_strip: ['ok', '(']\n",
        encoding="utf-8",
    )
    with pytest.raises(ProfileLoadError) as err:
        profile(root)
    assert "search.album_strip.1" in str(err.value) or "search.album_strip[1]" in str(err.value)


def test_SEARCH_LINKS_12_14_15_caches_unchanged_yaml_and_reloads_edits(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rifferr.search_names as names

    folder = root / "profiles/main"
    (folder / "workflows/sub").mkdir(exist_ok=True)
    called = folder / "workflows/sub/called.yaml"
    called.write_text(
        "name: called\nsteps:\n  - id: sub\n    uses: tags.script\n"
        '    with:\n      actions:\n        - set: {album: "$album (Sub)"}\n',
        encoding="utf-8",
    )
    tidy = folder / "workflows/tidy.yaml"
    tidy.write_text(
        WORKFLOW + "  - id: extra\n    uses: workflow\n    with: {workflow: sub/called.yaml}\n",
        encoding="utf-8",
    )

    counts = {"profile": 0, "workflow": 0, "script": 0}
    real_profile = names.load_profile
    real_workflow = names.load_workflow
    real_parse = names.parse

    def count_profile(r: Path, n: str) -> Profile:
        counts["profile"] += 1
        return real_profile(r, n)

    def count_workflow(text: str, source: str = "<string>") -> object:
        counts["workflow"] += 1
        return real_workflow(text, source)

    def count_parse(text: str, source: str = "<string>") -> object:
        counts["script"] += 1
        return real_parse(text, source)

    monkeypatch.setattr(names, "load_profile", count_profile)
    monkeypatch.setattr(names, "load_workflow", count_workflow)
    monkeypatch.setattr(names, "parse", count_parse)

    first = profile_patterns(root, "main", {})
    assert first is not None
    assert search_query(root, "main", CoverQuery(album="Help (EP) (Sub)")).album == "Help"
    assert counts == {"profile": 1, "workflow": 1, "script": 1}

    # Repeated calls with a fresh request cache do not re-parse unchanged YAML files.
    assert profile_patterns(root, "main", {}) is not None
    assert search_query(root, "main", CoverQuery(album="Help (EP) (Sub)")).album == "Help"
    assert counts == {"profile": 1, "workflow": 1, "script": 1}

    # Editing a called sub-workflow takes effect on the next call.
    called.write_text(
        "name: called\nsteps:\n  - id: sub\n    uses: tags.script\n"
        '    with:\n      actions:\n        - set: {album: "$album (Sub2)"}\n',
        encoding="utf-8",
    )
    assert search_query(root, "main", CoverQuery(album="Help (Sub2)")).album == "Help"
    assert counts["workflow"] == 2
    assert counts["profile"] == 1
    assert counts["script"] == 1

    # Editing a script takes effect on the next call without re-parsing profile/workflow.
    (folder / "scripts/types.yaml").write_text(
        'actions:\n  - set: {album: "$album (Single)"}\n', encoding="utf-8"
    )
    assert search_query(root, "main", CoverQuery(album="Help (Single)")).album == "Help"
    assert counts == {"profile": 1, "workflow": 2, "script": 2}

    # Editing the calling workflow takes effect on the next call.
    tidy.write_text(
        WORKFLOW + "  - id: live\n    uses: tags.script\n"
        '    with:\n      actions:\n        - set: {album: "$album [Live]"}\n',
        encoding="utf-8",
    )
    assert search_query(root, "main", CoverQuery(album="Help [Live]")).album == "Help"
    assert counts == {"profile": 1, "workflow": 3, "script": 2}

    # Editing profile.yaml takes effect on the next call.
    pfile = folder / "profile.yaml"
    pfile.write_text(
        pfile.read_text(encoding="utf-8") + "search:\n  album_strip: ['^Best ']\n",
        encoding="utf-8",
    )
    assert search_query(root, "main", CoverQuery(album="Best Help")).album == "Help"
    assert counts == {"profile": 2, "workflow": 3, "script": 2}

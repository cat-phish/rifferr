"""Read a profile's workflows and tag scripts for the search-name patterns
(F-SEARCH-LINKS SEARCH-LINKS-11, -12).

Patterns are read again on every call, so an edited workflow or script reaches the next
search without a restart. A file that doesn't load contributes nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from rifferr.core.covers import CoverQuery, CoverReview
from rifferr.core.profile import Profile, ProfileError, ProfileLoadError, merged_vars
from rifferr.core.search_name import DerivedPattern, action_patterns, search_name, strip_patterns
from rifferr.core.workflow import expand, load_workflow
from rifferr.core.workflow.yamldoc import parse
from rifferr.profile_store import WORKFLOWS_DIR, load_profile, workflow_paths
from rifferr.script_store import resolve_script
from rifferr.steps.tagscript import TagScriptStep
from rifferr.workflow_calls import read_calls

CHOOSE_STEP = "tags.choose"


def _script_actions(profile: Profile, name: str) -> object:
    path = resolve_script(profile.root, name)
    data: Any = parse(path.read_text(encoding="utf-8"), str(path)).plain()
    return cast(dict[str, Any], data).get("actions") if isinstance(data, dict) else None


def derived_patterns(profile: Profile) -> list[DerivedPattern]:
    """Every action in the profile's workflows and their scripts that sets ``album``, in
    file, step and action order. A script several steps use is listed once."""
    folder = profile.root / WORKFLOWS_DIR
    out: list[DerivedPattern] = []
    seen: set[str] = set()

    def add(found: list[DerivedPattern]) -> None:
        for d in found:
            if d.source not in seen:
                seen.add(d.source)
                out.append(d)

    for path in workflow_paths(folder):
        try:
            wf, doc = load_workflow(path.read_text(encoding="utf-8"), path.name)
            wf = expand(wf, read_calls(folder, wf, doc, caller=path))
        except Exception:  # a broken workflow can't run, so it changes no album names
            continue
        variables = merged_vars(profile.vars, wf.vars)
        for step in wf.steps:
            where = f"{WORKFLOWS_DIR}/{path.name}: step {step.id}"
            if step.uses == TagScriptStep.name:
                add(action_patterns(step.with_.get("actions"), where, variables))
                script = step.with_.get("script")
                if isinstance(script, str):
                    try:
                        actions = _script_actions(profile, script)
                    except Exception:  # missing or unreadable: the step fails on its own
                        continue
                    add(action_patterns(actions, f"scripts/{script}", variables))
            elif step.uses == CHOOSE_STEP:
                options = step.with_.get("options")
                for option in cast(list[Any], options) if isinstance(options, list) else []:
                    if isinstance(option, dict):
                        option = cast(dict[str, Any], option)
                        label = f"{where}, option {option.get('label')}"
                        add(action_patterns(option.get("actions"), label, variables))
    return out


def album_patterns(profile: Profile) -> list[str]:
    """The profile's manual strip regexes, then the derived ones (SEARCH-LINKS-11)."""
    return strip_patterns(profile.search.album_strip, derived_patterns(profile))


def search_album(profile: Profile, album: str) -> str:
    return search_name(album, album_patterns(profile))


def profile_patterns(
    config_root: Path, name: str, cache: dict[str, tuple[Profile, list[str]] | None]
) -> tuple[Profile, list[str]] | None:
    """The profile and its ``album_patterns``, read once per ``cache`` (one queue load);
    None: the profile doesn't load."""
    if name not in cache:
        try:
            p = load_profile(config_root, name)
            cache[name] = (p, album_patterns(p))
        except (ProfileError, ProfileLoadError):
            cache[name] = None
    return cache[name]


def search_query(
    config_root: Path, profile: str, query: CoverQuery, patterns: list[str] | None = None
) -> CoverQuery:
    """``query`` with its album as the profile's search name now (COVER-PICKER-23). Stripping
    twice changes nothing, so a query the step already stripped is served as stored, and an
    older one gets the search name too. A profile that doesn't load leaves it as it is.
    ``patterns``: the profile's ``album_patterns``, when the caller already read them."""
    if patterns is None:
        try:
            patterns = album_patterns(load_profile(config_root, profile))
        except (ProfileError, ProfileLoadError):
            return query
    return query.model_copy(update={"album": search_name(query.album, patterns)})


def with_search_query(
    config_root: Path, review: CoverReview, patterns: list[str] | None = None
) -> CoverReview:
    """The review with its query album as the search name, also for a review stored before
    B-237 (COVER-PICKER-23). The stored review is unchanged."""
    query = search_query(config_root, review.profile, review.query, patterns)
    return review.model_copy(update={"query": query})

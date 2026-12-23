"""The ``library.editions`` step (S-LIBRARY-EDITIONS): tell duplicate copies already in the
library apart and propose album-title suffixes for review.

In library scope (the default) it is a ``selects`` step, like ``library.select``: it finds
the library's duplicate groups with the backend's ``find_duplicates`` (LIBRARY-EDITIONS-1,
-7), compares each group by the rules (F-EDITION-COMPARE), proposes one rename per copy
that gets a suffix, and picks the albums it proposed on as the run's lanes, so they wait
for the review.

In run scope (F-EDITION-RENAMES EDITION-RENAMES-1, -2) it works on the run's own albums:
each one with another copy in the library gets an Edition review that holds its lane.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from typing import Any, ClassVar, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rifferr.backends.base import BackendCapabilities
from rifferr.core.changeset import ChangeSetAI, ChangeSetProposal
from rifferr.core.edition_reviews import EditionRequest, prefill
from rifferr.core.editions import (
    EDITION_TASK,
    NO_SIGNAL,
    EditionAI,
    EditionFacts,
    EditionRules,
    EditionRulesError,
    EditionVerdict,
    ai_input,
    compare,
    normalize_title,
    with_ai,
)
from rifferr.core.library import DuplicateGroup
from rifferr.core.snapshot import AlbumSnapshot, label
from rifferr.edition_rules import load_rules
from rifferr.engine import StepContext, StepResult
from rifferr.engine.steps import AIUnavailableError, StepFailure

AIMode = Literal["off", "unsure", "always"]


class EditionsParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(default="", description="A beets query narrowing the albums; default all")
    rules: str | None = Field(
        default=None,
        description="Edition rules file, relative to the profile folder; default the "
        "profile's editions.rules",
    )
    ai: AIMode = Field(
        default="off",
        description="Ask the edition.compare AI task for unsure groups or every group; its "
        "renames always wait for review",
    )
    match: Literal["exact", "loose"] = Field(
        default="loose",
        description="exact: same album artist and album; loose: titles that differ only in "
        "punctuation, ignored endings or extra words, or one release group",
    )
    limit: int = Field(default=200, ge=1, le=5000, description="Groups at most")
    scope: Literal["library", "run"] = Field(
        default="library",
        description="library: the library's duplicate groups; run: each album of this run "
        "with another copy in the library gets an Edition review (EDITION-RENAMES-1)",
    )
    move_with: str | None = Field(
        default=None,
        description="run scope: the id of a later library.move step, where the library "
        "copies' new titles and folders are applied (EDITION-RENAMES-6)",
    )

    @model_validator(mode="after")
    def _scoped(self) -> Self:
        if self.scope == "run" and not self.move_with:
            raise ValueError("scope: run needs move_with: a later library.move step id")
        if self.scope == "library" and self.move_with is not None:
            raise ValueError("move_with goes with scope: run")
        return self


def _library_scope(raw: Mapping[str, Any]) -> bool:
    """Library scope picks the run's albums itself; run scope works on the run's own."""
    return raw.get("scope", "library") != "run"


def _auto_problem(raw: Mapping[str, Any]) -> str | None:
    if not _library_scope(raw):
        return (
            "library.editions with scope: run always asks in an Edition review; use apply: review"
        )
    if raw.get("ai", "off") != "off":
        return (
            "library.editions with ai asks a model, so its renames wait for review; "
            "use apply: review"
        )
    return None


def _title(album: AlbumSnapshot) -> str:
    value = album.fields.get("album")
    return value if isinstance(value, str) else ""


def _told_apart(verdict: EditionVerdict, albums: Mapping[str, AlbumSnapshot]) -> bool:
    """Every copy's title already ends with a distinguishing suffix (LIBRARY-EDITIONS-5)."""
    return all(
        c.label is not None and c.suffix is None and _title(albums[c.copy_id]) != ""
        for c in verdict.copies
    )


class LibraryEditionsStep:
    name = "library.editions"
    params_model = EditionsParams
    requires = BackendCapabilities(query=True)
    run_level = staticmethod(_library_scope)
    selects = staticmethod(_library_scope)
    later_steps: ClassVar[Mapping[str, str]] = {"move_with": "library.move"}  # EDITION-RENAMES-6
    accepts_when = False
    waits = "apply"  # may put items in the review queue (UI-REFRESH-13)
    auto_problem = staticmethod(_auto_problem)

    async def run(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, EditionsParams)
        rules = self._rules(ctx, params)
        if params.scope == "run":
            return await self._run_scope(ctx, params, rules)
        groups = ctx.backend.find_duplicates(
            by="loose" if params.match == "loose" else "album",
            query=params.query,
            limit=params.limit,
            loose=rules.loose,
        )
        counts: dict[str, int] = dict.fromkeys(
            ("groups", "proposed", "unsure", "skipped", "possible_duplicates", "warnings"), 0
        )
        counts["groups"] = len(groups)
        selected: dict[str, str] = {}
        if not groups:
            ctx.log("no duplicate groups")
        # Every group's albums in one backend read, not one per group.
        candidates = sorted({e.album_id for g in groups for e in g.entries}, key=_id_order)
        library = {a.id: a for a in ctx.library_albums(candidates)}
        for n, group in enumerate(groups, start=1):
            if ctx.cancelled:
                ctx.log("cancelled", stream="error")
                break
            ctx.emit("run.step.progress", done=n - 1, total=len(groups))
            try:
                await self._group(ctx, params, rules, group, library, counts, selected)
            except Exception as exc:  # one group's trouble is a warning (LIBRARY-EDITIONS-6)
                counts["warnings"] += 1
                ctx.log(f"{group.key}: {type(exc).__name__}: {exc}", stream="error")
        ctx.emit("run.step.progress", done=len(groups), total=len(groups))
        ctx.log(
            f"{counts['groups']} group(s): {counts['proposed']} rename(s) proposed, "
            f"{counts['unsure']} unsure, {counts['skipped']} told apart already, "
            f"{counts['possible_duplicates']} possible duplicate(s), "
            f"{counts['warnings']} warning(s)"
        )
        return StepResult(outputs=cast(dict[str, Any], counts), selected=selected)

    async def _run_scope(
        self, ctx: StepContext, params: EditionsParams, rules: EditionRules
    ) -> StepResult:
        """EDITION-RENAMES-1, -2: every run album with another library copy in its group
        gets an Edition review, sure or not; the others pass. ``query`` and ``limit`` are
        library-scope settings and don't narrow this check."""
        # shortcut: groups the whole library, then keeps the run's albums' groups; add a
        # backend filter by album id if large libraries make this pass slow.
        groups = ctx.backend.find_duplicates(
            by="loose" if params.match == "loose" else "album", limit=sys.maxsize, loose=rules.loose
        )
        counts = {"reviews": 0, "passed": 0, "warnings": 0}
        for album in ctx.albums():
            if ctx.cancelled:
                ctx.log("cancelled", stream="error")
                break
            others = {
                e.album_id
                for g in groups
                if any(e.album_id == album.id for e in g.entries)
                for e in g.entries
            } - {album.id}
            try:
                found = ctx.library_albums(sorted(others, key=_id_order))
                if not found:
                    counts["passed"] += 1
                    ctx.log(f"{label(album)}: no other copy in the library", target=album.id)
                    continue
                await self._review(ctx, params, rules, [album, *found], counts)
            except Exception as exc:
                ctx.fail_target(
                    album.id, f"{label(album)}: {type(exc).__name__}: {exc}", stop_lane=True
                )
        ctx.log(
            f"{counts['reviews']} Edition review(s), {counts['passed']} album(s) with no "
            f"other copy, {counts['warnings']} warning(s)"
        )
        return StepResult(outputs=cast(dict[str, Any], counts))

    async def _review(
        self,
        ctx: StepContext,
        params: EditionsParams,
        rules: EditionRules,
        albums: list[AlbumSnapshot],
        counts: dict[str, int],
    ) -> None:
        """One Edition review for ``albums[0]``, the run album (EDITION-RENAMES-2, -3)."""
        album = albums[0]
        try:
            copies = [ctx.backend.edition_facts(a, rules) for a in albums]
            verdict = compare(copies, rules)
            if params.ai == "always" or (params.ai == "unsure" and not verdict.sure):
                verdict = await self._ask_ai(ctx, copies, rules, verdict, label(album), counts)
        except Exception as exc:
            counts["warnings"] += 1
            copies = [EditionFacts(copy=a.id, label=label(a), fields=a.fields) for a in albums]
            verdict = EditionVerdict(error=f"{type(exc).__name__}: {exc}")
        request = EditionRequest(
            album_id=album.id,
            label=label(album),
            copies=copies,
            verdict=verdict,
            suffixes=prefill(verdict),
            possible_duplicate=not _same_release(albums, rules),
            move_with=params.move_with or "",
            rules=self._rules_path(ctx, params) or "",
        )
        ctx.request_edition(request)
        counts["reviews"] += 1
        state = "sure" if verdict.sure else f"unsure ({verdict.error or verdict.reason})"
        ctx.log(f"{label(album)}: {len(albums) - 1} other copy(ies), {state}", target=album.id)

    def _rules_path(self, ctx: StepContext, params: EditionsParams) -> str | None:
        path = params.rules
        if path is None and ctx.profile_settings is not None:
            path = ctx.profile_settings.editions.rules
        return path

    def _rules(self, ctx: StepContext, params: EditionsParams) -> EditionRules:
        path = self._rules_path(ctx, params)
        if not path or ctx.profile_dir is None:
            raise StepFailure("no edition rules: set with.rules or the profile's editions.rules")
        try:
            return load_rules(ctx.profile_dir, path, ctx.backend.folder_fact_specs())
        except EditionRulesError as exc:
            raise StepFailure(str(exc)) from None

    async def _group(
        self,
        ctx: StepContext,
        params: EditionsParams,
        rules: EditionRules,
        group: DuplicateGroup,
        library: dict[str, AlbumSnapshot],
        counts: dict[str, int],
        selected: dict[str, str],
    ) -> None:
        ids = sorted({e.album_id for e in group.entries}, key=_id_order)
        albums = {i: library[i] for i in ids if i in library}
        copies = [ctx.backend.edition_facts(albums[i], rules) for i in ids if i in albums]
        if len(copies) < 2:
            counts["skipped"] += 1
            ctx.log(f"{group.key}: gone from the library meanwhile")
            return
        if not _same_release(list(albums.values()), rules):
            # Similar titles only, e.g. an EP and a compilation holding it: not two copies
            # of one release, so nothing is renamed (LIBRARY-EDITIONS-8; author, 2026-12-03)
            counts["possible_duplicates"] += 1
            where = "; ".join(f"{label(a)} ({a.path})" for a in albums.values())
            ctx.log(f"{group.key}: possible duplicate, titles differ: {where}")
            return
        verdict = compare(copies, rules)
        if params.ai == "always" or (params.ai == "unsure" and not verdict.sure):
            verdict = await self._ask_ai(ctx, copies, rules, verdict, group.key, counts)
        if _told_apart(verdict, albums):
            counts["skipped"] += 1
            ctx.log(f"{group.key}: told apart already")
            return
        suffixes = {c.copy_id: (c.label, c.suffix) for c in verdict.copies}
        ai = {a.copy_id: a for a in verdict.ai or []}
        for copy, answer in ai.items():
            if answer.label is not None:  # an AI label replaces the rules' (LIBRARY-EDITIONS-4)
                suffixes[copy] = (answer.label, answer.suffix)
        proposed: list[str] = []
        for copy, (_, suffix) in suffixes.items():
            album = albums.get(copy)
            if album is None or not suffix or _title(album).endswith(suffix):
                continue
            from_ai = copy in ai and ai[copy].label is not None
            made = ctx.propose(
                ChangeSetProposal.model_validate(
                    {
                        "rationale": ai[copy].reason if from_ai else _evidence(verdict, copy),
                        "targets": [
                            {
                                "target": {"scope": "album", "id": album.id},
                                "changes": [{"field": "album", "new": _title(album) + suffix}],
                            }
                        ],
                    }
                ),
                ai_input=verdict.ai_request if from_ai else None,
            )
            if made:
                proposed.append(f"{label(album)} +{suffix!r}")
                selected[album.id] = label(album)
        counts["proposed"] += len(proposed)
        if not verdict.sure and verdict.reason == NO_SIGNAL and not proposed:
            counts["possible_duplicates"] += 1  # LIBRARY-EDITIONS-8
            where = "; ".join(f"{label(a)} ({a.path})" for a in albums.values())
            ctx.log(f"{group.key}: possible duplicate, nothing tells them apart: {where}")
            return
        if not verdict.sure:
            counts["unsure"] += 1
        state = "sure" if verdict.sure else f"unsure ({verdict.reason})"
        ctx.log(f"{group.key}: {state}; " + (", ".join(proposed) or "nothing to rename"))

    async def _ask_ai(
        self,
        ctx: StepContext,
        copies: list[EditionFacts],
        rules: EditionRules,
        verdict: EditionVerdict,
        key: str,
        counts: dict[str, int],
    ) -> EditionVerdict:
        inp = ai_input(copies, rules, verdict)
        try:
            answer = await ctx.ask_ai(EDITION_TASK, inp, target=key)
        except AIUnavailableError as exc:
            counts["warnings"] += 1
            ctx.log(f"{key}: AI: {exc}", stream="error")
            return verdict
        found = [EditionAI.model_validate(a) for a in cast(list[Any], answer.value)]
        request = ChangeSetAI(
            task=EDITION_TASK, provider=answer.provider, input=inp.model_dump(mode="json")
        )
        return with_ai(verdict, found, request)


def _same_release(albums: list[AlbumSnapshot], rules: EditionRules) -> bool:
    """One release group, or titles equal once normalized (LIBRARY-EDITIONS-8)."""
    groups = {str(a.fields.get("mb_releasegroupid") or "").strip() for a in albums}
    if len(groups) == 1 and "" not in groups:
        return True
    return len({normalize_title(_title(a), rules.loose) for a in albums}) == 1


def _id_order(album_id: str) -> tuple[int, str]:
    """Album ids in library order: numerically where they are numbers."""
    digits = "".join(ch for ch in album_id if ch.isdigit())
    return (int(digits) if digits else 0, album_id)


def _evidence(verdict: EditionVerdict, copy: str) -> str:
    for c in verdict.copies:
        if c.copy_id == copy and c.distinguishing:
            top = c.distinguishing[0]
            return f"{top.label}: {top.evidence}"
    return "edition rules"

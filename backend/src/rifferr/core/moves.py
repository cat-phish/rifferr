"""Library move plans (S-LIBRARY-MOVE): path formats, artifact rules, conflict rules.

Pure. Backends compute destinations and read the filesystem; the rules for which
untracked files travel and what counts as a conflict live here so every backend
applies them the same way.
"""

from __future__ import annotations

import posixpath
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rifferr.core.changeset import FileEffect, FileKind, FileMode, Stamp, TargetRef

_FROZEN = ConfigDict(frozen=True, extra="forbid")

__all__ = ["Stamp"]  # re-exported: steps import it from here


class PathFormat(BaseModel):
    """One ``paths:`` entry: a backend query (or ``default``) and a path format."""

    model_config = _FROZEN

    query: str = Field(min_length=1)
    format: str = Field(min_length=1)


class ArtifactRule(BaseModel):
    """Which untracked files travel with the album, and where (LIBRARY-MOVE-1, -6)."""

    model_config = _FROZEN

    match: list[str] = Field(min_length=1)
    """Globs, matched case-insensitively against the path relative to the album folder."""
    to: str | None = None
    """Sub-folder of the destination album folder; the file keeps only its name."""

    @model_validator(mode="after")
    def _inside(self) -> Self:
        if self.to is not None:
            parts = PurePosixPath(self.to.replace("\\", "/")).parts
            if not parts or self.to.startswith("/") or ".." in parts:
                raise ValueError(f"'to' must be a relative folder inside the album: {self.to!r}")
        return self

    def matches(self, rel: str) -> bool:
        low = rel.lower()
        return any(fnmatchcase(low, glob.lower()) for glob in self.match)


#: The default: every untracked file, at its current relative path.
ALL_ARTIFACTS = (ArtifactRule(match=["*"]),)


def _nested_under(to: str, rel: str) -> str:
    """``rel`` placed under ``to``, without doubling ``to`` if ``rel`` is already inside it."""
    norm_to = posixpath.normpath(to)
    norm_rel = posixpath.normpath(rel)
    prefix = norm_to.lower() + "/"
    if norm_rel.lower().startswith(prefix):
        return posixpath.normpath(posixpath.join(norm_to, norm_rel[len(prefix) :]))
    return posixpath.normpath(posixpath.join(norm_to, norm_rel))


def artifact_destination(rel: str, rules: Iterable[ArtifactRule]) -> str | None:
    """Where ``rel`` (relative to the album folder, ``/``-separated) goes, relative to the
    destination album folder; ``None`` if no rule matches (it stays behind). First match wins."""
    for rule in rules:
        if rule.matches(rel):
            return rel if rule.to is None else posixpath.join(rule.to, posixpath.basename(rel))
    return None


class MovePlan(BaseModel):
    """One album's planned file effects (LIBRARY-MOVE-3)."""

    model_config = _FROZEN

    album: TargetRef
    label: str
    src_dir: str
    dst_dir: str
    files: list[FileEffect] = Field(default_factory=list[FileEffect])
    conflicts: list[str] = Field(default_factory=list[str])
    """Why the album can't move (LIBRARY-MOVE-5); empty when it can."""


class MoveSettings(BaseModel):
    """A ``library.move`` step's resolved ``with:``, kept so a conflict can be retried
    the same way (LIBRARY-MOVE-5a). ``directory`` is absolute, or ``None`` for beets'."""

    model_config = _FROZEN

    mode: FileMode = "move"
    formats: list[PathFormat] | None = None
    directory: str | None = None
    artifacts: list[ArtifactRule] = Field(default_factory=lambda: list(ALL_ARTIFACTS))
    art_in_subfolders: bool = False
    stamp: Stamp | None = None


MoveConflictState = Literal["pending", "moved", "in_place", "failed", "cancelled"]
MoveChoice = Literal["retry", "fail"]


class MoveRename(BaseModel):
    """A new album title sent with a retry (F-EDITION-RENAMES EDITION-RENAMES-10)."""

    model_config = _FROZEN

    album_id: str
    album: str = Field(min_length=1, description="The new album title")

    @model_validator(mode="after")
    def _not_blank(self) -> Self:
        if not self.album.strip():
            raise ValueError("the new album title is empty")
        return self


class MoveDecision(BaseModel):
    """Answer a move conflict (LIBRARY-MOVE-5a): plan it again, or fail its lane.
    ``rename`` goes only with ``retry`` (EDITION-RENAMES-10)."""

    model_config = ConfigDict(extra="forbid")

    decision: MoveChoice
    rename: MoveRename | None = None

    @model_validator(mode="after")
    def _rename_with_retry(self) -> Self:
        if self.rename is not None and self.decision != "retry":
            raise ValueError("a rename goes only with retry")
        return self


class MoveBlocker(BaseModel):
    """The library album whose folder is in the way (EDITION-RENAMES-9)."""

    model_config = _FROZEN

    album_id: str
    label: str
    album: str = Field(description="Its current album title")


class MoveRenameOffer(BaseModel):
    """What the conflict card can rename before retrying (EDITION-RENAMES-9): the run
    album's current title, and the album in the way or why it can't be renamed."""

    model_config = _FROZEN

    album: str = Field(description="The run album's current title")
    blocker: MoveBlocker | None = None
    blocker_reason: str | None = Field(
        default=None, description="Why the album in the way can't be renamed here"
    )


class MoveConflict(BaseModel):
    """An album that can't move yet, waiting in the review queue (LIBRARY-MOVE-5a)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    profile: str
    run_id: str
    step_id: str
    album_id: str
    label: str
    state: MoveConflictState = "pending"
    conflicts: list[str]
    src_dir: str = ""
    dst_dir: str = ""
    settings: MoveSettings
    created_at: datetime
    attempts: int = Field(default=0, description="Retries that still found conflicts")
    decided_by: str | None = None
    decided_at: datetime | None = None
    changeset_id: str | None = Field(default=None, description="The FileChangeSet a retry applied")
    rename: MoveRenameOffer | None = Field(
        default=None, description="Rename-and-retry actions; none on older conflicts"
    )

    def hold_key(self) -> str:
        return self.album_id

    def rename_title(self, rename: MoveRename) -> str | None:
        """The card's title of the album ``rename`` names; ``None`` when the card doesn't
        offer renaming it (EDITION-RENAMES-10)."""
        offer = self.rename
        if offer is not None and rename.album_id == self.album_id:
            return offer.album
        if offer is not None and offer.blocker and rename.album_id == offer.blocker.album_id:
            return offer.blocker.album
        return None


def album_folder(paths: Iterable[str]) -> str:
    """The deepest folder holding every one of ``paths`` (files)."""
    parents = [posixpath.dirname(p) for p in paths]
    if not parents:
        raise ValueError("no files")
    return posixpath.commonpath(parents) if len(parents) > 1 else parents[0]


def inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def check_conflicts(
    plans: list[MovePlan],
    directory: str,
    *,
    exists: Callable[[str], bool],
    is_dir: Callable[[str], bool],
) -> list[MovePlan]:
    """``plans`` with LIBRARY-MOVE-5 conflicts filled in. Destinations must already be
    resolved (``..`` and symlinks) by the backend; ``exists``/``is_dir`` only read."""
    seen: dict[str, str] = {}
    out: list[MovePlan] = []
    for plan in plans:
        problems: list[str] = []
        if plan.dst_dir != plan.src_dir and is_dir(plan.dst_dir):
            problems.append(
                f"destination folder {plan.dst_dir} already exists (it isn't this album's folder)"
            )
        for f in plan.files:
            if not inside(f.dst, directory):
                problems.append(f"{f.src}: destination {f.dst} is outside {directory}")
            if f.dst in seen and seen[f.dst] != f.src:
                problems.append(f"{f.src} and {seen[f.dst]} both go to {f.dst}")
            seen.setdefault(f.dst, f.src)
            # Even another file of this album: moving onto it would overwrite it.
            if f.dst != f.src and exists(f.dst):
                problems.append(f"{f.src}: {f.dst} already exists")
        out.append(
            plan.model_copy(update={"conflicts": [*plan.conflicts, *problems]})
            if problems
            else plan
        )
    return out


#: One file the library tracks: (target, kind, current path, destination).
Tracked = tuple[TargetRef, FileKind, str, str]
#: (size, sha256) of an existing file, or None.
Stat = Callable[[str], tuple[int, str] | None]


def build_plan(
    album: TargetRef,
    label: str,
    tracked: list[Tracked],
    *,
    mode: FileMode,
    artifacts: Iterable[ArtifactRule],
    art_in_subfolders: bool = False,
    list_files: Callable[[str], list[str]],
    stat: Stat,
) -> MovePlan:
    """One album's plan (LIBRARY-MOVE-3, -6, -6c): tracked files whose destination differs,
    optional copies of the cover into track subfolders, then untracked files under the album
    folder that an artifact rule sends along.

    ``list_files(folder)`` lists files below ``folder`` recursively, relative, with ``/``.
    """
    rules = list(artifacts)
    items = [(src, dst) for _, kind, src, dst in tracked if kind == "item"]
    src_dir = album_folder(s for s, _ in items)
    dst_dir = album_folder(d for _, d in items)
    files: list[FileEffect] = []
    problems: list[str] = []
    known = {src for _, _, src, _ in tracked}
    planned_dsts = {dst for _, _, _, dst in tracked}

    def add(
        target: TargetRef, kind: FileKind, src: str, dst: str, effect_mode: FileMode = mode
    ) -> None:
        info = stat(src)
        if info is None:
            problems.append(f"{src} is missing")
            return
        size, sha = info
        files.append(
            FileEffect(
                target=target, kind=kind, src=src, dst=dst, mode=effect_mode, size=size, sha256=sha
            )
        )

    for target, kind, src, dst in tracked:
        if kind == "item" and dst != src:
            add(target, kind, src, dst)

    art = next(((target, src, dst) for target, kind, src, dst in tracked if kind == "art"), None)
    if art is not None:
        art_target, art_src, art_dst = art
        if art_in_subfolders:
            dst_subdirs = sorted({posixpath.dirname(d) for _, d in items} - {dst_dir})
            art_info = stat(art_src) if dst_subdirs else None
            if dst_subdirs and art_info is not None:
                art_name = posixpath.basename(art_dst)
                handled_subdirs: set[str] = set()
                # Carry matching cover copies already sitting in source track subfolders
                # along with their disc folder, instead of letting artifact rules dump them
                # into Art/ on re-moves or artist-variant renames.
                src_subdirs = sorted({posixpath.dirname(s) for s, _ in items} - {src_dir})
                for src_sub in src_subdirs:
                    candidate = posixpath.join(src_sub, art_name)
                    if candidate in known or stat(candidate) != art_info:
                        continue
                    targets_for = sorted(
                        {
                            posixpath.dirname(d)
                            for s, d in items
                            if posixpath.dirname(s) == src_sub
                            and posixpath.dirname(d) in dst_subdirs
                        }
                    )
                    dst_sub = next((d for d in targets_for if d not in handled_subdirs), None)
                    if dst_sub is None:
                        continue
                    known.add(candidate)
                    handled_subdirs.add(dst_sub)
                    sub_dst = posixpath.join(dst_sub, art_name)
                    planned_dsts.add(sub_dst)
                    if sub_dst != candidate:
                        add(album, "artifact", candidate, sub_dst)
                # Copy the album cover into any remaining track subfolder BEFORE the art
                # file itself is moved, so art_src is still on disk during apply and is
                # restored first on undo.
                for dst_sub in dst_subdirs:
                    if dst_sub in handled_subdirs:
                        continue
                    sub_dst = posixpath.join(dst_sub, art_name)
                    planned_dsts.add(sub_dst)
                    if stat(sub_dst) == art_info:
                        known.add(sub_dst)
                        continue
                    files.append(
                        FileEffect(
                            target=album,
                            kind="artifact",
                            src=art_src,
                            dst=sub_dst,
                            mode="copy",
                            size=art_info[0],
                            sha256=art_info[1],
                        )
                    )
        if art_dst != art_src:
            add(art_target, "art", art_src, art_dst)

    if rules:
        matched: list[tuple[str, str, ArtifactRule, str]] = []
        counts: Counter[str] = Counter(planned_dsts)
        for rel in sorted(list_files(src_dir)):
            src = posixpath.join(src_dir, rel)
            if src in known:
                continue
            rule = next((r for r in rules if r.matches(rel)), None)
            if rule is None:
                continue  # stays behind for files.cleanup (LIBRARY-MOVE-6)
            flat = rel if rule.to is None else posixpath.join(rule.to, posixpath.basename(rel))
            flat_dst = posixpath.normpath(posixpath.join(dst_dir, flat))
            matched.append((rel, src, rule, flat_dst))
            counts[flat_dst] += 1
        for rel, src, rule, flat_dst in matched:
            if rule.to is not None and counts[flat_dst] > 1:
                dst = posixpath.normpath(posixpath.join(dst_dir, _nested_under(rule.to, rel)))
            else:
                dst = flat_dst
            if not inside(dst, dst_dir):
                problems.append(f"{src}: artifact destination {dst} leaves the album folder")
            elif dst != src:
                add(album, "artifact", src, dst)
    return MovePlan(
        album=album, label=label, src_dir=src_dir, dst_dir=dst_dir, files=files, conflicts=problems
    )


def shared_folders(plans: list[MovePlan]) -> list[MovePlan]:
    """Albums whose folder holds another album's folder can't tell their artifacts apart:
    a conflict instead of guessing (LIBRARY-MOVE-5, -6)."""
    out: list[MovePlan] = []
    for plan in plans:
        others = [o.label for o in plans if o is not plan and inside(o.src_dir, plan.src_dir)]
        if others and any(f.kind == "artifact" for f in plan.files):
            note = (
                f"folder {plan.src_dir} also holds {', '.join(others)}; "
                "its other files can't be told apart"
            )
            plan = plan.model_copy(update={"conflicts": [*plan.conflicts, note]})
        out.append(plan)
    return out

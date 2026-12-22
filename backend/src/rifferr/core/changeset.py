"""ChangeSets (C-CHANGESET) and journal entries (C-JOURNAL).

Every tag change and every file move or copy (S-LIBRARY-MOVE) in Rifferr is a
ChangeSet. Steps propose them through
``ctx.propose`` with a ``ChangeSetProposal``; only the engine applies them,
through ``LibraryBackend.apply``, after the journal has recorded the intent.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import Annotated, Final, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue, model_validator

from rifferr.core.artist_variants import PendingVariantRename
from rifferr.core.covers import ART_FIELD
from rifferr.core.edition_renames import PlannedEditionRename
from rifferr.core.selection import Scope
from rifferr.core.snapshot import FieldValue

FIELD_NAME: Final = re.compile(r"^[a-z_][a-z0-9_]*$")

FieldOp = Literal["set", "delete"]
ChangeSetState = Literal[
    "proposed", "applied", "partially_applied", "rejected", "conflicted", "undone"
]
#: States a ChangeSet can't leave except by undo (C-JOURNAL).
RESOLVED_STATES: Final = frozenset({"applied", "partially_applied", "rejected", "conflicted"})


def _field_name(name: str) -> str:
    if not FIELD_NAME.fullmatch(name):
        raise ValueError(f"field name {name!r} must match {FIELD_NAME.pattern}")
    return name


FieldName = Annotated[str, AfterValidator(_field_name)]

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class TargetRef(BaseModel):
    """One album or item, by the backend id from its snapshot."""

    model_config = _FROZEN

    scope: Scope
    id: str = Field(min_length=1)

    def label(self) -> str:
        return f"{self.scope} {self.id}"


class _FieldChangeBase(BaseModel):
    model_config = _FROZEN

    field: FieldName
    art_source: str | None = Field(
        default=None,
        pattern=r"^[^/\\\x00]+$",
        description="Selected local cover filename in the album folder",
    )
    op: FieldOp = "set"
    new: FieldValue = Field(default=None, description="The new value; required for op 'set'.")
    rationale: str | None = None
    confidence: float | None = Field(
        default=None, ge=0, le=1, description="How sure an AI proposer is (S-AI-TAG AI-TAG-10)"
    )
    warnings: list[str] = Field(
        default_factory=list[str],
        description="Why a reviewer should look twice, e.g. not_in_vocabulary; a change "
        "with warnings starts unticked in review (AI-TAG-10)",
    )

    @model_validator(mode="after")
    def _check_op(self) -> Self:
        if self.art_source and (
            self.field != ART_FIELD or self.op != "set" or self.art_source in (".", "..")
        ):
            raise ValueError("art_source must name a local file for a cover change")
        if self.op == "set" and self.new is None:
            raise ValueError("op 'set' needs a 'new' value (use op 'delete' to remove a field)")
        if self.op == "delete" and self.new is not None:
            raise ValueError("op 'delete' takes no 'new' value")
        return self


class FieldChange(_FieldChangeBase):
    """One field change. ``old`` is the value the proposer saw (``None`` = absent)."""

    old: FieldValue = None


class ProposedFieldChange(_FieldChangeBase):
    """A field change as a step proposes it. Without ``old`` the engine fills it in."""

    old: FieldValue = Field(
        default=None,
        description="The value the proposer saw. Omit it and the engine fills it in "
        "from the snapshot the step was given.",
    )

    def has_old(self) -> bool:
        return "old" in self.model_fields_set


class TargetChange(BaseModel):
    model_config = _FROZEN

    target: TargetRef
    changes: list[FieldChange] = Field(min_length=1)


class ProposedTargetChange(BaseModel):
    model_config = _FROZEN

    target: TargetRef
    changes: list[ProposedFieldChange] = Field(min_length=1)


FileKind = Literal["item", "art", "artifact"]
FileMode = Literal["move", "copy"]
FileState = Literal["planned", "copied", "done", "skipped"]


class FileEffect(BaseModel):
    """One file of a FileChangeSet: the ``files`` change kind (S-LIBRARY-MOVE).

    ``size`` and ``sha256`` describe the source when planned; they are what the copy
    is verified against (LIBRARY-MOVE-7, -8). ``state`` is journaled per file (-9).
    """

    model_config = _FROZEN

    target: TargetRef
    """The item, or the album for its art file and artifacts."""
    kind: FileKind
    src: str = Field(min_length=1, description="Absolute path")
    dst: str = Field(min_length=1, description="Absolute path")
    mode: FileMode
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: FileState = "planned"
    note: str | None = None
    """Why a file was skipped, for the run log and review queue."""

    @property
    def tracked(self) -> bool:
        """Whether the library stores this file's path (items and the album's art)."""
        return self.kind != "artifact"


class Stamp(BaseModel):
    """A field set to the date a FileChangeSet is applied (LIBRARY-MOVE-6b)."""

    model_config = _FROZEN

    field: FieldName
    format: str = Field(default="%Y-%m-%d", min_length=1, description="strftime format")


class ChangeSource(BaseModel):
    model_config = _FROZEN

    kind: Literal["step", "manual", "chat", "ai"]
    name: str = Field(min_length=1, description="e.g. the step type, or 'ui'")


class ShowFields(BaseModel):
    """Fields the reviewer sees with an album and its items (LIBRARY-MOVE-17)."""

    model_config = _FROZEN

    album: list[FieldName] = Field(default_factory=list[str])
    item: list[FieldName] = Field(default_factory=list[str])


class QueryTerm(BaseModel):
    """One condition of a query, explained on an album (REVIEW-CONTEXT-1, -3)."""

    model_config = _FROZEN

    term: str = Field(description="As written (interpolated), e.g. 'rf_items:..3'")
    fields: list[FieldName] = Field(
        default_factory=list[str], description="Fields it reads (several for an OR or a word)"
    )
    values: dict[str, JsonValue] = Field(
        default_factory=dict[str, JsonValue],
        description="The album's value of each field at proposal; null when missing",
    )
    matched: bool


class ActionWhy(BaseModel):
    """Why an action proposed its changes: its ``when:`` query explained (REVIEW-CONTEXT-1)."""

    model_config = _FROZEN

    action: str
    query: str
    terms: list[QueryTerm] = Field(default_factory=list[QueryTerm])


class ProposalContext(BaseModel):
    """What a step adds to its ChangeSets for the reviewer (F-REVIEW-CONTEXT)."""

    model_config = _FROZEN

    why: list[ActionWhy] = Field(default_factory=list[ActionWhy])
    show: ShowFields | None = None


class ChangeSetAI(BaseModel):
    """The AI request a ChangeSet came from: its task, provider and exact input, so review
    can show what was sent (AI-CORE-18, S-AI-TAG AI-TAG-12)."""

    model_config = _FROZEN

    task: str = Field(min_length=1, description="The AI task id, e.g. 'tag'")
    provider: str | None = None
    input: dict[str, JsonValue]


class ChangeSet(BaseModel):
    """Proposed field changes to one album and/or its items (CHANGESET-1, -14), and/or
    file moves of one album (``files``, S-LIBRARY-MOVE)."""

    model_config = _FROZEN

    id: str
    profile: str
    run_id: str | None = None
    step_id: str | None = None
    source: ChangeSource
    rationale: str | None = None
    created_at: datetime
    targets: list[TargetChange] = Field(description="Empty only when ``files`` isn't")
    files: list[FileEffect] = Field(
        default_factory=list[FileEffect],
        description="File moves or copies (S-LIBRARY-MOVE); accepted or rejected as a whole",
    )
    stamp: Stamp | None = None
    """With ``files``: the field change to ``stamp.field`` in ``targets`` gets the apply date."""
    album: TargetRef | None = Field(
        default=None, description="With ``files``: the album they belong to (LIBRARY-MOVE-18)"
    )
    show: ShowFields | None = Field(
        default=None, description="Fields shown with the album in review (LIBRARY-MOVE-17)"
    )
    ai_input: ChangeSetAI | None = Field(
        default=None, description="From an AI step: the request it came from (AI-TAG-12)"
    )
    why: list[ActionWhy] = Field(
        default_factory=list[ActionWhy],
        description="The conditions that made each action propose (REVIEW-CONTEXT-1)",
    )
    replan: dict[str, JsonValue] | None = Field(
        default=None,
        description=(
            "With ``files`` from library.move: the step's resolved settings (MoveSettings), "
            "to plan the move again when the album changes while it waits (LIBRARY-MOVE-19)"
        ),
    )
    variant_renames: list[PendingVariantRename] = Field(
        default_factory=list[PendingVariantRename],
        description=(
            "With ``files`` from library.move: pending library renames queued by an earlier "
            "artist-variants step on this lane, executed when accepted (LIBRARY-MOVE-20). "
            "Alone, without ``files``: a rename-only ChangeSet for an album already in "
            "place (LIBRARY-MOVE-20a)"
        ),
    )

    edition_renames: list[PlannedEditionRename] = Field(
        default_factory=list[PlannedEditionRename],
        description=(
            "With library.move: library copies an edition review renamed, retitled and "
            "moved before the album's own move when accepted; never auto-applied "
            "(EDITION-RENAMES-7). Alone: the rename-only case (LIBRARY-MOVE-20a)"
        ),
    )

    def library_renames(self) -> bool:
        """Whether accepting it also renames other library albums (LIBRARY-MOVE-20)."""
        return bool(self.variant_renames or self.edition_renames)

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        if not self.targets and not self.files and not self.library_renames():
            raise ValueError("a ChangeSet needs at least one field change, file or library rename")
        return self

    def first_target(self) -> TargetRef:
        """A target of this ChangeSet, to find its album by."""
        if self.targets:
            return self.targets[0].target
        if self.files:
            return self.files[0].target
        assert self.album is not None  # a rename-only ChangeSet (LIBRARY-MOVE-20a)
        return self.album

    def field_changes(self) -> list[tuple[TargetRef, FieldChange]]:
        """Every field change in order. Indexes into this list identify a field change
        in review decisions (CHANGESET-9)."""
        return [(t.target, c) for t in self.targets for c in t.changes]

    def subset(self, accepted: list[int]) -> ChangeSet:
        """The same ChangeSet with only the field changes at ``accepted`` indexes."""
        wanted = set(accepted)
        flat = self.field_changes()
        if not wanted <= set(range(len(flat))):
            raise ValueError(f"field change indexes out of range: {sorted(wanted)}")
        targets: list[TargetChange] = []
        index = 0
        for t in self.targets:
            kept = [c for i, c in enumerate(t.changes, start=index) if i in wanted]
            index += len(t.changes)
            if kept:
                targets.append(TargetChange(target=t.target, changes=kept))
        if not targets and not self.files:
            raise ValueError("an accepted subset needs at least one field change")
        return self.model_copy(update={"targets": targets})


class ChangeSetProposal(BaseModel):
    """What a step proposes (CHANGESET-3). Published as ``changeset-proposal.schema.json``;
    also the stdout format of ``shell`` steps with ``emits: changes``.

    Exactly one of ``targets`` or the short form ``changes`` (which applies to the
    step's current album or item).
    """

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        title="ChangeSetProposal",
        json_schema_extra={
            "oneOf": [
                {"required": ["targets"]},
                {"required": ["changes"]},
            ]
        },
    )

    rationale: str | None = None
    targets: list[ProposedTargetChange] | None = Field(default=None, min_length=1)
    changes: list[ProposedFieldChange] | None = Field(
        default=None,
        min_length=1,
        description="Short form: field changes to the step's current album or item.",
    )

    @model_validator(mode="after")
    def _one_form(self) -> Self:
        if (self.targets is None) == (self.changes is None):
            raise ValueError("a proposal needs exactly one of 'targets' or 'changes'")
        return self


class ChangeProblem(BaseModel):
    """Why a backend refuses a field change (``LibraryBackend.check``, CHANGESET-2)."""

    model_config = _FROZEN

    target: TargetRef
    field: str
    message: str


class Conflict(BaseModel):
    """A field whose current value is not the one the change expected (CHANGESET-8)."""

    model_config = _FROZEN

    target: TargetRef
    field: str
    expected: FieldValue
    current: FieldValue


class FieldEffect(BaseModel):
    """What applying actually changed, including propagated item fields (CHANGESET-11)."""

    model_config = _FROZEN

    target: TargetRef
    field: str
    before: FieldValue
    after: FieldValue
    existed_before: bool = True
    """False: the field didn't exist before, so undo deletes it."""


class WriteFailure(BaseModel):
    """A file whose tags couldn't be written after the library change (CHANGESET-10)."""

    model_config = _FROZEN

    target: TargetRef
    path: str
    error: str


class ApplyResult(BaseModel):
    model_config = _FROZEN

    applied: bool
    conflicts: list[Conflict] = Field(default_factory=list[Conflict])
    effects: list[FieldEffect] = Field(default_factory=list[FieldEffect])
    write_failures: list[WriteFailure] = Field(default_factory=list[WriteFailure])


JournalState = Literal["pending", "applied", "partial", "failed"]
"""``partial``: a file apply stopped part-way (LIBRARY-MOVE-10); it can be undone."""


class ArtState(BaseModel):
    model_config = _FROZEN

    path: str | None
    adopted: str | None
    sha256: str | None


class ArtMove(BaseModel):
    """A missing endpoint means the image is copied from or retained in the art store."""

    model_config = _FROZEN

    src: str | None
    dst: str | None
    sha256: str


class ArtPlan(BaseModel):
    model_config = _FROZEN

    target: TargetRef
    before: ArtState
    after: ArtState
    moves: list[ArtMove]

    def inverse(self) -> ArtPlan:
        return ArtPlan(
            target=self.target,
            before=self.after,
            after=self.before,
            moves=[ArtMove(src=m.dst, dst=m.src, sha256=m.sha256) for m in reversed(self.moves)],
        )


class JournalEntry(BaseModel):
    """Write-ahead record of one apply (C-JOURNAL JOURNAL-1, -2)."""

    model_config = _FROZEN

    id: str
    profile: str
    changeset_id: str
    run_id: str | None = None
    accepted: list[int] | None = None
    """Field-change indexes when only part of the ChangeSet was accepted."""
    state: JournalState = "pending"
    intended: list[TargetChange]
    art_plans: list[ArtPlan] = Field(default_factory=list[ArtPlan])
    files: list[FileEffect] = Field(default_factory=list[FileEffect])
    """Planned file effects with their current per-file state (LIBRARY-MOVE-7, -9)."""
    effects: list[FieldEffect] = Field(default_factory=list[FieldEffect])
    write_failures: list[WriteFailure] = Field(default_factory=list[WriteFailure])
    conflicts: list[Conflict] = Field(default_factory=list[Conflict])
    error: str | None = None
    uncertain: bool = False
    undo_of: str | None = None
    undone_by: str | None = None
    created_at: datetime
    completed_at: datetime | None = None


# -- helpers shared by backends (pure) ------------------------------------------

#: Reads a target's current fields, or None if the target doesn't exist.
CurrentFields = Callable[[TargetRef], Mapping[str, FieldValue] | None]


def find_conflicts(changes: ChangeSet, current: CurrentFields) -> list[Conflict]:
    """Field changes whose ``old`` differs from the current value (CHANGESET-8)."""
    conflicts: list[Conflict] = []
    for target, change in changes.field_changes():
        fields = current(target) or {}
        now = fields.get(change.field)
        if not same_value(now, change.old):
            conflicts.append(
                Conflict(target=target, field=change.field, expected=change.old, current=now)
            )
    return conflicts


def same_value(a: FieldValue, b: FieldValue) -> bool:
    """Equality that keeps ``True`` and ``1`` apart, as tag values must."""
    return type(a) is type(b) and a == b


def diff_effects(
    target: TargetRef,
    before: Mapping[str, FieldValue],
    after: Mapping[str, FieldValue],
    ignore: Iterable[str] = (),
) -> list[FieldEffect]:
    """Every field that differs between ``before`` and ``after`` (CHANGESET-11)."""
    skip = set(ignore)
    effects: list[FieldEffect] = []
    for field in sorted((set(before) | set(after)) - skip):
        old, new = before.get(field), after.get(field)
        existed = field in before
        if existed == (field in after) and same_value(old, new):
            continue
        effects.append(
            FieldEffect(target=target, field=field, before=old, after=new, existed_before=existed)
        )
    return effects

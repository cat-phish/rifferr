"""Choice reviews (S-TAGS-CHOOSE): an album waiting for a person to pick one of several
outcomes, or to type values.

A review's content is fixed when it is created, so a decision always refers to what the
reviewer saw. Each option keeps its tag-script actions (as data) so the decision job can
run them again on the album's current values (TAGS-CHOOSE-5).
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Annotated, Any, Final, Literal, Self, cast

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue, model_validator

from rifferr.core.artist_variants import (
    CarryKind as CarryKind,
)
from rifferr.core.artist_variants import (
    PendingVariantRename as PendingVariantRename,
)
from rifferr.core.artist_variants import (
    VariantCarry as VariantCarry,
)
from rifferr.core.artist_variants import (
    VariantMove as VariantMove,
)
from rifferr.core.artist_variants import (
    VariantRenameState,
)
from rifferr.core.changeset import FIELD_NAME, TargetRef
from rifferr.core.moves import MoveSettings
from rifferr.core.search_links import SearchLinkGroup
from rifferr.core.snapshot import AlbumSnapshot, FieldValue

ChoiceState = Literal["pending", "chosen", "skipped", "rejected", "cancelled"]
ChoiceDecision = Literal["choose", "skip", "reject"]
ChoiceOnReject = Literal["stop", "continue"]
CustomKind = Literal["text", "list"]

#: The option key of free entry (TAGS-CHOOSE-1).
CUSTOM = "custom"
#: How many matching tracks a card lists before "and N more" (CHOICE-GROUPS-12).
MATCHED_TRACKS_MAX = 20

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class ChoicePreview(BaseModel):
    """One field change an option makes, as the reviewer sees it (TAGS-CHOOSE-4)."""

    model_config = _FROZEN

    target: TargetRef
    field: str
    before: FieldValue
    after: FieldValue
    deleted: bool = False


VariantKind = Literal["use", "rename", "different"]


class VariantChoice(BaseModel):
    """What a variant option does besides its tag actions (ARTIST-VARIANTS-10)."""

    model_config = _FROZEN

    kind: VariantKind
    field: str
    scope: Literal["album", "item"] = "album"
    sort_field: str | None = Field(
        default=None, description="The field's sort field, set with it (ARTIST-VARIANTS-10)"
    )
    sort: str | None = Field(default=None, description="The sort name that goes with new")
    old: str = Field(description="The spelling that goes away (or, different: this album's)")
    new: str = Field(description="The spelling that stays (or, different: the other one)")
    matched_by: str = "key"
    ratio: float | None = None
    album_ids: list[str] = Field(
        default_factory=list[str], description="rename: the library albums retagged"
    )
    albums: list[str] = Field(
        default_factory=list[str], description="rename: labels of the first 10 of them"
    )
    moves: list[VariantMove] = Field(default_factory=list[VariantMove])
    move_problems: list[str] = Field(
        default_factory=list[str], description="Planning conflicts; the option can't be chosen"
    )
    move_settings: MoveSettings | None = None
    move_step_id: str | None = Field(
        default=None,
        description="rename: the move_with step id where the library rename executes "
        "(ARTIST-VARIANTS-12h)",
    )
    carry: list[VariantCarry] = Field(default_factory=list[VariantCarry])
    pairs: list[list[str]] = Field(
        default_factory=list[list[str]], description="different: the pairs remembered"
    )


class VariantEdit(BaseModel):
    """One memory write a variant decision made, kept to undo it (ARTIST-VARIANTS-12e)."""

    model_config = _FROZEN

    kind: Literal["remember", "known_name", "different", "preferred"]
    file: str | None = None
    old: str = ""
    new: str = ""
    counts: dict[str, int] = Field(default_factory=dict[str, int])
    pairs: list[list[str]] = Field(default_factory=list[list[str]])


class ChoiceOffer(BaseModel):
    """One option offered for an album (TAGS-CHOOSE-1)."""

    model_config = _FROZEN

    key: str = Field(description="Stable id of the option within the review")
    label: str
    actions: list[dict[str, Any]] = Field(
        default_factory=list[dict[str, Any]],
        description="Tag-script actions, run again on the album's current values when chosen",
    )
    preview: list[ChoicePreview] = Field(default_factory=list[ChoicePreview])
    rule: bool = Field(default=False, description="From the rules file (TAGS-CHOOSE-8)")
    matched: int = Field(default=0, description="How many rank_by values the rule matches")
    description: str | None = Field(
        default=None, description="The rule's own description (AI-SUGGEST-3)"
    )
    from_ai: bool = Field(
        default=False, description="Added because an AI suggestion named this rule (AI-SUGGEST-5)"
    )
    remembers: str | None = Field(
        default=None,
        description="Choosing this option also adds this name to the artist-name rules "
        "(TAGS-CHOOSE-13)",
    )
    current: bool = Field(
        default=False,
        description="Changes nothing: the album already has it (offer_unchanged, CHOICE-MEMORY-1)",
    )
    no_change: bool = Field(
        default=False,
        description="A listed option with no actions: always offered, changes nothing "
        "(CHOICE-SCOPE-1)",
    )
    album_scope: bool = Field(
        default=False,
        description="Changes at least one album field, so it covers every track "
        "(CHOICE-SCOPE-7); derived from preview",
    )
    remembered: int = Field(
        default=0,
        description="How often this was chosen for the album's remember value (CHOICE-MEMORY-5)",
    )
    variant: VariantChoice | None = Field(
        default=None, description="An artist-variant option (F-ARTIST-VARIANTS)"
    )

    @model_validator(mode="after")
    def _album_scope(self) -> Self:
        # derived here so every place that builds an offer gets it right (CHOICE-SCOPE-7)
        scope = any(p.target.scope == "album" for p in self.preview)
        if scope != self.album_scope:
            object.__setattr__(self, "album_scope", scope)
        return self


class CustomField(BaseModel):
    """A field offered for free entry, with its current value (TAGS-CHOOSE-4)."""

    model_config = _FROZEN

    field: str
    kind: CustomKind = "text"
    value: FieldValue = None
    suggestions: list[str] = Field(
        default_factory=list[str],
        description="Known values offered while typing; free entry still allowed "
        "(TAGS-CHOOSE-4: the options_from rules file's values for its target)",
    )


class RememberSettings(BaseModel):
    """Where a decision is remembered (CHOICE-MEMORY-3, -4)."""

    model_config = _FROZEN

    file: str = Field(description="Relative to the profile's rules/ folder")
    by: str = Field(description="The album field remembered by")
    value: str = Field(description="The album's value of that field")
    field: str | None = Field(
        default=None, description="The custom field whose value names a custom decision"
    )
    total: int = Field(default=0, description="Decisions remembered for this value so far")


class LearnSettings(BaseModel):
    """Where a custom decision is remembered (TAGS-CHOOSE-10)."""

    model_config = _FROZEN

    rules_file: str = Field(description="Relative to the profile's rules/ folder")
    rank_by: str
    target: str
    unmatched: list[str] = Field(
        default_factory=list[str], description="The album's rank_by values no rule matched"
    )


class LearnedRule(BaseModel):
    """A rule a decision added to the rules file; undo removes it again (B-234)."""

    model_config = _FROZEN

    label: str
    when: str | None = Field(default=None, description="None: a known value (TAGS-CHOOSE-8)")
    value: FieldValue = Field(description="What the rule sets on the rules file's target")


class MatchedTrack(BaseModel):
    """A track of the album that ``show_tracks`` matched (CHOICE-GROUPS-12)."""

    model_config = _FROZEN

    item_id: str
    label: str = Field(description='Track label, "3. Title" (REVIEW-4)')
    title: str
    facts: list[str] = Field(
        default_factory=list[str], description="The named facts this track matched"
    )
    # Lists, not tuples: openapi-fetch reads tuples back as plain arrays.
    spans: list[list[int]] = Field(
        default_factory=list[list[int]],
        description="[start, end) offsets into title the query matched (CHOICE-SCOPE-6)",
    )


class ChoiceReview(BaseModel):
    """An album waiting in the review queue for a choice (TAGS-CHOOSE-3)."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _legacy_link_list(cls, data: object) -> object:
        """Reviews stored before REVIEW-POLISH-3 hold one ``link_list`` and served
        ``search_links``."""
        if not isinstance(data, dict):
            return data
        fields = dict(cast("dict[str, Any]", data))
        old = fields.pop("link_list", None)
        fields.pop("search_links", None)
        fields.pop("search_album", None)  # served only (SEARCH-LINKS-14)
        if old is not None:
            fields.setdefault("link_lists", [old])
        return fields

    id: str
    profile: str
    run_id: str
    step_id: str
    album_id: str
    label: str
    message: str | None = None
    shown: dict[str, FieldValue] = Field(default_factory=dict[str, FieldValue])
    shown_kinds: dict[str, Literal["duration"]] = Field(
        default_factory=dict[str, Literal["duration"]],
        description="Display kind of shown fields: durations show as m:ss (REVIEW-CONTEXT-6)",
    )
    options: list[ChoiceOffer]
    suggested: str | None = Field(default=None, description="Key of the suggested option")
    custom: list[CustomField] = Field(default_factory=list[CustomField])
    known_name: str | None = Field(
        default=None, description="Field whose value 'This is one artist' remembers"
    )
    known_name_value: str | None = None
    known_name_option: str | None = Field(
        default=None, description="Label 'This is one artist' decides with (TAGS-CHOOSE-13)"
    )
    known_name_actions: list[dict[str, Any]] = Field(
        default_factory=list[dict[str, Any]],
        description="That option's actions; none leaves the album unchanged",
    )
    learn: LearnSettings | None = None
    on_reject: ChoiceOnReject = "stop"
    group_by: str | None = Field(
        default=None, description="Album field the review queue can group by (CHOICE-GROUPS-1)"
    )
    group_value: str | None = Field(
        default=None, description="The album's group_by value when the review was created"
    )
    grouped: bool = Field(
        default=True,
        description="False: the album didn't match group_when and always gets its own card "
        "(CHOICE-GROUPS-15)",
    )
    album: str | None = Field(default=None, description="The album's name, for a group card")
    year: int | None = Field(default=None, description="The album's year, for a group card")
    original_year: int | None = Field(
        default=None, description="The album's original year, shown before year (TAGS-CHOOSE-4)"
    )
    matched_tracks: list[MatchedTrack] = Field(
        default_factory=list[MatchedTrack],
        description="Tracks show_tracks matched, at most MATCHED_TRACKS_MAX (CHOICE-GROUPS-12)",
    )
    matched_more: int = Field(default=0, description="Matching tracks beyond the list")
    matched_all: bool = Field(default=False, description="Every track matched")
    matched_facts: list[str] = Field(
        default_factory=list[str], description="Facts any track matched, in show_tracks order"
    )
    matched_shown: list[str] = Field(
        default_factory=list[str],
        description="Shown fields the suggested option's suggest.when matched (REVIEW-POLISH-6)",
    )
    tracks: int = Field(default=0, description="The album's track count (CHOICE-SCOPE-5)")
    artist: str | None = Field(
        default=None, description="albumartist, else artist: fills {artist} (SEARCH-LINKS-4)"
    )
    link_lists: list[str] = Field(
        default_factory=list[str],
        description="The step's with.search_links list names, in order (REVIEW-POLISH-3)",
    )
    search_link_groups: list[SearchLinkGroup] = Field(
        default_factory=list[SearchLinkGroup],
        description="link_lists' entries, one group per list the profile has, filled when "
        "served (SEARCH-LINKS-6, REVIEW-POLISH-4)",
    )
    search_album: str | None = Field(
        default=None,
        description="The album name searches use, from the profile when served: album with "
        "the search-name patterns removed (SEARCH-LINKS-11, -14)",
    )
    state: ChoiceState = "pending"
    created_at: datetime
    decided_by: str | None = None
    decided_at: datetime | None = None
    chosen: str | None = Field(default=None, description="Key of the chosen option")
    note: str | None = None
    changeset_id: str | None = None
    learned: str | None = Field(
        default=None, description="What the decision added to a rules file (TAGS-CHOOSE-10, -13)"
    )
    learned_rules: list[LearnedRule] = Field(
        default_factory=list[LearnedRule],
        description="Rules the decision added to the learn rules file; undo removes them",
    )
    ai_input: ChoiceSuggestInput | None = Field(
        default=None, description="What an AI suggestion request sends (AI-SUGGEST-2)"
    )
    ai: ChoiceAI | None = Field(default=None, description="AI suggestions (AI-SUGGEST-9)")
    remember: RememberSettings | None = None
    group_default: bool = Field(
        default=False, description="The step's review tab starts grouped (CHOICE-MEMORY-9)"
    )
    remembered: str | None = Field(
        default=None,
        description="The label the decision added to the remember file; cleared when it is "
        "undone (CHOICE-MEMORY-4)",
    )
    variant_field: str | None = Field(
        default=None, description="options_from_variants: the field asked about"
    )
    variant_value: str | None = Field(
        default=None, description="That field's value when the review was made"
    )
    variant_carry_files: list[str] = Field(
        default_factory=list[str],
        description="remember files keyed by that field, carried on a spelling change "
        "(ARTIST-VARIANTS-12e)",
    )
    variant_edits: list[VariantEdit] = Field(
        default_factory=list[VariantEdit],
        description="Memory writes the decision made; undone with it (ARTIST-VARIANTS-12e)",
    )
    variant_rename_state: VariantRenameState | None = Field(
        default=None,
        description="Deferred library rename lifecycle (ARTIST-VARIANTS-12h): 'pending' until "
        "move_with executes it ('applied') or the lane drops/reopens it ('dropped')",
    )
    variant_rename_step_id: str | None = Field(
        default=None,
        description="The move_with step id where this deferred library rename executes "
        "(ARTIST-VARIANTS-12h)",
    )
    variant_rename_changeset_id: str | None = Field(
        default=None,
        description="The library.move FileChangeSet id that executed this deferred rename, "
        "for unified undo (LIBRARY-MOVE-20)",
    )
    variant_rename_applied_ids: list[str] = Field(
        default_factory=list[str],
        description="ChangeSet ids (tags and library folder moves) created when the deferred "
        "rename ran (LIBRARY-MOVE-20)",
    )

    def hold_key(self) -> str:
        return self.album_id

    def option(self, key: str) -> ChoiceOffer | None:
        return next((o for o in self.options if o.key == key), None)


# -- AI suggestions (F-AI-SUGGEST) ----------------------------------------------------

SuggestMode = Literal["off", "unsure", "always"]
#: The AI task that suggests options for a choice review (AI-SUGGEST-4).
SUGGEST_TASK = "choice.suggest"


class SuggestOption(BaseModel):
    """An option the review offers, as the AI sees it (AI-SUGGEST-2)."""

    model_config = _FROZEN

    key: str
    label: str
    description: str | None = None
    rule: bool = False
    fallback: bool = False
    matched: int = 0


class SuggestRule(BaseModel):
    """A rule of the rules file. ``actions`` are kept for choosing it, never sent."""

    model_config = _FROZEN

    label: str
    description: str | None = None
    actions: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])


class ChoiceSuggestInput(BaseModel):
    """The ``choice.suggest`` task's input, fixed when the review is created."""

    model_config = _FROZEN

    album: str
    message: str | None = None
    shown: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    rank_by: str | None = None
    rank_values: list[str] = Field(default_factory=list[str])
    options: list[SuggestOption] = Field(default_factory=list[SuggestOption])
    rules: list[SuggestRule] = Field(default_factory=list[SuggestRule])
    custom: list[str] = Field(default_factory=list[str])
    context: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    remembered: dict[str, int] = Field(
        default_factory=dict[str, int],
        description="Earlier decisions for the album's remember value (CHOICE-MEMORY-8a)",
    )
    remembered_by: str | None = Field(default=None, description="The field remembered by")
    guidance: str | None = None
    provider: str | None = None
    max_suggestions: int = Field(default=3, ge=1, le=10)
    allow_new: bool = True


#: ``with.ai.context`` entry prefix for a track field (AI-SUGGEST-16).
TRACKS_PREFIX: Final = "tracks."
#: Distinct track values sent per entry; the rest become "and N more" (fixed, AI-SUGGEST-16).
TRACK_VALUES_MAX: Final = 20


def _context_field(entry: str) -> str:
    if not FIELD_NAME.fullmatch(entry.removeprefix(TRACKS_PREFIX)):
        raise ValueError(
            f"context entry {entry!r} must be a field name or tracks.<field> "
            f"(field names match {FIELD_NAME.pattern})"
        )
    return entry


#: An album field, or ``tracks.<field>`` for the values across the tracks (AI-SUGGEST-16).
ContextField = Annotated[str, AfterValidator(_context_field)]


def track_values(album: AlbumSnapshot, field: str) -> list[str]:
    """Distinct values of an item field across the tracks, most tracks first (AI-SUGGEST-16)."""
    counts: Counter[str] = Counter()
    for item in album.items:  # already in disc/track order
        raw = item.path if field == "path" else item.fields.get(field)
        values = raw if isinstance(raw, list) else [raw]
        texts = [str(v) for v in values if v is not None and str(v)]
        counts.update(list(dict.fromkeys(texts)))  # once per track
    ranked = [v for v, _ in counts.most_common()]  # stable: ties keep first-seen order
    more = len(ranked) - TRACK_VALUES_MAX
    return ranked[:TRACK_VALUES_MAX] + ([f"and {more} more"] if more > 0 else [])


def json_value(value: FieldValue) -> JsonValue:
    """A field value as sent to the AI: lists as strings, other values as they are."""
    return [str(v) for v in value] if isinstance(value, list) else value


def ai_context(album: AlbumSnapshot, fields: list[str]) -> dict[str, JsonValue]:
    """An AI request's ``context``: album values typed, ``tracks.<field>`` as track values."""
    out: dict[str, JsonValue] = {}
    for f in fields:
        if f.startswith(TRACKS_PREFIX):
            out[f] = list[JsonValue](track_values(album, f.removeprefix(TRACKS_PREFIX)))
            continue
        out[f] = json_value(album.fields.get(f))
    return out


#: The AI task that suggests options for a group of choice reviews (CHOICE-MEMORY-8).
SUGGEST_GROUP_TASK = "choice.suggest_group"
#: Albums per ``choice.suggest_group`` request, and per group card ask (CHOICE-MEMORY-8).
GROUP_REQUEST_MAX = 25
GROUP_ASK_MAX = 50


class ChoiceGroupSuggestInput(BaseModel):
    """The ``choice.suggest_group`` task's input: the ticked albums' own inputs."""

    model_config = _FROZEN

    group_by: str | None = None
    group_value: str | None = None
    albums: list[ChoiceSuggestInput] = Field(min_length=1, max_length=GROUP_REQUEST_MAX)


class ChoiceAISuggestion(BaseModel):
    """One ranked AI suggestion (AI-SUGGEST-4, -5). Exactly one of ``option`` (an offered
    option's key, or a rule the AI named) and ``values`` (a new custom value) is set."""

    model_config = _FROZEN

    rank: int
    label: str
    option: str | None = None
    rule: str | None = Field(default=None, description="A rules-file label not offered")
    values: dict[str, list[str]] = Field(default_factory=dict[str, list[str]])
    new: bool = False
    confidence: float = Field(ge=0, le=1)
    rationale: str = ""


class ChoiceAI(BaseModel):
    """AI suggestions stored with a review (AI-SUGGEST-9)."""

    model_config = _FROZEN

    suggestions: list[ChoiceAISuggestion] = Field(default_factory=list[ChoiceAISuggestion])
    provider: str | None = None
    model: str | None = None
    prompt_version: int | None = None
    usage: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    cached: bool = False
    auto: bool = Field(default=False, description="Asked when the review opened (AI-SUGGEST-8)")
    group: bool = Field(
        default=False, description="Asked for the whole group card (CHOICE-MEMORY-8)"
    )
    at: datetime | None = None
    error: str | None = None


def rules_unsure(options: list[SuggestOption]) -> bool:
    """Whether ``unsure`` mode asks the AI (AI-SUGGEST-7): no option, only fallback
    options, or a tie between the top two ranked rule options."""
    if not options:
        return True
    if all(o.fallback for o in options):
        return True
    ranked = [o for o in options if o.rule]
    return len(ranked) >= 2 and ranked[0].matched == ranked[1].matched


def with_ai(review: ChoiceReview, ai: ChoiceAI) -> ChoiceReview:
    """``review`` with ``ai`` stored; a suggested rule that isn't offered becomes an extra
    option (``a<n>``, ``from_ai``) so choosing it is an ordinary decision (AI-SUGGEST-6)."""
    options = [o for o in review.options if not o.from_ai]
    rules = {r.label: r for r in (review.ai_input.rules if review.ai_input else [])}
    suggestions: list[ChoiceAISuggestion] = []
    for s in ai.suggestions:
        if s.rule is not None and s.rule in rules:
            rule = rules[s.rule]
            key = f"a{len([o for o in options if o.from_ai])}"
            options.append(
                ChoiceOffer(
                    key=key,
                    label=rule.label,
                    actions=rule.actions,
                    rule=True,
                    description=rule.description,
                    from_ai=True,
                )
            )
            s = s.model_copy(update={"option": key})
        suggestions.append(s)
    stored = ai.model_copy(update={"suggestions": suggestions})
    return review.model_copy(update={"options": options, "ai": stored})


ChoiceReview.model_rebuild()

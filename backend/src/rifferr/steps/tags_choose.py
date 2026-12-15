"""The ``tags.choose`` step (S-TAGS-CHOOSE): a review with choices.

For each album, every option's tag-script actions run on the album's values
(``rifferr.tagscript``); the options that change something are offered in the review
queue, the likely one preselected, with free entry for the ``custom`` fields. Only the
album's lane waits. The decision becomes one ChangeSet applied through the engine (the
worker's ``choice_apply`` job). Options are data: no code runs, so no trust is needed.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from rifferr.backends.base import BackendCapabilities, LibraryBackend, QueryError, TemplateError
from rifferr.choice_memory import Counts, favourite, load_memory, lookup
from rifferr.choice_rules import (
    RulesError,
    RulesFile,
    load_rules,
    resolve_rules,
    rule_values,
    substitute,
)
from rifferr.core.changeset import (
    ChangeSetProposal,
    FieldName,
)
from rifferr.core.choices import (
    CUSTOM,
    LINK_LIST_PATTERN,
    MATCHED_TRACKS_MAX,
    SUGGEST_TASK,
    ChoiceAI,
    ChoiceAISuggestion,
    ChoiceOffer,
    ChoicePreview,
    ChoiceReview,
    ChoiceSettings,
    ChoiceSuggestInput,
    CustomField,
    CustomKind,
    LearnSettings,
    MatchedTrack,
    RememberSettings,
    SuggestMode,
    SuggestOption,
    SuggestRule,
    rules_unsure,
)
from rifferr.core.facts import referenced
from rifferr.core.moves import MoveSettings
from rifferr.core.snapshot import AlbumSnapshot, FieldValue, label
from rifferr.core.workflow.template_fields import TEMPLATE_EXTRA
from rifferr.core.workflow.validation import ALBUM_FACTS_REF
from rifferr.engine import StepContext, StepFailure, StepResult
from rifferr.engine.review import track_labels
from rifferr.engine.steps import AIUnavailableError, ChoiceRequest
from rifferr.steps import variant_offers
from rifferr.steps.tagscript import proposal
from rifferr.tagscript.evaluator import ScriptResult, run_script
from rifferr.tagscript.models import Action, TagScript, script_path_problem

ACTIONS_ADAPTER_KEY = "actions"


class Suggest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    when: str = Field(
        min_length=1, description="Backend query (a beets query); may use album facts"
    )


class ChoiceOption(BaseModel):
    """One outcome a person can choose (TAGS-CHOOSE-1)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(min_length=1)
    suggest: Suggest | None = Field(
        default=None, description="Preselect this option when its query matches (TAGS-CHOOSE-2)"
    )
    actions: list[Action] = Field(
        description="Tag-script actions; empty: changes nothing (CHOICE-SCOPE-1, TAGS-CHOOSE-13)"
    )


class ChoiceAIParams(BaseModel):
    """``with.ai``: what an AI suggestion request sends (AI-SUGGEST-1). When it runs by
    itself is the profile's setting; ``mode`` is only this workflow's default."""

    model_config = ConfigDict(extra="forbid")

    context: list[FieldName] = Field(
        default_factory=list[str], description="Album fields sent to the AI"
    )
    guidance: str | None = Field(
        default=None, description="Markdown notes for the AI, relative to the profile directory"
    )
    provider: str | None = Field(default=None, description="One of the profile's AI providers")
    max_suggestions: int = Field(default=3, ge=1, le=10)
    allow_new: bool = Field(default=True, description="May suggest values no option has")
    mode: SuggestMode | None = Field(
        default=None, description="off | unsure | always; Settings can override it"
    )


class Remember(BaseModel):
    """Where decisions are remembered (F-CHOICE-MEMORY CHOICE-MEMORY-3)."""

    model_config = ConfigDict(extra="forbid")

    file: str = Field(description="A YAML file under the profile's rules/ folder")
    by: FieldName | None = Field(
        default=None, description="Album field to remember by (default: group_by)"
    )
    when: str | None = Field(
        default=None,
        min_length=1,
        description="Backend query; albums that don't match are neither remembered nor looked up",
    )

    @field_validator("file")
    @classmethod
    def _relative(cls, value: str) -> str:
        problem = script_path_problem(value)
        if problem:
            raise ValueError(problem.replace("scripts/", "rules/"))
        return value


class ShowTracks(BaseModel):
    """``with.show_tracks``: which of the album's tracks the card lists (CHOICE-GROUPS-12).
    Exactly one of ``query`` and ``facts``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    query: str | None = Field(default=None, min_length=1, description="A backend item query")
    facts: list[str] = Field(
        default_factory=list[str],
        description="Named album facts (ALBUM-FACTS-2, without rf_); their queries are used",
    )

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.query is None) == (not self.facts):
            raise ValueError("give exactly one of query and facts")
        if len(set(self.facts)) != len(self.facts):
            raise ValueError("facts must be unique")
        return self


class TagsChooseParams(BaseModel):
    """``with:`` of a ``tags.choose`` step."""

    model_config = ConfigDict(extra="forbid")

    query: str | None = Field(
        default=None,
        description="Albums to ask about: a backend query (a beets query) that may use album "
        "facts (C-ALBUM-FACTS). Default: every album of the step",
    )
    message: str | None = Field(
        default=None,
        description="Shown for each album: a beets template",
        json_schema_extra=TEMPLATE_EXTRA,
    )
    show: list[FieldName] = Field(default_factory=list[str], description="Fields to show")
    options: list[ChoiceOption] = Field(default_factory=list[ChoiceOption])
    options_from: str | None = Field(
        default=None, description="Rules file with more options, relative to the profile's rules/"
    )
    rank_by: FieldName | None = Field(
        default=None,
        description="List field: rules are ranked by how many of its values they match",
    )
    custom: list[FieldName] = Field(
        default_factory=list[str], description="Fields offered for free entry"
    )
    when_single: Literal["review", "auto"] = Field(
        default="review",
        description="auto: apply the only option that changes something without review "
        "(not with custom fields)",
    )
    when_none: Literal["review", "skip"] = Field(
        default="review",
        description="skip: an album no option changes goes on without review, even with "
        "custom fields (TAGS-CHOOSE-14)",
    )
    on_reject: Literal["stop", "continue"] = Field(
        default="stop", description="On reject, stop the album's lane or let it go on"
    )
    learn: bool = Field(
        default=False,
        description="Add a rule to the rules file for a custom decision (TAGS-CHOOSE-10)",
    )
    known_name: FieldName | None = Field(
        default=None,
        description="Remember this field's value in the artist-name rules when the "
        "known_name_option is chosen (TAGS-CHOOSE-13)",
    )
    known_name_option: str | None = Field(
        default=None,
        description="The option that remembers the name; always offered while the field has "
        "a value, even when it changes nothing (its actions may be empty)",
    )
    ai: ChoiceAIParams | None = Field(
        default=None, description="Offer AI suggestions on the review (F-AI-SUGGEST)"
    )
    group_by: FieldName = Field(
        default="albumartist",
        description="Album field the review queue can group these reviews by (CHOICE-GROUPS-1)",
    )
    group_when: str | None = Field(
        default=None,
        description="Backend query; albums that don't match always get their own card "
        '(CHOICE-GROUPS-15). Unset: the profile\'s choices.group_when; "": no default',
    )
    show_tracks: ShowTracks | None = Field(
        default=None,
        description="List the album's tracks a query or named facts match (CHOICE-GROUPS-12)",
        json_schema_extra={"x-rifferr-ref": ALBUM_FACTS_REF},
    )
    search_links: str | None = Field(
        default=None,
        pattern=LINK_LIST_PATTERN,
        description="A list of the profile's choices.search_links shown as search buttons on "
        "each card (SEARCH-LINKS-4); unset: none",
    )
    offer_unchanged: bool = Field(
        default=False,
        description="Offer options that would change nothing, marked current (CHOICE-MEMORY-1)",
    )
    remember: Remember | None = Field(
        default=None,
        description="Remember each decision by an album field and suggest it next time "
        "(CHOICE-MEMORY-3)",
    )
    group_default: bool = Field(
        default=False,
        description="The review tab starts grouped by group_by (CHOICE-MEMORY-9)",
    )
    options_from_variants: FieldName | None = Field(
        default=None,
        description="Offer the other spellings of this field's value that the library or the "
        "album holds (F-ARTIST-VARIANTS); such albums always wait for review",
    )
    move_with: str | None = Field(
        default=None,
        description="With options_from_variants: the library.move step whose settings move "
        "renamed library albums' folders (ARTIST-VARIANTS-12a)",
    )

    @field_validator("options_from")
    @classmethod
    def _relative(cls, value: str | None) -> str | None:
        if value is None:
            return None
        problem = script_path_problem(value)
        if problem:
            raise ValueError(problem.replace("scripts/", "rules/"))
        return value

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (
            not self.options
            and self.options_from is None
            and not self.custom
            and self.options_from_variants is None
        ):
            raise ValueError("give options, options_from, options_from_variants or custom fields")
        if self.options_from_variants is not None:  # ARTIST-VARIANTS-11, -12a
            if self.when_single == "auto" or self.when_none == "skip":
                raise ValueError(
                    "options_from_variants always waits for review: drop when_single: auto "
                    "and when_none: skip"
                )
            if self.move_with is None:
                raise ValueError(
                    "options_from_variants needs move_with: the library.move step that "
                    "moves renamed albums' folders"
                )
        elif self.move_with is not None:
            raise ValueError("move_with goes with options_from_variants")
        if self.rank_by is not None and self.options_from is None:
            raise ValueError("rank_by ranks the rules of options_from")
        if self.learn and (self.options_from is None or self.rank_by is None or not self.custom):
            raise ValueError("learn needs options_from, rank_by and custom fields")
        labels = [o.label for o in self.options]
        if len(set(labels)) != len(labels):
            raise ValueError("option labels must be unique")
        if self.known_name_option is not None and self.known_name is None:
            raise ValueError("known_name_option needs known_name")
        if self.ai is not None and self.when_single == "auto":  # AI-SUGGEST-15
            raise ValueError(
                "ai can't be combined with when_single: auto; AI suggestions always wait "
                "for a person"
            )
        return self


def known_name_value(params: TagsChooseParams, album: AlbumSnapshot) -> str | None:
    """The name the known_name_option remembers (TAGS-CHOOSE-13), if the field has one."""
    if params.known_name is None:
        return None
    raw = album.fields.get(params.known_name)
    return str(raw) if raw not in (None, "", []) and not isinstance(raw, list) else None


def _pending_rename_specs(
    reviews: Sequence[ChoiceReview], *, exclude_album: str | None = None
) -> list[tuple[str, str, str]]:
    """``(field, old, new)`` tuples for chosen deferred library renames (ARTIST-VARIANTS-12h)."""
    out: list[tuple[str, str, str]] = []
    for r in reviews:
        if exclude_album is not None and r.album_id == exclude_album:
            continue
        offer = r.option(r.chosen) if r.chosen else None
        v = offer.variant if offer is not None else None
        if v is not None and v.kind == "rename":
            out.append((v.field, v.old, v.new))
    return out


def _extra_known_names(
    backend: LibraryBackend, pending: Sequence[tuple[str, str, str]]
) -> frozenset[str]:
    """New spellings treated as known in ``rf_known_albumartist`` while their old spelling's
    rename is pending (ARTIST-VARIANTS-12h): read-only, never mutates artist-names.yaml."""
    if not pending:
        return frozenset()
    names = backend.artist_names()
    return frozenset(
        new.strip().casefold()
        for field, old, new in pending
        if field == "albumartist" and names.is_known(old) and new.strip()
    )


def with_facts(
    backend: LibraryBackend,
    album: AlbumSnapshot,
    text: str,
    extra_known: frozenset[str] = frozenset(),
) -> AlbumSnapshot:
    """``album`` with its computed facts when ``text`` names one (ALBUM-FACTS-3)."""
    if "rf_" not in text:
        return album
    facts = backend.album_facts(album, only=referenced(text))
    if extra_known:
        aa = _text(album.fields.get("albumartist"))
        if aa is not None and aa.strip().casefold() in extra_known:
            facts = {**facts, "rf_known_albumartist": 1}
    return album.model_copy(update={"fields": {**album.fields, **facts}})


def _matches(
    backend: LibraryBackend,
    query: str,
    album: AlbumSnapshot,
    extra_known: frozenset[str] = frozenset(),
) -> bool:
    return backend.matches(query, with_facts(backend, album, query, extra_known))


def _run(actions: list[Any], album: AlbumSnapshot, backend: LibraryBackend) -> ScriptResult:
    script = TagScript.model_validate({"idempotence": "off", ACTIONS_ADAPTER_KEY: actions})
    return run_script(script, album, backend)


def _preview(result: ScriptResult) -> list[ChoicePreview]:
    return [
        ChoicePreview(
            target=d.target, field=d.field, before=d.before, after=d.after, deleted=d.deleted
        )
        for d in result.diffs()
    ]


def _dump(actions: list[Any]) -> list[dict[str, Any]]:
    return [
        a.model_dump(mode="json", by_alias=True, exclude_none=True)
        if isinstance(a, BaseModel)
        else dict(a)
        for a in actions
    ]


def rank_values(album: AlbumSnapshot, field: str) -> list[str]:
    value = album.fields.get(field)
    if isinstance(value, list):
        return [v for v in value if v]
    if value is None or value == "":
        return []
    return [str(value)]


def _custom_kind(backend: LibraryBackend, name: str, value: FieldValue) -> CustomKind:
    if isinstance(value, list):
        return "list"
    try:
        return "list" if isinstance(backend.coerce(name, "a"), list) else "text"
    except (ValueError, TypeError):
        return "text"


class _Offers:
    """Options offered for one album, in order, with their rank."""

    def __init__(self) -> None:
        self.offers: list[ChoiceOffer] = []
        self.labels: set[str] = set()

    def add(self, offer: ChoiceOffer) -> None:
        self.offers.append(offer)
        self.labels.add(offer.label)


def rule_offers(
    rules: RulesFile,
    album: AlbumSnapshot,
    backend: LibraryBackend,
    rank_by: str | None,
    taken: set[str],
    keep: Callable[[str], bool] | None = None,
    extra_known: frozenset[str] = frozenset(),
) -> tuple[list[ChoiceOffer], list[str]]:
    """Rules that match the album, ranked by how many ``rank_by`` values each matches
    (ties keep file order), then fallback options for values no rule matched
    (TAGS-CHOOSE-8, -9). Also returns those unmatched values. A rule that would change
    nothing is offered, marked current, only when ``keep(label)`` (CHOICE-MEMORY-1)."""
    values = rank_values(album, rank_by) if rank_by is not None else []
    matched: set[str] = set()
    ranked: list[tuple[int, int, ChoiceOffer]] = []
    for index, rule in enumerate(rules.rules):
        if rule.when is None:  # a known value only (TAGS-CHOOSE-8)
            continue
        if rank_by is None:
            count = 1 if _matches(backend, rule.when, album, extra_known) else 0
        else:
            hits = [
                v
                for v in values
                if _matches(
                    backend,
                    rule.when,
                    album.model_copy(update={"fields": {**album.fields, rank_by: [v]}}),
                    extra_known,
                )
            ]
            matched.update(hits)
            count = len(hits)
        if count == 0 or rule.label in taken:
            continue
        result = _run(list(rule.actions), album, backend)
        unchanged = not result.diffs()
        if result.error is not None or (unchanged and not (keep and keep(rule.label))):
            continue
        offer = ChoiceOffer(
            key=f"r{index}",
            label=rule.label,
            actions=_dump(list(rule.actions)),
            preview=_preview(result),
            rule=True,
            description=rule.description,
            matched=count,
            current=unchanged,
        )
        ranked.append((count, len(ranked), offer))
    unmatched = [v for v in values if v not in matched]
    if rules.fallback is not None and unmatched:
        by_label: dict[str, int] = {}
        for value in unmatched:
            template = substitute(rules.fallback.template, "value", backend.escape_template(value))
            try:
                choice = backend.evaluate(template, album).strip()
            except TemplateError:
                choice = value
            if choice:
                by_label[choice] = by_label.get(choice, 0) + 1
        existing = taken | {o.label for _, _, o in ranked}
        for index, (choice, count) in enumerate(by_label.items()):
            if choice in existing:
                continue
            actions = substitute(rules.fallback.actions, "choice", backend.escape_template(choice))
            try:
                result = _run(actions, album, backend)
            except ValueError as exc:
                raise StepFailure(f"rules file fallback actions: {exc}") from None
            unchanged = not result.diffs()
            if result.error is not None or (unchanged and not (keep and keep(choice))):
                continue
            offer = ChoiceOffer(
                key=f"f{index}",
                label=choice,
                actions=_dump(actions),
                preview=_preview(result),
                rule=True,
                matched=count,
                current=unchanged,
            )
            ranked.append((count, len(ranked), offer))
    ranked.sort(key=lambda r: (-r[0], r[1]))
    return [o for _, _, o in ranked], unmatched


class TagsChooseStep:
    name = "tags.choose"
    waits = "always"  # may put items in the review queue (UI-REFRESH-13)
    params_model = TagsChooseParams
    default_apply = "auto"  # the choice was the review; when_single: auto (TAGS-CHOOSE-7)
    requires = BackendCapabilities(query=True, templates=True, apply=True)

    async def run(self, ctx: StepContext) -> StepResult:
        with ctx.backend.session():  # one library for the whole step (BEETS-IMPORT-14b)
            return await self._execute(ctx)

    async def _execute(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, TagsChooseParams)
        backend = ctx.backend
        rules: RulesFile | None = None
        if params.options_from is not None:
            if ctx.profile_dir is None:
                raise StepFailure("this run has no profile folder to read rules from")
            try:
                rules = load_rules(resolve_rules(ctx.profile_dir, params.options_from))
            except RulesError as exc:
                raise StepFailure(str(exc)) from None
            if params.learn and rules.target is None:
                raise StepFailure(f"rules file {params.options_from}: learn needs a target")
        if params.search_links is not None:
            lists = ctx.profile_settings.choices if ctx.profile_settings else ChoiceSettings()
            if lists.link_list(params.search_links) is None:
                ctx.log(
                    f"warning: search_links: the profile has no list '{params.search_links}' "
                    f"in choices.search_links (it has: {', '.join(sorted(lists.link_lists()))}); "
                    "the cards show no search links"
                )
        memory: dict[str, Counts] | None = None
        if params.remember is not None:  # CHOICE-MEMORY-3, read once per step
            if ctx.profile_dir is None:
                raise StepFailure("this run has no profile folder to read remembered choices from")
            try:
                path = resolve_rules(ctx.profile_dir, params.remember.file, must_exist=False)
                memory = load_memory(path)
            except RulesError as exc:
                raise StepFailure(str(exc)) from None
        variants: _VariantSetup | None = None
        if params.options_from_variants is not None:
            variants = _variant_setup(ctx, params)
        track_queries = _track_queries(params.show_tracks, backend)
        asked = applied = skipped = 0
        choices: list[dict[str, Any]] = []
        # AI suggestions run concurrently (ai.concurrency); reviews still open, and
        # outcomes are still counted, in album order.
        gate = asyncio.Semaphore(_ai_concurrency(ctx))
        queue: deque[tuple[str, asyncio.Task[ChoiceAI] | None, _Finish]] = deque()

        async def gated(ask: Coroutine[Any, Any, ChoiceAI]) -> ChoiceAI:
            async with gate:
                return await ask

        async def drain(wait: bool) -> None:
            nonlocal asked, applied, skipped
            while queue and not ctx.cancelled:
                album_id, task, finish = queue[0]
                if task is not None and not task.done():
                    if not wait:
                        return
                    await asyncio.wait([task])
                    continue
                queue.popleft()
                try:
                    outcome = finish(task.result() if task is not None else None)
                except (QueryError, TemplateError) as exc:
                    ctx.fail_target(album_id, str(exc))
                    continue
                if outcome is None:
                    skipped += 1
                    continue
                choices.append(outcome)
                if outcome["decided_by"] == "auto":
                    applied += 1
                else:
                    asked += 1

        try:
            for album in ctx.albums():
                if ctx.cancelled:
                    break
                try:
                    lane_renames = _pending_rename_specs(
                        ctx.pending_variant_renames(album_id=album.id)
                    )
                    extra_known = _extra_known_names(backend, lane_renames)
                    if params.query is not None and not _matches(
                        backend, params.query, album, extra_known
                    ):
                        continue
                    outcome = self._album(
                        ctx,
                        params,
                        rules,
                        memory,
                        album,
                        track_queries,
                        variants,
                        lane_renames=lane_renames,
                        extra_known=extra_known,
                    )
                except (QueryError, TemplateError) as exc:
                    ctx.fail_target(album.id, str(exc))
                    continue
                if isinstance(outcome, _Review):
                    task = asyncio.ensure_future(gated(outcome.ask)) if outcome.ask else None
                    queue.append((album.id, task, outcome.finish))
                else:
                    queue.append((album.id, None, lambda _ai, done=outcome: done))
                if any(task is not None for _, task, _ in queue):
                    await asyncio.sleep(0)  # let the suggestions start while later albums run
                await drain(False)
            await drain(wait=True)
        finally:  # cancelled, or a step error: no suggestion is left running
            tasks = [task for _, task, _ in queue if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if asked:
            ctx.log(f"waiting for {asked} choice(s)")
        return StepResult(
            outputs={
                "asked": asked,
                "applied": applied,
                "unchanged": skipped,
                "choices": choices,  # pyright: ignore[reportArgumentType]
                "changesets": len(ctx.proposed),
            }
        )

    def _album(
        self,
        ctx: StepContext,
        params: TagsChooseParams,
        rules: RulesFile | None,
        memory: dict[str, Counts] | None,
        album: AlbumSnapshot,
        track_queries: list[tuple[str | None, str]],
        variants: _VariantSetup | None = None,
        *,
        lane_renames: Sequence[tuple[str, str, str]] = (),
        extra_known: frozenset[str] = frozenset(),
    ) -> dict[str, Any] | _Review | None:
        backend = ctx.backend
        offers = _Offers()
        suggested: str | None = None
        variant_value: str | None = None
        if variants is not None:  # F-ARTIST-VARIANTS
            assert params.options_from_variants is not None
            other_renames = _pending_rename_specs(
                ctx.pending_variant_renames(all_runs=True), exclude_album=album.id
            )
            found = variant_offers.build(
                backend,
                album,
                params.options_from_variants,
                move_settings=variants.move,
                move_step_id=params.move_with,
                carry_files=variants.carry,
                profile_dir=ctx.profile_dir,
                open_albums=ctx.open_albums(),
                pending_renames=other_renames,
            )
            if not found.offers:  # ARTIST-VARIANTS-11: no variant, no review
                ctx.log(f"{album.id}: no other spelling", target=album.id)
                return None
            for offer in found.offers:
                offers.add(offer)
            suggested = found.suggested
            variant_value = found.value
        known_actions: list[dict[str, Any]] = []
        group_when = _group_when(params, ctx)
        grouped = group_when is None or _matches(backend, group_when, album, extra_known)
        remember = _remember(params, rules, memory, album, backend, group_when, extra_known)
        counts: Counts = {}
        if remember is not None and memory is not None:
            counts = dict(lookup(memory, remember.value))
            # ARTIST-VARIANTS-12h: read-only fallback to old spelling's counts while pending
            for field, old, new in lane_renames:
                if (
                    field == remember.by
                    and new.casefold() == remember.value.casefold()
                    and old.casefold() != remember.value.casefold()
                ):
                    for lbl, n in lookup(memory, old).items():
                        counts[lbl] = counts.get(lbl, 0) + n
            if counts:
                remember = remember.model_copy(update={"total": sum(counts.values())})

        def keep(option_label: str) -> bool:  # CHOICE-MEMORY-1, -5
            return params.offer_unchanged or option_label in counts

        for index, option in enumerate(params.options):  # TAGS-CHOOSE-1
            changes = False
            preview: list[ChoicePreview] = []
            if option.actions:
                result = _run(list(option.actions), album, backend)
                if result.error is not None:
                    ctx.log(
                        f"{album.id}: option {option.label!r}: {result.error}", "warning", album.id
                    )
                    continue
                changes = bool(result.diffs())
                preview = _preview(result)
            key = f"o{index}"
            remembers: str | None = None
            if option.label == params.known_name_option:
                known_actions = _dump(list(option.actions))
                remembers = known_name_value(params, album)
            no_change = not option.actions and remembers is None  # CHOICE-SCOPE-1
            if not changes and remembers is None and not no_change and not keep(option.label):
                continue
            offers.add(
                ChoiceOffer(
                    key=key,
                    label=option.label,
                    actions=_dump(list(option.actions)),
                    preview=preview,
                    remembers=remembers,
                    current=not changes and remembers is None and not no_change,
                    no_change=no_change,
                )
            )
            if (
                suggested is None
                and option.suggest is not None
                and _matches(backend, option.suggest.when, album, extra_known)
            ):  # TAGS-CHOOSE-2
                suggested = key
        unmatched: list[str] = []
        if rules is not None:
            ranked, unmatched = rule_offers(
                rules, album, backend, params.rank_by, offers.labels, keep, extra_known
            )
            for offer in ranked:
                offers.add(offer)
            if suggested is None and ranked:
                suggested = ranked[0].key
        if counts:  # CHOICE-MEMORY-5: every remembered option, the favourite preselected
            assert remember is not None
            for offer in _remembered_offers(counts, offers.labels, rules, remember, album, backend):
                offers.add(offer)
            offers.offers = [
                o.model_copy(update={"remembered": counts[o.label]}) if o.label in counts else o
                for o in offers.offers
            ]
            best = favourite(counts)
            suggested = next((o.key for o in offers.offers if o.label == best), suggested)
        album_label = label(album)
        changing = [o for o in offers.offers if not o.current and not o.no_change]
        if (not offers.offers and not params.custom) or (
            not changing and params.when_none == "skip"  # CHOICE-MEMORY-2
        ):
            ctx.log(f"{album.id}: no option changes anything", target=album.id)
            return None
        record: dict[str, Any] = {
            "album_id": album.id,
            "offered": [o.label for o in offers.offers],
            "suggested": next((o.label for o in offers.offers if o.key == suggested), None),
        }
        if (
            params.when_single == "auto"
            and len(offers.offers) == 1
            and not params.custom
            and offers.offers[0] in changing  # not current or no-change (CHOICE-SCOPE-3)
            and offers.offers[0].remembers is None  # remembering a name is the person's call
        ):
            only = offers.offers[0]  # TAGS-CHOOSE-7
            result = _run(only.actions, album, backend)
            made = proposal(result, f"{ctx.step.id}")
            if made is not None:
                ctx.propose(
                    ChangeSetProposal(rationale=only.label, targets=list(made.targets or []))
                )
            ctx.log(f"{album.id}: {only.label} (the only option)", target=album.id)
            return {**record, "chosen": only.label, "decided_by": "auto"}
        message: str | None = None
        if params.message is not None:
            message = backend.evaluate(params.message, album)
        known = rule_values(rules) if rules is not None else []
        custom = [
            CustomField(
                field=f,
                kind=_custom_kind(backend, f, album.fields.get(f)),
                value=album.fields.get(f),
                suggestions=known if rules is not None and f == rules.target else [],
            )
            for f in params.custom
        ]
        known_value = known_name_value(params, album)
        learn: LearnSettings | None = None
        if params.learn and rules is not None and rules.target is not None:
            assert params.options_from is not None
            assert params.rank_by is not None
            learn = LearnSettings(
                rules_file=params.options_from,
                rank_by=params.rank_by,
                target=rules.target,
                unmatched=unmatched,
            )
        # shown fields may name album facts (rf_items, rf_length, ...)
        facts = with_facts(backend, album, " ".join(params.show), extra_known).fields
        shown: dict[str, FieldValue] = {f: facts.get(f) for f in params.show}
        ai_input: ChoiceSuggestInput | None = None
        ask: Coroutine[Any, Any, ChoiceAI] | None = None
        if params.ai is not None and ctx.ai_configured:
            ai_input = _ai_input(params, params.ai, rules, album, album_label, message, shown,
                                 offers.offers)  # fmt: skip
            if counts:  # CHOICE-MEMORY-8a
                assert remember is not None
                ai_input = ai_input.model_copy(
                    update={"remembered": dict(counts), "remembered_by": remember.by}
                )
            if _auto(ctx, params.ai, ai_input):
                ask = _ask(ctx, ai_input, album.id)

        def finish(ai: ChoiceAI | None) -> dict[str, Any]:
            matched = _matched_tracks(backend, album, track_queries)
            review_id = ctx.request_choice(
                ChoiceRequest(
                    album_id=album.id,
                    label=album_label,
                    options=offers.offers,
                    message=message,
                    shown=shown,
                    shown_kinds=dict(backend.field_kinds(list(shown))),
                    suggested=suggested,
                    custom=custom,
                    known_name=params.known_name if known_value is not None else None,
                    known_name_value=known_value,
                    known_name_option=params.known_name_option or "One artist"
                    if known_value is not None
                    else None,
                    known_name_actions=known_actions if known_value is not None else [],
                    learn=learn,
                    on_reject=params.on_reject,
                    ai_input=ai_input,
                    ai=ai,
                    group_by=params.group_by,
                    group_value=_group_value(album.fields.get(params.group_by)),
                    grouped=grouped,
                    album=_text(album.fields.get("album")),
                    year=_year(album.fields.get("year")),
                    artist=_text(album.fields.get("albumartist"))
                    or _text(album.fields.get("artist")),
                    link_list=params.search_links,
                    matched_tracks=matched.tracks,
                    matched_more=matched.more,
                    matched_all=matched.all,
                    matched_facts=matched.facts,
                    tracks=len(album.items),
                    remember=remember,
                    group_default=params.group_default,
                    variant_field=params.options_from_variants,
                    variant_value=variant_value,
                    variant_carry_files=variants.carry if variants is not None else [],
                )
            )
            if ai is not None:
                record["ai_suggestions"] = [x.label for x in ai.suggestions]
            return {**record, "review_id": review_id, "chosen": None, "decided_by": None}

        return _Review(ask, finish)  # opened by the step, in album order


_Finish = Callable[[ChoiceAI | None], dict[str, Any] | None]


@dataclass(frozen=True)
class _Review:
    """An album's review, opened by ``finish`` once its AI suggestion (if any) is back."""

    ask: Coroutine[Any, Any, ChoiceAI] | None
    finish: _Finish


@dataclass(frozen=True)
class _VariantSetup:
    move: MoveSettings
    carry: list[str]


def _variant_setup(ctx: StepContext, params: TagsChooseParams) -> _VariantSetup:
    """``move_with``'s settings and the remember files keyed by the field (-12a, -12e)."""
    field_name = params.options_from_variants
    if ctx.backend.artist_variant_rules() is None:
        ctx.log(
            "warning: no rifferr.artist_variants rules file in the beets config; no album "
            "is asked about"
        )
    move = ctx.other_steps("library.move").get(params.move_with or "")
    settings = getattr(move, "settings", None)
    if move is None or settings is None:
        raise StepFailure(f"move_with: no library.move step {params.move_with!r} in this workflow")
    carry: list[str] = []
    for other in ctx.other_steps("tags.choose").values():
        if not isinstance(other, TagsChooseParams) or other.remember is None:
            continue
        if (other.remember.by or other.group_by) == field_name:
            carry.append(other.remember.file)
    return _VariantSetup(move=settings(), carry=list(dict.fromkeys(carry)))


def _remember(
    params: TagsChooseParams,
    rules: RulesFile | None,
    memory: dict[str, Counts] | None,
    album: AlbumSnapshot,
    backend: LibraryBackend,
    group_when: str | None,
    extra_known: frozenset[str] = frozenset(),
) -> RememberSettings | None:
    """Where this album's decision is remembered, if at all (CHOICE-MEMORY-3); ``when``
    defaults to the step's ``group_when``."""
    spec = params.remember
    if spec is None or memory is None:
        return None
    by = spec.by or params.group_by
    value = _group_value(album.fields.get(by))
    when = spec.when if spec.when is not None else group_when
    if value is None or (when is not None and not _matches(backend, when, album, extra_known)):
        return None
    target = rules.target if rules is not None and rules.target is not None else None
    field = target or (params.custom[0] if params.custom else None)
    return RememberSettings(
        file=spec.file,
        by=by,
        value=value,
        field=field,
        total=sum(lookup(memory, value).values()),
    )


def _remembered_offers(
    counts: Counts,
    taken: set[str],
    rules: RulesFile | None,
    remember: RememberSettings,
    album: AlbumSnapshot,
    backend: LibraryBackend,
) -> list[ChoiceOffer]:
    """Remembered labels no option offers yet: a rules-file rule by that label, or else
    the label set as a custom value (CHOICE-MEMORY-5)."""
    out: list[ChoiceOffer] = []
    for index, name in enumerate(counts):
        if name in taken:
            continue
        rule = next((r for r in rules.rules if r.label == name), None) if rules else None
        if rule is not None:
            actions = _dump(list(rule.actions))
        elif remember.field is not None:
            field = remember.field
            text = backend.escape_template(name)
            value: Any = (
                [text] if _custom_kind(backend, field, album.fields.get(field)) == "list" else text
            )
            actions = [{"set": {field: value}}]
        else:
            continue
        result = _run(actions, album, backend)
        if result.error is not None:
            continue
        out.append(
            ChoiceOffer(
                key=f"m{index}",
                label=name,
                actions=actions,
                preview=_preview(result),
                rule=rule is not None,
                description=rule.description if rule is not None else None,
                current=not result.diffs(),
            )
        )
    return out


def _track_queries(
    show: ShowTracks | None, backend: LibraryBackend
) -> list[tuple[str | None, str]]:
    """(fact name or None, item query) pairs for ``show_tracks`` (CHOICE-GROUPS-12, -13)."""
    if show is None:
        return []
    if show.query is not None:
        return [(None, show.query)]
    known = backend.album_fact_queries()
    missing = [f for f in show.facts if f not in known]
    if missing:
        names = ", ".join(sorted(known)) or "none"
        raise StepFailure(
            f"show_tracks: unknown album fact {', '.join(missing)} (configured: {names})"
        )
    return [(f, known[f]) for f in show.facts]


class _Matched:
    def __init__(self) -> None:
        self.tracks: list[MatchedTrack] = []
        self.more = 0
        self.all = False
        self.facts: list[str] = []


def _matched_tracks(
    backend: LibraryBackend, album: AlbumSnapshot, queries: list[tuple[str | None, str]]
) -> _Matched:
    """The album's tracks ``queries`` match, by track label (CHOICE-GROUPS-12). A query
    that doesn't parse raises QueryError, failing this album only (CHOICE-GROUPS-13)."""
    out = _Matched()
    if not queries:
        return out
    labels = track_labels(album)
    hits: list[MatchedTrack] = []
    for item in album.items:
        facts = [name for name, query in queries if backend.matches(query, item)]
        if not facts:
            continue
        names = [f for f in facts if f is not None]
        hits.append(
            MatchedTrack(
                item_id=item.id,
                label=labels.get(item.id, item.id),
                title=_text(item.fields.get("title")) or "",
                facts=names,
            )
        )
        out.facts += [f for f in names if f not in out.facts]
    order = [name for name, _ in queries]
    out.facts.sort(key=order.index)
    out.all = bool(hits) and len(hits) == len(album.items)
    out.tracks = hits[:MATCHED_TRACKS_MAX]
    out.more = len(hits) - len(out.tracks)
    return out


def _text(value: FieldValue) -> str | None:
    if value is None or value == "" or isinstance(value, list):
        return None
    return str(value)


def _year(value: FieldValue) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _group_when(params: TagsChooseParams, ctx: StepContext) -> str | None:
    """The step's group_when, else the profile's choices.group_when; "" is none
    (CHOICE-GROUPS-15)."""
    if params.group_when is not None:
        return params.group_when or None
    settings = ctx.profile_settings
    return settings.choices.group_when if settings is not None else None


def _group_value(value: FieldValue) -> str | None:
    """The value a review is grouped by; empty is None (its own group, CHOICE-GROUPS-3)."""
    if isinstance(value, list):
        parts = [str(v) for v in value if v not in (None, "")]
        return "; ".join(parts) or None
    return _text(value)


def _json(value: FieldValue) -> JsonValue:
    if isinstance(value, list):
        return [str(v) for v in value]
    return value


def _ai_input(
    params: TagsChooseParams,
    ai: ChoiceAIParams,
    rules: RulesFile | None,
    album: AlbumSnapshot,
    album_label: str,
    message: str | None,
    shown: dict[str, FieldValue],
    offers: list[ChoiceOffer],
) -> ChoiceSuggestInput:
    """What a suggestion request sends; fixed with the review (AI-SUGGEST-2)."""
    return ChoiceSuggestInput(
        album=album_label,
        message=message,
        shown={k: _json(v) for k, v in shown.items()},
        rank_by=params.rank_by,
        rank_values=rank_values(album, params.rank_by) if params.rank_by else [],
        options=[
            SuggestOption(
                key=o.key,
                label=o.label,
                description=o.description,
                rule=o.rule,
                fallback=o.key.startswith("f"),
                matched=o.matched,
            )
            for o in offers
        ],
        rules=[
            SuggestRule(label=r.label, description=r.description, actions=_dump(list(r.actions)))
            for r in (rules.rules if rules is not None else [])
        ],
        custom=list(params.custom),
        context={f: _json(album.fields.get(f)) for f in ai.context},
        guidance=ai.guidance,
        provider=ai.provider,
        max_suggestions=ai.max_suggestions,
        allow_new=ai.allow_new,
    )


def _ai_concurrency(ctx: StepContext) -> int:
    """How many AI suggestions run at once: the profile's ``ai.concurrency`` (AI-CORE-19)."""
    return ctx.profile_settings.ai.concurrency if ctx.profile_settings is not None else 1


def _auto(ctx: StepContext, ai: ChoiceAIParams, inp: ChoiceSuggestInput) -> bool:
    """Whether to ask the AI now, before the review opens (AI-SUGGEST-7)."""
    settings = ctx.profile_settings.ai.suggest if ctx.profile_settings is not None else None
    if settings is None:
        mode = ai.mode or "unsure"
    else:
        mode = settings.mode_for(ctx.workflow, ctx.step.id, ai.mode)
    if mode == "always":
        return True
    return mode == "unsure" and rules_unsure(inp.options)


async def _ask(ctx: StepContext, inp: ChoiceSuggestInput, album_id: str) -> ChoiceAI:
    """Ask once; a failure becomes a note on the review, never a failed lane (AI-SUGGEST-8)."""
    try:
        answer = await ctx.ask_ai(SUGGEST_TASK, inp, provider=inp.provider, target=album_id)
    except AIUnavailableError as exc:
        ctx.log(f"{album_id}: AI suggestion failed: {exc}", "warning", album_id)
        return ChoiceAI(auto=True, error=str(exc), at=datetime.now(UTC))
    raw = answer.value if isinstance(answer.value, list) else []
    return ChoiceAI(
        suggestions=[ChoiceAISuggestion.model_validate(x) for x in raw],
        provider=answer.provider,
        model=answer.model,
        prompt_version=answer.prompt_version,
        usage=answer.usage,
        cached=answer.cached,
        auto=True,
        at=datetime.now(UTC),
    )


__all__ = ["ALBUM_FACTS_REF", "CUSTOM", "ShowTracks", "TagsChooseParams", "TagsChooseStep"]

"""Profiles: variables, backend settings and secret references (C-PROFILE).

Pure: parsing takes text and an environment mapping. Reading profile
directories lives in ``rifferr.profile_store``; resolving secrets in
``rifferr.credentials``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PositiveInt, field_validator
from pydantic_core import PydanticCustomError

from rifferr.core.ai import AISettings
from rifferr.core.changeset import FieldName
from rifferr.core.covers import CoverSettings
from rifferr.core.duration import Duration
from rifferr.core.notify import NotifySettings
from rifferr.core.search_links import ChoiceSettings
from rifferr.core.search_name import SearchSettings
from rifferr.core.workflow import VarDecl, substitute
from rifferr.core.workflow.errors import ValidationError
from rifferr.core.workflow.interpolation import InterpolationError
from rifferr.core.workflow.loader import validate_model
from rifferr.core.workflow.yamldoc import RoundTripDoc, YamlSyntaxError, parse

PROFILE_NAME_PATTERN: Final = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
VAR_NAME_PATTERN: Final = r"^[A-Za-z_][A-Za-z0-9_]*$"
ENV_NAME_PATTERN: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SECRET_REF_HELP: Final = (
    "must be keyring:<service>/<name>, env:<VAR> or file:<absolute path>, not a literal value"
)
#: Secret values shorter than this aren't redacted (they would mangle ordinary text).
MIN_REDACT_LENGTH: Final = 4


class ProfileError(ValueError):
    """A profile is missing, misnamed or unusable for the requested operation."""


class ProfileLoadError(Exception):
    """``profile.yaml`` is invalid; ``errors`` carry file locations."""

    def __init__(self, errors: list[ValidationError]) -> None:
        self.errors = errors
        super().__init__("\n".join(str(e) for e in errors))


class VarResolutionError(ProfileError):
    def __init__(self, var: str, message: str) -> None:
        self.var = var
        super().__init__(message)


def validate_profile_name(name: str) -> str:
    if not PROFILE_NAME_PATTERN.match(name):
        raise ProfileError(
            f"invalid profile name {name!r}: use lowercase letters, digits, '-' and '_' "
            "(at most 64 characters, starting with a letter or digit)"
        )
    return name


# -- secrets ------------------------------------------------------------------


class SecretRef(BaseModel):
    """Where a secret lives. Never the secret itself (PROFILE-4)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["keyring", "env", "file"]
    target: str

    @classmethod
    def parse(cls, value: object) -> SecretRef:
        if isinstance(value, SecretRef):
            return value
        if isinstance(value, dict):
            return cls.model_validate(value)
        if isinstance(value, str):
            kind, sep, target = value.partition(":")
            if sep and _valid_target(kind, target):
                return cls(kind=kind, target=target)  # type: ignore[arg-type]
        raise PydanticCustomError("secret_ref", SECRET_REF_HELP)

    def __str__(self) -> str:
        return f"{self.kind}:{self.target}"


def _valid_target(kind: str, target: str) -> bool:
    if kind == "keyring":
        service, sep, name = target.partition("/")
        return bool(sep and service and name)
    if kind == "env":
        return bool(ENV_NAME_PATTERN.match(target))
    if kind == "file":
        return target.startswith("/")
    return False


class Secret:
    """A resolved secret value. Its repr and str never show the value (PROFILE-5)."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret('***')"

    def __str__(self) -> str:
        return "***"

    def __format__(self, spec: str) -> str:
        return "***"


class Redactor:
    """Masks known secret values in text bound for logs and events (PROFILE-5)."""

    def __init__(self, secrets: Iterable[Secret]) -> None:
        self._values: set[str] = set()
        self._pattern: re.Pattern[str] | None = None
        for s in secrets:
            self.add(s)

    def add(self, secret: Secret) -> None:
        """Also mask ``secret`` from now on (e.g. a secret resolved mid-run)."""
        value = secret.reveal()
        # Multi-line values (PEM keys, JSON credentials) are also masked line by line,
        # because output is logged one line at a time.
        parts = [value, *(ln.strip() for ln in value.splitlines())]
        new = {v for v in parts if len(v) >= MIN_REDACT_LENGTH} - self._values
        if not new:
            return
        self._values |= new
        ordered = sorted(self._values, key=len, reverse=True)
        self._pattern = re.compile("|".join(map(re.escape, ordered)))

    def redact(self, text: str) -> str:
        return self._pattern.sub("***", text) if self._pattern else text


# -- models -------------------------------------------------------------------


DEFAULT_IDLE_TIMEOUT = 600


class WorkerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idle_timeout: PositiveInt | None = Field(
        default=DEFAULT_IDLE_TIMEOUT,
        description="Seconds a worker with no run stays up; null: until server shutdown",
    )


class BeetsSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    beetsdir: str | None = Field(
        default=None,
        description="beets config directory (BEETSDIR). Unset: library steps refuse to run.",
    )


class ChangeSettings(BaseModel):
    """How applied ChangeSets reach the library (C-CHANGESET CHANGESET-10)."""

    model_config = ConfigDict(extra="forbid")

    write_tags: bool = Field(
        default=True,
        description="Also write changed tags to the audio files (beets' own writer). "
        "false: change only the library database.",
    )
    protect: list[FieldName] = Field(
        default_factory=list[str],
        description="Fields beets.command steps may not change, e.g. [year, month, day, "
        "albumartist]: values a command changes are set back afterwards (BEETS-COMMAND-15)",
    )


class GridColumns(BaseModel):
    """Default tag-grid columns per scope (TAG-GRID-3). Unset: the UI's built-in default."""

    model_config = ConfigDict(extra="forbid")

    album: list[str] | None = Field(default=None, description="Field names, in order")
    item: list[str] | None = Field(default=None, description="Field names, in order")


class ScriptSettings(BaseModel):
    """Tag scripts switched on for "Run on library" (F-IN-PLACE IN-PLACE-10)."""

    model_config = ConfigDict(extra="forbid")

    run_on_library: list[str] = Field(
        default_factory=list[str],
        description="Script names (as in the scripts/ folder) that may run on the library",
    )


class FilesSettings(BaseModel):
    """``files.cleanup`` trash handling (S-FILES-CLEANUP FILES-CLEANUP-16)."""

    model_config = ConfigDict(extra="forbid")

    trash_keep: Duration | None = Field(
        default=None,
        description="Delete trashed run folders older than this, e.g. 30d; unset: keep",
    )


_REFUSED_LIBRARY_COMMANDS: Final = {
    "import": "use the beets.import or beets.adopt action instead",
    "config": "config opens an editor; edit the beets config directly",
    "edit": "edit opens an interactive editor; use the tag grid or a tag script instead",
}


class SavedQuery(BaseModel):
    """A reusable library filter shown on the Library page (LIBRARY-HUB-11)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    query: str = Field(default="", max_length=1000)
    scope: Literal["album", "item"] = "album"
    description: str | None = Field(default=None, max_length=500)


class LibraryCommand(BaseModel):
    """A profile-configured custom ``beet`` command surfaced on the Library Actions tab
    (LIBRARY-HUB-11). Requires content-hash trust before running."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    command: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    args: list[str] = Field(default_factory=list[str])
    description: str | None = Field(default=None, max_length=500)
    query: str = Field(default="", max_length=1000)
    limit: int = Field(default=200, ge=1, le=10000)
    read_only: bool = False

    @field_validator("command")
    @classmethod
    def _not_refused(cls, value: str) -> str:
        reason = _REFUSED_LIBRARY_COMMANDS.get(value)
        if reason is not None:
            raise ValueError(f"subcommand '{value}' is not allowed: {reason}")
        return value


class LetterBar(BaseModel):
    """The Browse tab's artist-initial letter bar (LIBRARY-HUB-13)."""

    model_config = ConfigDict(extra="forbid")

    skip_words: list[Annotated[str, Field(min_length=1, max_length=40)]] = Field(
        default_factory=lambda: ["The"],
        max_length=50,
        description="Leading words ignored when filing an album artist under a letter",
    )


class UiSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grid_columns: GridColumns = Field(default_factory=GridColumns)
    letter_bar: LetterBar = Field(default_factory=LetterBar)
    saved_queries: list[SavedQuery] = Field(
        default_factory=list[SavedQuery],
        description="Named beets queries offered on the Library page (LIBRARY-HUB-11)",
    )
    library_commands: list[LibraryCommand] = Field(
        default_factory=list[LibraryCommand],
        description="Custom beet commands surfaced on the Library Actions tab; require trust",
    )
    move_with: str | None = Field(
        default=None,
        description="<workflow file>#<step id> of a library.move step in this profile's "
        "workflows/ folder whose folder rules bulk edits and the Out-of-place paths check "
        "use, e.g. main.yaml#final-move (LIBRARY-HUB-17)",
    )

    @field_validator("move_with")
    @classmethod
    def _move_with_shape(cls, value: str | None) -> str | None:
        # Only the shape here: the file and step are checked when used (LIBRARY-HUB-18).
        if value is not None and (not MOVE_WITH_PATTERN.fullmatch(value) or ".." in value):
            raise ValueError(
                "move_with must be <workflow file>#<step id>, a plain .yaml or .yml file name "
                "in the profile's workflows/ folder, e.g. main.yaml#final-move"
            )
        return value


MOVE_WITH_PATTERN: Final = re.compile(r"[^/\\#]+\.ya?ml#[^#]+")


VarName = Annotated[str, Field(pattern=VAR_NAME_PATTERN)]
SecretRefField = Annotated[SecretRef, BeforeValidator(SecretRef.parse)]


class EditionSettings(BaseModel):
    """``editions:`` (F-EDITION-COMPARE)."""

    model_config = ConfigDict(extra="forbid")

    rules: str | None = Field(
        default=None,
        description="Edition rules file, relative to the profile folder; unset: no edition "
        "verdict on duplicate decisions (EDITION-COMPARE-6)",
    )


class ProfileFile(BaseModel):
    """The contents of ``profile.yaml`` (PROFILE-2)."""

    model_config = ConfigDict(extra="forbid")

    backend: str = "beets"
    beets: BeetsSettings = Field(default_factory=BeetsSettings)
    worker: WorkerSettings = Field(default_factory=WorkerSettings)
    changes: ChangeSettings = Field(default_factory=ChangeSettings)
    ui: UiSettings = Field(default_factory=UiSettings)
    notify: NotifySettings = Field(default_factory=NotifySettings)
    files: FilesSettings = Field(default_factory=FilesSettings)
    scripts: ScriptSettings = Field(default_factory=ScriptSettings)
    covers: CoverSettings = Field(default_factory=CoverSettings)
    choices: ChoiceSettings = Field(default_factory=ChoiceSettings)
    search: SearchSettings = Field(default_factory=SearchSettings)
    ai: AISettings = Field(default_factory=AISettings)
    editions: EditionSettings = Field(default_factory=EditionSettings)
    vars: dict[VarName, Annotated[str, Field(strict=True)]] = Field(default_factory=dict[str, str])
    secrets: dict[str, SecretRefField] = Field(default_factory=dict[str, SecretRef])
    timezone: str | None = Field(default=None, description="IANA time zone; default: system")


class Profile(ProfileFile):
    """A loaded profile: file contents with resolved ``vars``."""

    name: str
    root: Path

    def require_beetsdir(self) -> Path:
        if not self.beets.beetsdir:
            raise ProfileError(
                f"profile '{self.name}' has no beets.beetsdir; set it in "
                f"{self.root / 'profile.yaml'} to the beets config directory to use"
            )
        return Path(self.beets.beetsdir)


# -- parsing ------------------------------------------------------------------


def parse_profile(
    text: str,
    source: str,
    *,
    name: str,
    root: Path,
    env: Mapping[str, str],
    timezone_exists: Callable[[str], bool] | None = None,
) -> Profile:
    validate_profile_name(name)
    try:
        doc = parse(text, source)
    except YamlSyntaxError as exc:
        raise ProfileLoadError([exc.error]) from exc
    data: Any = doc.plain()
    if data is None:
        data = {}
    file, errors = validate_model(ProfileFile, data, doc, ())
    if file is None:
        raise ProfileLoadError(errors)
    errors = _semantic_errors(file, doc, env, timezone_exists)
    if errors:
        raise ProfileLoadError(errors)
    return Profile(
        backend=file.backend,
        beets=file.beets,
        worker=file.worker,
        changes=file.changes,
        ui=file.ui,
        notify=file.notify,
        files=file.files,
        scripts=file.scripts,
        covers=file.covers,
        choices=file.choices,
        search=file.search,
        ai=file.ai,
        editions=file.editions,
        vars=resolve_vars(file.vars, env),
        secrets=file.secrets,
        timezone=file.timezone,
        name=name,
        root=root,
    )


def _semantic_errors(
    file: ProfileFile,
    doc: RoundTripDoc,
    env: Mapping[str, str],
    timezone_exists: Callable[[str], bool] | None,
) -> list[ValidationError]:
    errors: list[ValidationError] = []
    try:
        resolve_vars(file.vars, env)
    except VarResolutionError as exc:
        errors.append(doc.error(("vars", exc.var), str(exc)))
    env_targets = {r.target for r in file.secrets.values() if r.kind == "env"}
    for var, value in file.vars.items():  # SEC-104: a var would hand the secret to every step
        for used in sorted(set(re.findall(r"\benv\.([A-Za-z0-9_]+)", value)) & env_targets):
            errors.append(
                doc.error(
                    ("vars", var),
                    f"{var}: environment variable '{used}' holds a secret; "
                    "list the secret under 'secrets:' in a step instead",
                )
            )
    for path, message in file.notify.checked(file.secrets):  # NOTIFY-1
        errors.append(doc.error(path, message))
    for path, message in file.ai.checked(set(file.secrets)):  # AI-CORE-6
        errors.append(doc.error(path, message))
    if file.timezone and timezone_exists and not timezone_exists(file.timezone):
        errors.append(doc.error(("timezone",), f"unknown time zone {file.timezone!r}"))
    return errors


def env_backed_vars(raw: Mapping[str, str]) -> set[str]:
    """Names of profile vars whose value comes from the environment, directly or via other vars."""
    refs = {n: set(re.findall(r"vars\.([A-Za-z0-9_]+)", v)) for n, v in raw.items()}
    backed = {n for n, v in raw.items() if re.search(r"\benv\.", v)}
    while True:
        more = {n for n, r in refs.items() if r & backed} - backed
        if not more:
            return backed
        backed |= more


def resolve_vars(raw: Mapping[str, str], env: Mapping[str, str]) -> dict[str, str]:
    """Resolve ``{{ vars.x }}`` and ``{{ env.X }}`` inside profile vars (PROFILE-7)."""
    done: dict[str, str] = {}

    def visit(name: str, stack: list[str]) -> str:
        if name in done:
            return done[name]
        if name in stack:
            cycle = " -> ".join([*stack[stack.index(name) :], name])
            raise VarResolutionError(stack[0], f"variable cycle: {cycle}")

        def lookup(path: tuple[str, ...]) -> str:
            if len(path) == 2 and path[0] == "vars":
                if path[1] not in raw:
                    raise VarResolutionError(name, f"{name}: unknown variable '{path[1]}'")
                return visit(path[1], [*stack, name])
            if len(path) == 2 and path[0] == "env":
                if path[1] not in env:
                    raise VarResolutionError(
                        name, f"{name}: environment variable '{path[1]}' is not set"
                    )
                return env[path[1]]
            raise VarResolutionError(
                name, f"{name}: profile vars may use only vars.<name> and env.<NAME>"
            )

        try:
            value = substitute(raw[name], lookup)
        except InterpolationError as exc:
            raise VarResolutionError(name, f"{name}: {exc}") from exc
        done[name] = value
        return value

    return {name: visit(name, []) for name in raw}


def merged_vars(profile_vars: Mapping[str, str], decls: Mapping[str, VarDecl]) -> dict[str, str]:
    """Workflow defaults, overridden by profile values (PROFILE-6)."""
    defaults = {k: d.default for k, d in decls.items() if d.default is not None}
    return {**defaults, **profile_vars}


def env_var_name(var: str) -> str:
    """Environment name for a var in shell steps: ``music_dir`` -> ``RIFFERR_VAR_MUSIC_DIR``."""
    return "RIFFERR_VAR_" + re.sub(r"[^A-Za-z0-9]", "_", var).upper()

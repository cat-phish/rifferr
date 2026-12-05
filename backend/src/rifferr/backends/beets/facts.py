"""Album facts in beets (C-ALBUM-FACTS): config, artist-name rules and field types.

Config, in the profile's beets config:

    rifferr:
      artist_names: artist-names.yaml   # relative to the beets directory, or absolute
      album_facts:
        live_tracks: "title::(?i)[(]live[)]"   # rf_live_tracks, rf_share_live_tracks
      folder_facts:                            # C-FOLDER-FACTS
        vinyl_txt: { glob: "*.txt", contains: "(?i)turntable|cartridge" }   # rf_vinyl_txt

Facts are integers, so the ``rifferr`` beets plugin types them (``album_types``) and beets
queries compare them as numbers: ``rf_items:..6``, ``rf_share_multi_artist_tracks:51..``.
"""

from __future__ import annotations

import io
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import beets
from beets.dbcore import types as dbtypes
from beets.library import Album
from pydantic import ValidationError
from ruamel.yaml import YAML, YAMLError
from ruamel.yaml.comments import CommentedMap, CommentedSeq

from rifferr.core.facts import PREFIX, ArtistNames
from rifferr.core.folder_facts import FolderFact
from rifferr.profile_store import atomic_write

BUILT_IN = (
    "items",
    "length",
    "joined_albumartist",
    "known_albumartist",
    "multi_artist_tracks",
    "share_multi_artist_tracks",
    "artist_variant",
)
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


class FactsConfigError(Exception):
    """``rifferr.album_facts`` or ``rifferr.artist_names`` can't be used."""


def queries() -> dict[str, str]:
    """``rifferr.album_facts``: fact name → beets item query (ALBUM-FACTS-2)."""
    section = beets.config["rifferr"]["album_facts"]
    raw: Any = section.get() if section.exists() else None
    if not raw:
        return {}
    if not isinstance(raw, Mapping):
        raise FactsConfigError("rifferr.album_facts must map a fact name to a beets query")
    out: dict[str, str] = {}
    for name, query in raw.items():  # pyright: ignore[reportUnknownVariableType]
        name = str(name)  # pyright: ignore[reportUnknownArgumentType]
        if not _NAME.match(name) or name in BUILT_IN or name.startswith(("share_", "count_")):
            raise FactsConfigError(
                f"rifferr.album_facts.{name}: use lowercase letters, digits and _, not a "
                "built-in fact name"
            )
        out[name] = str(query)  # pyright: ignore[reportUnknownArgumentType]
    return out


def folder_facts() -> dict[str, FolderFact]:
    """``rifferr.folder_facts``: fact name → glob and regex (FOLDER-FACTS-1). A name that
    collides with a built-in fact or an album fact raises (FOLDER-FACTS-5)."""
    section = beets.config["rifferr"]["folder_facts"]
    raw: Any = section.get() if section.exists() else None
    if not raw:
        return {}
    if not isinstance(raw, Mapping):
        raise FactsConfigError("rifferr.folder_facts must map a fact name to {glob, contains}")
    taken = {n: "a built-in fact" for n in BUILT_IN}
    for name in queries():
        taken[name] = taken[f"share_{name}"] = f"rifferr.album_facts.{name}"
    out: dict[str, FolderFact] = {}
    for name, spec in raw.items():  # pyright: ignore[reportUnknownVariableType]
        name = str(name)  # pyright: ignore[reportUnknownArgumentType]
        where = f"rifferr.folder_facts.{name}"
        if not _NAME.match(name) or name.startswith(("share_", "count_")):
            raise FactsConfigError(f"{where}: use lowercase letters, digits and _")
        if name in taken:
            raise FactsConfigError(f"{where} has the same name as {taken[name]}")
        try:
            out[name] = FolderFact.model_validate(spec)
        except ValidationError as exc:
            problems = "; ".join(e["msg"] for e in exc.errors())
            raise FactsConfigError(f"{where}: {problems}") from None
    return out


def names_path(beetsdir: Path) -> Path | None:
    """The artist-name rules file, or None when the config names none (ALBUM-FACTS-7)."""
    section = beets.config["rifferr"]["artist_names"]
    if not section.exists() or not section.get():
        return None
    path = Path(str(section.get())).expanduser()
    return path if path.is_absolute() else beetsdir / path


_cache: dict[Path, tuple[float, ArtistNames]] = {}


def load_names(path: Path | None) -> ArtistNames:
    """The rules in ``path``, re-read when the file changes (a review may add a name)."""
    if path is None:
        return ArtistNames()
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return ArtistNames()
    cached = _cache.get(path)
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        data = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
        names = ArtistNames.from_mapping(data)
    except (YAMLError, ValueError, AttributeError) as exc:
        raise FactsConfigError(f"artist names file {path}: {exc}") from None
    _cache[path] = (mtime, names)
    return names


def add_name(path: Path, name: str) -> str:
    """Append ``name`` to the file's ``names``, keeping comments and order; creates the
    file when missing (TAGS-CHOOSE-13)."""
    yaml = YAML()
    yaml.preserve_quotes = True
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        doc: Any = yaml.load(text) if text.strip() else None
    except (OSError, YAMLError) as exc:
        raise ValueError(f"artist names file {path}: {exc}") from None
    if doc is None:
        doc = CommentedMap()
    if not isinstance(doc, CommentedMap):
        raise ValueError(f"artist names file {path} is not a mapping")
    names: Any = doc.get("names")
    if names is None:
        names = CommentedSeq()
        doc["names"] = names
    if not isinstance(names, CommentedSeq):
        raise ValueError(f"artist names file {path}: names is not a list")
    if name in names:
        return f"{path.name}: {name!r} is already a known name"
    names.append(name)
    out = io.StringIO()
    yaml.dump(doc, out)
    atomic_write(path, out.getvalue().encode("utf-8"))
    _cache.pop(path, None)
    return f"{path.name}: added {name!r} to names"


def remove_name(path: Path, name: str) -> str:
    """Remove every ``names`` entry equal to ``name`` (ignoring case and outer spaces, as
    ALBUM-FACTS-8a matches), keeping comments, order and ``joiners`` (ALBUM-FACTS-7a)."""
    yaml = YAML()
    yaml.preserve_quotes = True
    try:
        doc: Any = yaml.load(path.read_text(encoding="utf-8")) if path.exists() else None
    except (OSError, YAMLError) as exc:
        raise ValueError(f"artist names file {path}: {exc}") from None
    names: Any = doc.get("names") if isinstance(doc, CommentedMap) else None
    wanted = name.strip().casefold()
    hits = (
        [i for i, n in enumerate(names) if str(n).strip().casefold() == wanted]
        if isinstance(names, CommentedSeq)
        else []
    )
    if not hits:
        return f"{path.name}: {name!r} is not a known name"
    assert isinstance(names, CommentedSeq)
    for i in reversed(hits):
        del names[i]
    out = io.StringIO()
    yaml.dump(doc, out)
    atomic_write(path, out.getvalue().encode("utf-8"))
    _cache.pop(path, None)
    return f"{path.name}: removed {name!r} from names"


def field_types() -> dict[str, Any]:
    """Integer types for every fact the plugin can know of in advance."""
    names = [*BUILT_IN]
    for name in queries():
        names += [name, f"share_{name}"]
    names += list(folder_facts())
    album_fields: Any = Album._fields  # pyright: ignore[reportPrivateUsage]
    for field, kind in album_fields.items():
        if isinstance(kind, dbtypes.DelimitedString):
            names.append(f"count_{field}")
    return {PREFIX + n: dbtypes.INTEGER for n in names}


def count_field_types(list_fields: list[str]) -> dict[str, Any]:
    return {f"{PREFIX}count_{f}": dbtypes.INTEGER for f in list_fields}

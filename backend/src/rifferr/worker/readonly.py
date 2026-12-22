"""The read-only worker (WORKER-11): preview and query requests while runs import.

``python -m rifferr.worker --profile P --read-only``. It opens the backend
read-only (BACKEND-13), takes no run, apply or undo jobs and never touches the
job table. Requests arrive as ``request`` commands and are answered with
``response`` messages across bounded concurrent fast and heavy lanes;
``cancel_request`` stops one early.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from pydantic import BaseModel, JsonValue
from pydantic import ValidationError as PydanticValidationError

from rifferr.backends.base import LibraryBackend, QueryError
from rifferr.core.changeset import ChangeSet
from rifferr.core.covers import ART_FIELD
from rifferr.core.library import DuplicateScope, PruneScanAlbum, PruneScanResult, ValueQuery
from rifferr.core.moves import PathFormat
from rifferr.core.profile import Profile
from rifferr.core.prune import find_missing
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot, label
from rifferr.core.workflow.errors import ValidationError
from rifferr.core.workflow.interpolation import (
    InterpolationContext,
    InterpolationError,
    interpolate,
)
from rifferr.engine.changesets import (
    changeset_album,
    current_values,
    shown_values,
    track_list,
)
from rifferr.engine.manual import LibraryQuery, ManualChanges, check_manual, library_page
from rifferr.script_store import ScriptPathError, resolve_script
from rifferr.steps.covers_search import QueryTemplateError, album_query
from rifferr.steps.library_prune import file_exists
from rifferr.tagscript.loader import parse_script
from rifferr.tagscript.models import with_overrides
from rifferr.tagscript.preview import PreviewError, PreviewRequest, PreviewResponse, preview
from rifferr.worker.protocol import MAX_MESSAGE, WorkerCommand, WorkerMessage, encode
from rifferr.worker.reads import RequestFailed, album_art, field_values, item_audio

log = logging.getLogger("rifferr.worker")

Send = Callable[[WorkerMessage], None]
Commands = asyncio.Queue[WorkerCommand | None]


def _invalid(error: ValidationError) -> PreviewResponse:
    return PreviewResponse(validation_errors=[PreviewError.of(error)])


def run_preview(
    profile: Profile,
    backend: LibraryBackend,
    request: PreviewRequest,
    cancelled: Callable[[], bool] = lambda: False,
) -> PreviewResponse:
    """TAGSCRIPT-20: evaluate the request's script; nothing is proposed or written."""
    if (request.script_text is None) == (request.script is None):
        raise RequestFailed("bad_request", "give exactly one of 'script_text' or 'script'")
    source = request.script or "<editor>"
    if request.script is not None:
        try:
            text = resolve_script(profile.root, request.script).read_text(encoding="utf-8")
        except ScriptPathError as exc:
            raise RequestFailed(exc.code, str(exc)) from None
    else:
        text = request.script_text or ""
    ctx = InterpolationContext(
        vars=profile.vars,
        run={"id": "preview", "workflow": "preview"},
        profile={"name": profile.name},
        steps={},
    )
    try:
        script, errors = parse_script(text, source, lambda v: interpolate(v, ctx))
    except InterpolationError as exc:
        return _invalid(ValidationError(source, "", str(exc)))
    if script is None:
        return PreviewResponse(validation_errors=[PreviewError.of(e) for e in errors])
    try:
        script = with_overrides(script, scope=request.scope)
    except ValueError as exc:
        return _invalid(ValidationError(source, "scope", str(exc)))
    with backend.session():  # one library for the whole preview (BEETS-IMPORT-14b)
        try:
            # One past the limit, so preview() still knows to report truncated.
            albums = backend.query(
                Selection(query=request.query, scope=script.scope, limit=request.limit + 1)
            )
        except QueryError as exc:
            return _invalid(ValidationError("<query>", "query", str(exc)))
        return preview(script, albums, backend, limit=request.limit, cancelled=cancelled)


def _parse[M: BaseModel](model: type[M], request: dict[str, JsonValue]) -> M:
    try:
        return model.model_validate(request.get("payload") or {})
    except PydanticValidationError as exc:
        raise RequestFailed("bad_request", str(exc)) from None


#: Full-library or template-heavy scans run in their own bounded lane so they never
#: starve fast cover/browse/review lookups.
HEAVY_KINDS = frozenset(
    {
        "tagscript.preview",
        "library.values",
        "library.fields",
        "library.duplicates",
        "library.path_drift",
        "library.prune_scan",
    }
)
#: Rules-file mutations serialize through a lock so concurrent edits cannot race on disk.
RULES_WRITE_KINDS = frozenset({"names.add", "names.remove", "variants.forget"})
DEFAULT_MAX_FAST = 4
DEFAULT_MAX_HEAVY = 2


@dataclass
class _Pending:
    id: str
    request: dict[str, JsonValue]
    heavy: bool = False
    cancel: threading.Event = field(default_factory=threading.Event)


class ReadOnlyWorker:
    def __init__(
        self,
        profile: Profile,
        backend: LibraryBackend,
        send: Send,
        *,
        idle_timeout: float | None = None,
        max_fast: int = DEFAULT_MAX_FAST,
        max_heavy: int = DEFAULT_MAX_HEAVY,
    ) -> None:
        if backend.capabilities.apply or backend.capabilities.import_:
            raise ValueError("the read-only worker needs a backend opened read-only")
        self.profile = profile
        self.backend = backend
        self.send = send
        self.idle_timeout = idle_timeout
        self.max_fast = max(1, max_fast)
        self.max_heavy = max(1, max_heavy)
        self._fast_queue: list[_Pending] = []
        self._heavy_queue: list[_Pending] = []
        self._active: dict[asyncio.Task[None], _Pending] = {}
        self._fast_active = 0
        self._heavy_active = 0
        self._rules_lock = threading.Lock()

    def _start_ready(self) -> None:
        while self._fast_queue and self._fast_active < self.max_fast:
            pending = self._fast_queue.pop(0)
            self._fast_active += 1
            self._active[asyncio.create_task(self._answer(pending))] = pending
        while self._heavy_queue and self._heavy_active < self.max_heavy:
            pending = self._heavy_queue.pop(0)
            self._heavy_active += 1
            self._active[asyncio.create_task(self._answer(pending))] = pending

    async def serve(self, commands: Commands) -> None:
        """Answer requests until stopped, the server goes away, or idle too long."""
        loop = asyncio.get_running_loop()
        self.send(WorkerMessage(kind="ready"))
        idle_since = loop.time()
        get: asyncio.Future[WorkerCommand | None] = asyncio.ensure_future(commands.get())
        stopping = False
        try:
            while True:
                if not stopping:
                    self._start_ready()
                if not self._active and stopping:
                    return
                timeout = None
                if (
                    not self._active
                    and not self._fast_queue
                    and not self._heavy_queue
                    and self.idle_timeout is not None
                ):
                    timeout = max(0.0, idle_since + self.idle_timeout - loop.time())
                waiting: set[asyncio.Future[object]] = {get, *self._active}  # type: ignore[arg-type]
                done, _ = await asyncio.wait(
                    waiting, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
                )
                if not done:
                    log.info("read-only worker idle for %s s, exiting", self.idle_timeout)
                    return
                finished = [t for t in list(self._active) if t in done]
                for task in finished:
                    pending = self._active.pop(task)
                    if pending.heavy:
                        self._heavy_active -= 1
                    else:
                        self._fast_active -= 1
                if finished:
                    idle_since = loop.time()
                if get in done:
                    command = get.result()
                    get = asyncio.ensure_future(commands.get())
                    stopping = self._handle(command) or stopping
        finally:
            get.cancel()
            for pending in self._active.values():
                pending.cancel.set()
            for task in list(self._active):
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            self._active.clear()
            self._fast_active = 0
            self._heavy_active = 0

    def _handle(self, command: WorkerCommand | None) -> bool:
        if command is None or command.kind == "stop":
            for p in (*self._fast_queue, *self._heavy_queue, *self._active.values()):
                p.cancel.set()
            return True
        if command.profile != self.profile.name:
            self._error(f"read-only worker for '{self.profile.name}' refused '{command.profile}'")
            return False
        if command.kind == "request" and command.request_id is not None:
            req = dict(command.request or {})
            heavy = req.get("kind") in HEAVY_KINDS
            pending = _Pending(command.request_id, req, heavy=heavy)
            (self._heavy_queue if heavy else self._fast_queue).append(pending)
        elif command.kind == "cancel_request":
            for queue in (self._fast_queue, self._heavy_queue):
                for p in list(queue):
                    if p.id == command.request_id:
                        queue.remove(p)
                        self._reply(p.id, error=("cancelled", "cancelled"))
            for p in self._active.values():
                if p.id == command.request_id:
                    p.cancel.set()
        elif command.kind in ("start_run", "cancel_run"):
            self._error("the read-only worker takes no run, apply or undo jobs")
        return False

    async def _answer(self, pending: _Pending) -> None:
        try:
            result = await asyncio.to_thread(self.handle, pending.request, pending.cancel.is_set)
        except RequestFailed as exc:
            self._reply(pending.id, error=(exc.code, str(exc)))
            return
        except Exception as exc:  # a bug or a broken backend: answer, don't die
            log.exception("request %s failed", pending.id)
            self._reply(pending.id, error=("failed", f"{type(exc).__name__}: {exc}"))
            return
        if pending.cancel.is_set():
            self._reply(pending.id, error=("cancelled", "cancelled"))
        else:
            self._reply(pending.id, result=result)

    def handle(
        self, request: dict[str, JsonValue], cancelled: Callable[[], bool]
    ) -> dict[str, JsonValue]:
        kind = request.get("kind")
        if kind == "tagscript.preview":
            try:
                req = PreviewRequest.model_validate(request.get("payload") or {})
            except PydanticValidationError as exc:
                raise RequestFailed("bad_request", str(exc)) from None
            response = run_preview(self.profile, self.backend, req, cancelled)
            return response.model_dump(mode="json")
        if kind == "library.values":
            return field_values(self.profile, self.backend, _parse(ValueQuery, request))
        if kind in ("library.query", "library.fields"):
            try:
                if kind == "library.fields":
                    return dict(self.backend.matching_fields(_parse(Selection, request)))
                page = library_page(self.backend, _parse(LibraryQuery, request))
                return page.model_dump(mode="json")
            except QueryError as exc:
                raise RequestFailed("bad_query", str(exc)) from None
        if kind == "changes.check":  # TAG-GRID-7
            changes = _parse(ManualChanges, request)
            return check_manual(self.backend, changes).model_dump(mode="json")
        if kind == "changes.current":  # REVIEW-QUEUE-3
            changeset = _parse(ChangeSet, request)
            try:
                targets = current_values(self.backend, changeset)
                shown: dict[str, JsonValue] | None = None
                if changeset.show is not None and changeset.show.album:  # REVIEW-CONTEXT-6
                    album = changeset_album(self.backend, changeset)
                    if album is not None:
                        shown = cast(
                            dict[str, JsonValue], shown_values(self.backend, changeset, album)
                        )
            except QueryError as exc:
                raise RequestFailed("bad_query", str(exc)) from None
            why = [f for w in changeset.why for t in w.terms for f in t.fields]
            item = changeset.show.item if changeset.show else []
            names = [*(shown or {}), *item, *why, "length"]
            kinds = cast(dict[str, JsonValue], self.backend.field_kinds(names))
            return {
                "targets": [t.model_dump(mode="json") for t in targets],
                "show": shown,
                "kinds": kinds,
            }
        if kind == "changes.tracks":  # REVIEW-CONTEXT-7
            changeset = _parse(ChangeSet, request)
            try:
                return track_list(self.backend, changeset).model_dump(mode="json")
            except QueryError as exc:
                raise RequestFailed("bad_query", str(exc)) from None
        if kind == "imports.recent":  # F-DASHBOARD DASHBOARD-6
            return recent_albums(self.backend, request)
        if kind == "albums.art":  # S-COVERS-SEARCH COVERS-SEARCH-22, LIBRARY-HUB-3
            return album_art(self.backend, request)
        if kind == "items.audio":  # F-REVIEW-AUDIO REVIEW-AUDIO-6
            return item_audio(self.backend, request)
        if kind == "albums.cover_query":  # F-COVER-PICKER COVER-PICKER-2, -14
            return album_cover_query(self.backend, request)
        if kind in ("names.list", "names.add", "names.remove"):  # ALBUM-FACTS-7a
            if kind in RULES_WRITE_KINDS:
                with self._rules_lock:
                    return artist_names(self.backend, kind, request)
            return artist_names(self.backend, kind, request)
        if kind in ("variants.memory", "variants.forget"):  # ARTIST-VARIANTS-15
            if kind in RULES_WRITE_KINDS:
                with self._rules_lock:
                    return variant_memory(self.backend, kind, request)
            return variant_memory(self.backend, kind, request)
        if kind == "library.stats":  # LIBRARY-HUB-4
            return library_stats(self.backend, request)
        if kind == "library.duplicates":  # LIBRARY-HUB-5
            return library_duplicates(self.backend, request)
        if kind == "library.path_drift":  # LIBRARY-HUB-6
            return library_path_drift(self.backend, request)
        if kind == "library.prune_scan":  # LIBRARY-HUB-7
            return library_prune_scan(self.backend, request)
        raise RequestFailed("bad_request", f"unknown request kind {kind!r}")

    def _reply(
        self,
        request_id: str,
        *,
        result: dict[str, JsonValue] | None = None,
        error: tuple[str, str] | None = None,
    ) -> None:
        if error is not None:
            message = WorkerMessage(
                kind="response", request_id=request_id, error_code=error[0], message=error[1]
            )
        else:
            message = WorkerMessage(kind="response", request_id=request_id, result=result)
            # A line over the server's reader limit would break the whole pipe, not just
            # this request, so answer with an error instead.
            if len(encode(message)) > MAX_MESSAGE:
                message = WorkerMessage(
                    kind="response",
                    request_id=request_id,
                    error_code="response_too_large",
                    message=(
                        f"the answer is over {MAX_MESSAGE // (1024 * 1024)} MB; "
                        "narrow the query or ask for fewer albums"
                    ),
                )
        self.send(message)

    def _error(self, message: str) -> None:
        self.send(WorkerMessage(kind="error", message=message))


def recent_albums(backend: LibraryBackend, request: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """The albums each of ``payload.run_ids`` imported (their ``RUN_MARKER``), with their
    files, and the library folders (DASHBOARD-6, -18)."""
    payload = request.get("payload")
    run_ids = payload.get("run_ids") if isinstance(payload, dict) else None
    if not isinstance(run_ids, list) or not all(isinstance(r, str) for r in run_ids):
        raise RequestFailed("bad_request", "imports.recent needs run_ids: a list of run ids")
    runs: dict[str, JsonValue] = {}
    for run_id in run_ids:
        assert isinstance(run_id, str)
        try:
            albums = backend.query(Selection(run_id=run_id))
        except QueryError as exc:
            raise RequestFailed("bad_query", str(exc)) from None
        runs[run_id] = [
            {
                "id": a.id,
                "label": label(a),
                "path": a.path,
                "items": [i.path for i in a.items],
            }
            for a in albums
        ]
    dirs: list[JsonValue] = (
        [str(d) for d in backend.library_dirs()] if backend.capabilities.files else []
    )
    return {"runs": runs, "library_dirs": dirs}


def _one_album(backend: LibraryBackend, request: dict[str, JsonValue]) -> AlbumSnapshot:
    payload = request.get("payload")
    album_id = payload.get("album_id") if isinstance(payload, dict) else None
    if not isinstance(album_id, str) or not album_id:
        raise RequestFailed("bad_request", "album_id is required")
    try:
        found = backend.query(Selection(ids=(album_id,)))
    except QueryError as exc:
        raise RequestFailed("bad_query", str(exc)) from None
    if not found:
        raise RequestFailed("not_found", f"album {album_id} not found")
    return found[0]


def artist_names(
    backend: LibraryBackend, kind: str, request: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    """List, add or remove known artist names (ALBUM-FACTS-7a). The names file is a rules
    file, not the library, so the read-only worker may write it and answers at once."""
    message: str | None = None
    if kind != "names.list":
        payload = request.get("payload")
        name = payload.get("name") if isinstance(payload, dict) else None
        if not isinstance(name, str) or not name.strip():
            raise RequestFailed("bad_request", f"{kind} needs a non-empty name")
        try:
            if kind == "names.add":
                message = backend.add_artist_name(name.strip())
            else:
                message = backend.remove_artist_name(name)
        except ValueError as exc:
            raise RequestFailed("no_names_file", str(exc)) from None
    file = backend.artist_names_file()
    try:
        names = list(backend.artist_names().names)
    except Exception as exc:  # a broken names file: say so, don't die
        raise RequestFailed("bad_names_file", str(exc)) from None
    return {"file": file, "names": cast(JsonValue, names), "message": message}


def variant_memory(
    backend: LibraryBackend, kind: str, request: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    """List or forget remembered artist-variant decisions (ARTIST-VARIANTS-15). A rules
    file, not the library: the read-only worker may write it."""
    message: str | None = None
    try:
        if kind == "variants.forget":
            payload = request.get("payload")
            body = payload if isinstance(payload, dict) else {}
            pair = body.get("different")
            key = body.get("preferred")
            if isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) for x in pair):
                lines = backend.edit_variant_memory(
                    different=[(str(pair[0]), str(pair[1]))], remove=True
                )
            elif isinstance(key, str) and key:
                lines = backend.edit_variant_memory(preferred={key: ""}, remove=True)
            else:
                raise RequestFailed("bad_request", "give different: [a, b] or preferred: key")
            message = "; ".join(lines) or "nothing changed"
        memory = backend.variant_memory()
        file = backend.artist_variants_file()
    except ValueError as exc:  # no or a broken rules or memory file
        raise RequestFailed("no_variants_file", str(exc)) from None
    return {
        "file": file,
        "different": cast(JsonValue, memory.different),
        "preferred": cast(JsonValue, memory.preferred),
        "message": message,
    }


def library_stats(backend: LibraryBackend, request: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Fast library overview stats (LIBRARY-HUB-4)."""
    payload = request.get("payload")
    raw_limit = payload.get("recent_limit") if isinstance(payload, dict) else None
    limit = raw_limit if isinstance(raw_limit, int) and 0 <= raw_limit <= 50 else 15
    try:
        stats = backend.library_stats(recent_limit=limit)
    except QueryError as exc:
        raise RequestFailed("bad_query", str(exc)) from None
    return stats.model_dump(mode="json")


def library_duplicates(
    backend: LibraryBackend, request: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    """Duplicate groups in the library, read-only (LIBRARY-HUB-5)."""
    payload = request.get("payload") if isinstance(request.get("payload"), dict) else {}
    assert isinstance(payload, dict)
    raw_by = payload.get("by", "album")
    by: DuplicateScope = (
        raw_by if raw_by in ("album", "mb_albumid", "item", "loose") else "album"  # type: ignore[assignment]
    )
    query = str(payload.get("query") or "")
    raw_limit = payload.get("limit")
    limit = raw_limit if isinstance(raw_limit, int) and 1 <= raw_limit <= 500 else 200
    try:
        groups = backend.find_duplicates(by=by, query=query, limit=limit)
    except QueryError as exc:
        raise RequestFailed("bad_query", str(exc)) from None
    return {"groups": [g.model_dump(mode="json") for g in groups]}


def library_path_drift(
    backend: LibraryBackend, request: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    """Albums whose files differ from configured path formats (LIBRARY-HUB-6)."""
    payload = request.get("payload") if isinstance(request.get("payload"), dict) else {}
    assert isinstance(payload, dict)
    query = str(payload.get("query") or "")
    raw_limit = payload.get("limit")
    limit = raw_limit if isinstance(raw_limit, int) and 1 <= raw_limit <= 500 else 200
    # LIBRARY-HUB-24: ui.move_with's folder rules instead of the backend's own.
    raw_paths = payload.get("paths")
    formats = (
        [PathFormat.model_validate(f) for f in raw_paths] if isinstance(raw_paths, list) else None
    )
    directory = payload.get("directory")
    try:
        result = backend.preview_path_drift(
            query=query,
            limit=limit,
            formats=formats,
            directory=Path(directory) if isinstance(directory, str) else None,
            in_library_only=payload.get("in_library_only") is True,
        )
    except QueryError as exc:
        raise RequestFailed("bad_query", str(exc)) from None
    return result.model_dump(mode="json")


def library_prune_scan(
    backend: LibraryBackend, request: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    """Scan for albums whose files are missing from disk, read-only (LIBRARY-HUB-7)."""
    payload = request.get("payload") if isinstance(request.get("payload"), dict) else {}
    assert isinstance(payload, dict)
    query = str(payload.get("query") or "")
    try:
        albums = backend.query(Selection(query=query))
    except QueryError as exc:
        raise RequestFailed("bad_query", str(exc)) from None
    dirs = backend.library_dirs() if backend.capabilities.files else []
    exists = file_exists(dirs)
    gone, partial = find_missing(albums, exists)

    result = PruneScanResult(
        checked=len(albums),
        missing=[
            PruneScanAlbum(
                id=a.album_id,
                label=a.label,
                path=a.path,
                item_count=a.items,
                missing_count=a.missing,
            )
            for a in gone
        ],
        partial=[
            PruneScanAlbum(
                id=a.album_id,
                label=a.label,
                path=a.path,
                item_count=a.items,
                missing_count=a.missing,
            )
            for a in partial
        ],
    )
    return result.model_dump(mode="json")


def album_cover_query(
    backend: LibraryBackend, request: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    """The cover query of an album from the default templates, with its folder, label and
    art sha256 (COVER-PICKER-2, -14)."""
    album = _one_album(backend, request)
    try:
        query = album_query(backend, album)
    except QueryTemplateError as exc:
        raise RequestFailed("bad_query", str(exc)) from None
    sha = album.fields.get(ART_FIELD)
    return {
        "query": query.model_dump(mode="json"),
        "label": label(album, fill_missing_album_fields=True),
        "art_sha256": sha if isinstance(sha, str) else None,
    }

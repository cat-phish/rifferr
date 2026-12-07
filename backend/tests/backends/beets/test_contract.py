from __future__ import annotations

from typing import Any

import pytest

import rifferr.backends.beets as beets_backend
from rifferr.backends.base import LibraryBackend, QueryError
from rifferr.backends.beets import BeetsBackend
from rifferr.core.changeset import FieldChange, TargetRef
from rifferr.core.covers import ART_FIELD
from rifferr.core.selection import Selection
from tests.backends.beets.conftest import BeetsEnv, seed
from tests.backends.contract import BackendContract, changeset


class TestBeetsBackendContract(BackendContract):
    """BEETS-IMPORT-11: the shared contract suite (BACKEND-8) against real beets."""

    @pytest.fixture(autouse=True)
    def _env(self, beets_env: BeetsEnv) -> None:
        self.env = beets_env

    def make_backend(self, albums: list[dict[str, Any]]) -> LibraryBackend:
        backend = self.env.backend(art=True)
        seed(backend, albums)
        return backend

    def read_only(self, backend: LibraryBackend) -> LibraryBackend:
        return BeetsBackend(self.env.beetsdir.resolve(), read_only=True)

    def test_COVERS_SEARCH_18_art_is_set_kept_on_the_album_and_removed(
        self, backend: LibraryBackend
    ) -> None:
        """Seeded albums have no folders: beets refuses their art (test_art.py covers it)."""
        album = self.by_album(backend, "First EP")
        ref = TargetRef(scope="album", id=album.id)
        sha = self.store_image(backend, b"\xff\xd8\xff\xe0 contract image")
        problems = backend.check(changeset((ref, [FieldChange(field=ART_FIELD, new=sha)])))
        assert [p.message for p in problems] == ["the album's folder doesn't exist"]

    @pytest.mark.parametrize("cap", [10_000, 0], ids=["sql", "python"])
    def test_BACKEND_5_album_id_limits_in_sql_or_python_agree(
        self, backend: LibraryBackend, monkeypatch: pytest.MonkeyPatch, cap: int
    ) -> None:
        """Album id limits go into beets' SQL query; sets over the cap are filtered in Python.
        Either way the query's own sort word and value errors behave as without limits."""
        monkeypatch.setattr(beets_backend, "_MAX_SQL_IDS", cap)
        first, second = self.by_album(backend, "First EP"), self.by_album(backend, "Second (EP)")
        names = lambda sel: [a.fields["album"] for a in backend.query(sel)]  # noqa: E731
        assert names(Selection(album_ids=(first.id, second.id), query="year-")) == [
            "Second (EP)",
            "First EP",
        ]
        assert names(Selection(exclude_album_ids=(first.id,), query="year-")) == [
            "Long Player",
            "Second (EP)",
        ]
        (album,) = backend.query(Selection(scope="item", query="title:one", album_ids=(first.id,)))
        assert [i.fields["title"] for i in album.items] == [first.items[0].fields["title"]]
        with pytest.raises(QueryError):
            backend.query(Selection(album_ids=(first.id,), query="year:abc"))

    def test_BACKEND_10_literal_template_skips_the_library(
        self, backend: LibraryBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Text without ``$`` or ``%`` is what beets' template engine returns anyway."""
        ep = self.by_album(backend, "First EP")
        texts = ["standard", "a}b,c{d", "Café & Bar", ""]
        expected = [backend.evaluate("${album}" + t, ep).removeprefix("First EP") for t in texts]
        monkeypatch.setattr(BeetsBackend, "library", None)  # any library use would fail
        assert [backend.evaluate(t, ep) for t in texts] == expected


def test_COVERS_SEARCH_2_plain_fields_match_the_backend(beets_env: BeetsEnv) -> None:
    """A ``$field`` cover query term read from the snapshot equals beets' own result."""
    from rifferr.steps.covers_search import DEFAULT_QUERY, album_query

    backend = beets_env.backend()
    seed(backend, [{"albumartist": "A & B", "album": "X, Y", "year": 1999, "catalognum": "C-1",
                    "items": [{"title": "t", "track": 1}]}])  # fmt: skip
    (album,) = backend.query(Selection())
    fast = album_query(backend, album)
    by_backend = {
        name: backend.evaluate(template + "%if{,}", album)
        for name, template in DEFAULT_QUERY.items()
    }
    assert fast.artist == by_backend["artist"] == "A & B"
    assert fast.album == by_backend["album"]
    assert fast.year == 1999
    assert fast.catalognum == by_backend["catalognum"]


def test_BEETS_IMPORT_11_contract_runs_for_declared_capabilities(beets_env: BeetsEnv) -> None:
    """TestBeetsBackendContract above runs the shared suite; pin what it covers."""
    from rifferr.backends.base import BackendCapabilities

    backend = beets_env.backend()
    assert isinstance(backend, LibraryBackend)
    assert backend.capabilities == BackendCapabilities(
        import_=True,
        query=True,
        templates=True,
        apply=True,
        command_env=True,
        cli=True,
        import_decisions=True,
        files=True,
        remove=True,
        move=True,
        adopt=True,
    )
    assert beets_env.backend(art=True).capabilities.art
    assert issubclass(TestBeetsBackendContract, BackendContract)

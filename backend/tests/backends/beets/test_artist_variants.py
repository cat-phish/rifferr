"""F-ARTIST-VARIANTS on beets: config, cached index, the rf_artist_variant fact."""

from __future__ import annotations

from rifferr.backends.beets import artist_variants as variant_config
from rifferr.core.selection import Selection
from tests.backends.beets.conftest import BeetsEnv, seed

CONFIG = "rifferr:\n  artist_variants: artist-variants.yaml\n"
RULES = (
    'fields: [albumartist, artist]\nequivalent: [[" & ", " and "]]\n'
    "fuzzy: {threshold: 0.9}\nmemory: variants-memory.yaml\n"
)


def setup(env: BeetsEnv, *artists: str):
    (env.beetsdir / "artist-variants.yaml").write_text(RULES)
    backend = env.backend(CONFIG)
    seed(
        backend,
        [
            {"albumartist": a, "album": f"X{i}", "items": [{"title": "t", "track": 1, "artist": a}]}
            for i, a in enumerate(artists)
        ],
    )
    return backend, {a.fields["album"]: a for a in backend.query(Selection())}


def test_ARTIST_VARIANTS_8_fact_on_beets(beets_env: BeetsEnv) -> None:
    backend, albums = setup(
        beets_env, "Merle Haggard & The Strangers", "Merle Haggard and The Strangers", "Abba"
    )
    assert backend.album_facts(albums["X1"])["rf_artist_variant"] == 1
    assert backend.album_facts(albums["X2"])["rf_artist_variant"] == 0
    found = backend.album_variants(albums["X1"])
    assert found is not None
    assert [v.value for v in found.library["Merle Haggard and The Strangers"]] == [
        "Merle Haggard & The Strangers"
    ]


def test_ARTIST_VARIANTS_1_no_rules_no_fact(beets_env: BeetsEnv) -> None:
    backend = beets_env.backend("")
    seed(backend, [{"albumartist": "A", "album": "X", "items": [{"title": "t", "track": 1}]}])
    (album,) = backend.query(Selection())
    assert backend.album_variants(album) is None
    assert backend.album_facts(album)["rf_artist_variant"] == 0


def test_ARTIST_VARIANTS_9_index_reused_until_the_library_changes(beets_env: BeetsEnv) -> None:
    backend, albums = setup(beets_env, "Merle Haggard", "Abba")
    builds: list[int] = []
    variant_config.on_rebuilt.append(lambda n, _s: builds.append(n))
    try:
        backend.album_variants(albums["X0"])
        backend.album_variants(albums["X1"])
        assert len(builds) <= 1  # the first call may build; the second reuses
        seed(
            backend,
            [{"albumartist": "Merle Hagard", "album": "Y", "items": [{"title": "t", "track": 1}]}],
        )
        found = backend.album_variants(albums["X0"])
        assert found is not None
        assert [v.value for v in found.library["Merle Haggard"]] == ["Merle Hagard"]
    finally:
        variant_config.on_rebuilt.clear()


def test_ARTIST_VARIANTS_13_memory_file_round_trip(beets_env: BeetsEnv) -> None:
    backend, albums = setup(beets_env, "Merle Haggard", "Merle Hagard")
    path = beets_env.beetsdir / "variants-memory.yaml"
    path.write_text("# kept\npreferred: {}\n")
    lines = backend.edit_variant_memory(different=[("Merle Haggard", "Merle Hagard")])
    assert lines
    assert "# kept" in path.read_text()
    assert backend.album_facts(albums["X0"])["rf_artist_variant"] == 0
    backend.edit_variant_memory(different=[("merle hagard", "MERLE HAGGARD")], remove=True)
    assert backend.album_facts(albums["X0"])["rf_artist_variant"] == 1
    backend.edit_variant_memory(preferred={"merle haggard": "Merle Haggard"})
    assert backend.variant_memory().preferred == {"merle haggard": "Merle Haggard"}

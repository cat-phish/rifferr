"""F-ARTIST-VARIANTS ARTIST-VARIANTS-15: list and forget remembered variant decisions."""

from __future__ import annotations

import pytest

from rifferr.backends.fake import FakeBackend
from rifferr.core.artist_variants import VariantRules
from rifferr.worker.readonly import RequestFailed, variant_memory
from tests.api.test_review_queue import Api

URL = "/api/profiles/main/artist-variants/memory"


def test_ARTIST_VARIANTS_15_list_and_forget() -> None:
    backend = FakeBackend()
    backend.variant_rules = VariantRules()
    backend.edit_variant_memory(different=[("A", "B")], preferred={"x": "X"})
    listed = variant_memory(backend, "variants.memory", {})
    assert listed["different"] == [["A", "B"]]
    assert listed["preferred"] == {"x": "X"}
    out = variant_memory(backend, "variants.forget", {"payload": {"different": ["b", "a"]}})
    assert out["different"] == []
    out = variant_memory(backend, "variants.forget", {"payload": {"preferred": "x"}})
    assert out["preferred"] == {}
    with pytest.raises(RequestFailed):
        variant_memory(backend, "variants.forget", {"payload": {}})


async def test_ARTIST_VARIANTS_15_api(api: Api) -> None:
    r = await api.client.get(URL)
    assert r.status_code == 200, r.text
    assert r.json()["file"] is None  # no rules configured
    r = await api.client.request("DELETE", URL, json={"different": ["a"]})
    assert r.status_code == 400
    r = await api.client.request("DELETE", URL, json={"different": ["a", "b"], "preferred": "k"})
    assert r.status_code == 400
    r = await api.client.request("DELETE", URL, json={"preferred": "k"})
    assert r.status_code == 409, r.text

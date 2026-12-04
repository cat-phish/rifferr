"""C-ALBUM-FACTS ALBUM-FACTS-7a: list, add and remove known artist names through the
read-only worker."""

from __future__ import annotations

from tests.api.test_review_queue import Api

URL = "/api/profiles/main/artist-names"


async def test_ALBUM_FACTS_7a_list_add_remove(api: Api) -> None:
    r = await api.client.get(URL)
    assert r.status_code == 200, r.text
    assert r.json()["file"]
    r = await api.client.post(URL, json={"name": "AC/DC"})
    assert r.status_code == 200, r.text
    assert "AC/DC" in r.json()["names"]
    r = await api.client.request("DELETE", URL, json={"name": " ac/dc "})
    assert r.status_code == 200, r.text
    assert "AC/DC" not in r.json()["names"]
    assert "removed" in r.json()["message"]


async def test_ALBUM_FACTS_7a_blank_name_is_refused(api: Api) -> None:
    assert (await api.client.post(URL, json={"name": ""})).status_code == 400
    assert (await api.client.post(URL, json={"name": "   "})).status_code == 400

"""찜 API(/api/v1/kids/scraps). 메모리 SQLite, 가짜 데이터만."""

from uuid import uuid4

import pytest

from app.modules.kids.conftest import ISBN_A, ISBN_B, ISBN_MISSING, auth

pytestmark = pytest.mark.usefixtures("kids_cloudsql")

URL = "/api/v1/kids/scraps"


def test_add_list_remove(client, parent, yes24):
    assert client.put(f"{URL}/{ISBN_A}", headers=auth(parent)).status_code == 204
    assert client.put(f"{URL}/{ISBN_A}", headers=auth(parent)).status_code == 204  # 그대로
    assert client.put(f"{URL}/{ISBN_B}", headers=auth(parent)).status_code == 204

    body = client.get(URL, headers=auth(parent)).json()
    assert [i["book"]["isbn13"] for i in body["items"]] == [ISBN_B, ISBN_A]
    assert body["items"][1]["book"]["title"] == "가짜 그림책"
    assert body["nextCursor"] is None

    page = client.get(URL, params={"limit": 1}, headers=auth(parent)).json()
    rest = client.get(URL, params={"limit": 1, "cursor": page["nextCursor"]}, headers=auth(parent))
    assert [i["book"]["isbn13"] for i in rest.json()["items"]] == [ISBN_A]

    only = client.get(URL, params={"isbn13": ISBN_A}, headers=auth(parent)).json()["items"]
    assert len(only) == 1
    assert client.get(URL, headers=auth(uuid4())).json()["items"] == []

    assert client.delete(f"{URL}/{ISBN_A}", headers=auth(parent)).status_code == 204
    assert client.delete(f"{URL}/{ISBN_A}", headers=auth(parent)).status_code == 204
    assert client.get(URL, params={"isbn13": ISBN_A}, headers=auth(parent)).json()["items"] == []


def test_unknown_isbn_and_bad_path(client, parent, yes24):
    resp = client.put(f"{URL}/{ISBN_MISSING}", headers=auth(parent))
    assert resp.status_code == 404
    assert resp.json() == {"error": "book_not_found"}
    assert client.put(f"{URL}/12345", headers=auth(parent)).status_code == 400

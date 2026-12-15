"""서평 API(/api/v1/kids/books/{isbn13}/reviews). 메모리 SQLite, 가짜 데이터만."""

from uuid import uuid4

import pytest

from app.modules.kids.conftest import ISBN_A, ISBN_MISSING, auth

pytestmark = pytest.mark.usefixtures("kids_cloudsql")


def url(isbn13: str = ISBN_A) -> str:
    return f"/api/v1/kids/books/{isbn13}/reviews"


def test_public_reviews_with_stats(client, parent, yes24):
    other = uuid4()
    client.patch("/api/v1/me", json={"nickname": "책벌레"}, headers=auth(parent))
    mine = client.post(url(), json={"rating": 5, "reviewText": " 재밌어요 "}, headers=auth(parent))
    assert mine.status_code == 201, mine.text
    assert mine.json()["reviewText"] == "재밌어요"
    assert mine.json()["nickname"] == "책벌레"
    assert mine.json()["isMine"] is True
    assert (
        client.post(
            url(), json={"rating": 2, "reviewText": "글쎄요"}, headers=auth(other)
        ).status_code
        == 201
    )

    body = client.get(url(), headers=auth(other)).json()
    assert body["totalCount"] == 2
    assert body["averageRating"] == 3.5
    assert body["ratingCounts"] == [
        {"rating": 5, "count": 1},
        {"rating": 4, "count": 0},
        {"rating": 3, "count": 0},
        {"rating": 2, "count": 1},
        {"rating": 1, "count": 0},
    ]
    assert [(i["reviewText"], i["isMine"]) for i in body["items"]] == [
        ("글쎄요", True),
        ("재밌어요", False),
    ]
    assert body["items"][0]["nickname"] is None

    page = client.get(url(), params={"limit": 1}, headers=auth(parent)).json()
    rest = client.get(
        url(), params={"limit": 1, "cursor": page["nextCursor"]}, headers=auth(parent)
    )
    assert [i["reviewText"] for i in rest.json()["items"]] == ["재밌어요"]
    assert rest.json()["nextCursor"] is None


def test_one_review_per_book(client, parent, yes24):
    assert (
        client.post(url(), json={"rating": 4, "reviewText": "a"}, headers=auth(parent)).status_code
        == 201
    )
    again = client.post(url(), json={"rating": 4, "reviewText": "b"}, headers=auth(parent))
    assert again.status_code == 409
    assert again.json() == {"error": "already_reviewed"}


def test_unknown_book_has_no_reviews_and_does_not_call_yes24(client, parent, yes24):
    body = client.get(url(ISBN_MISSING), headers=auth(parent)).json()
    assert (body["totalCount"], body["averageRating"], body["items"]) == (0, None, [])
    assert yes24.lookups == []
    resp = client.post(
        url(ISBN_MISSING), json={"rating": 3, "reviewText": "x"}, headers=auth(parent)
    )
    assert resp.status_code == 404
    assert resp.json() == {"error": "book_not_found"}


@pytest.mark.parametrize(
    "payload",
    [
        {"rating": 3},
        {"reviewText": "x"},
        {"rating": 0, "reviewText": "x"},
        {"rating": 3.5, "reviewText": "x"},
        {"rating": 3, "reviewText": "  "},
        {"rating": 3, "reviewText": "가" * 1001},
    ],
)
def test_validation(client, parent, payload):
    assert client.post(url(), json=payload, headers=auth(parent)).status_code == 400

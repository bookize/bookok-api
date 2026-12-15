"""GET /api/v1/books · /rankings · /{isbn} (+ /api/books/*): 응답(camelCase), 400/404/503/429."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import SearchPage, Yes24Book
from app.main import app
from app.modules.common.books import router

client = TestClient(app)
ISBN = "9780000000001"


def yes24_book(**over) -> Yes24Book:
    base: dict[str, Any] = {
        "isbn13": ISBN,
        "title": "테스트 책",
        "author": "홍길동 저",
        "publisher": "출판사",
        "cover": "https://image.example/1/L",
        "link": "https://www.example/1",
        "publish_date": "20261021",
        "source_category": "국내도서-인문",
        "star_score": 9.0,
        "pages": 200,
        "intro": "소개",
        "toc": "1장",
    }
    base.update(over)
    return Yes24Book(**base)


@pytest.fixture
def upstream(monkeypatch):
    calls: dict[str, list] = {"search": [], "lookup": [], "ranking": []}

    async def search(q, page):
        calls["search"].append((q, page))
        return SearchPage(total_count=42, page=page, page_size=10, items=[yes24_book()])

    async def lookup(isbn13):
        calls["lookup"].append(isbn13)
        return yes24_book(isbn13=isbn13) if isbn13 == ISBN else None

    async def ranking(kind, category_id, page_size):
        calls["ranking"].append((kind, category_id, page_size))
        return [yes24_book()]

    monkeypatch.setattr(catalog, "search", search)
    monkeypatch.setattr(catalog, "lookup", lookup)
    monkeypatch.setattr(catalog, "list_ranking", ranking)
    return calls


def test_search_shape_is_camel_case(upstream) -> None:
    res = client.get("/api/v1/books", params={"q": " 소설 ", "page": 2})
    assert res.status_code == 200
    body = res.json()
    assert (body["totalResults"], body["page"], body["pageSize"]) == (42, 2, 10)
    assert body["items"][0] == {
        "isbn13": ISBN,
        "title": "테스트 책",
        "author": "홍길동",
        "publisher": "출판사",
        "coverUrl": "https://image.example/1/L",
        "pubDate": "2026-10-21",
        "categoryCode": "HUMANITIES",
        "sourceCategory": "국내도서-인문",
        "rating": 4.5,
        "pageCount": 200,
        "buyUrl": "https://www.example/1",
    }
    assert upstream["search"] == [("소설", 2)]  # 공백은 잘라서 넘긴다


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"q": "   "}, "q"),
        ({}, "q"),
        ({"q": "x" * 101}, "q"),
        ({"q": "소설", "page": 0}, "page"),
        ({"q": "소설", "page": 101}, "page"),
    ],
)
def test_search_validation_is_400(upstream, params, field) -> None:
    res = client.get("/api/v1/books", params=params)
    assert res.status_code == 400
    assert res.json() == {"error": "invalid_input", "field": field}
    assert upstream["search"] == []


def test_search_upstream_failure_is_503(monkeypatch) -> None:
    async def boom(q, page):
        raise UpstreamUnavailable("yes24", "HTTP 503")

    monkeypatch.setattr(catalog, "search", boom)
    res = client.get("/api/v1/books", params={"q": "소설"})
    assert res.status_code == 503
    assert res.json() == {"error": "upstream_unavailable"}


def test_rankings_default_is_bestseller_and_not_shadowed_by_isbn(upstream) -> None:
    res = client.get("/api/v1/books/rankings")
    assert res.status_code == 200
    assert len(res.json()["items"]) == 1
    assert upstream["lookup"] == []
    assert upstream["ranking"] == [("bestseller", "001001", 10)]


def test_rankings_new_and_invalid_kind(upstream) -> None:
    assert client.get("/api/v1/books/rankings", params={"kind": "new"}).status_code == 200
    assert upstream["ranking"][-1][0] == "new"
    res = client.get("/api/v1/books/rankings", params={"kind": "hot"})
    assert res.status_code == 400
    assert res.json()["field"] == "kind"


def test_detail_has_description_and_toc(upstream) -> None:
    res = client.get(f"/api/v1/books/{ISBN}")
    assert res.status_code == 200
    body = res.json()
    assert (body["description"], body["toc"]) == ("소개", "1장")
    assert body["isbn13"] == ISBN


def test_detail_isbn10_is_converted(upstream) -> None:
    client.get("/api/v1/books/8937460580")
    assert upstream["lookup"] == ["9788937460586"]


def test_detail_not_found_is_404(upstream) -> None:
    res = client.get("/api/v1/books/9780000000002")
    assert res.status_code == 404
    assert res.json() == {"error": "not_found"}


@pytest.mark.parametrize("isbn", ["123", "97800000000011", "abcdefghijklm", "978000000000X"])
def test_detail_invalid_isbn_is_400(upstream, isbn) -> None:
    res = client.get(f"/api/v1/books/{isbn}")
    assert res.status_code == 400
    assert res.json() == {"error": "invalid_input", "field": "isbn"}
    assert upstream["lookup"] == []


def test_rate_limit_per_minute(upstream) -> None:
    for _ in range(router.RATE_LIMIT_PER_MINUTE):
        assert client.get("/api/v1/books/rankings").status_code == 200
    res = client.get("/api/v1/books/rankings")
    assert res.status_code == 429
    assert res.json() == {"error": "rate_limited"}


def test_legacy_routes_return_deprecation_header_and_share_limiter(upstream) -> None:
    search_res = client.get("/api/books/search", params={"q": "불편한", "page": 1})
    assert search_res.status_code == 200
    assert search_res.headers["deprecation"] == "true"
    assert search_res.json()["items"][0]["isbn13"] == ISBN

    home_res = client.get("/api/books/home")
    assert home_res.status_code == 200
    assert home_res.headers["deprecation"] == "true"
    assert len(home_res.json()["items"]) == 1

    detail_res = client.get(f"/api/books/{ISBN}")
    assert detail_res.status_code == 200
    assert detail_res.headers["deprecation"] == "true"
    assert detail_res.json()["isbn13"] == ISBN

    # 이미 3건을 썼으므로 남은 한도를 v1로 소진하면 legacy도 429가 된다
    for _ in range(router.RATE_LIMIT_PER_MINUTE - 3):
        assert client.get("/api/v1/books/rankings").status_code == 200
    limited = client.get("/api/books/home")
    assert limited.status_code == 429
    assert limited.json() == {"error": "rate_limited"}

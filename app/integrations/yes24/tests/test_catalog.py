"""catalog: 검색·상세·베스트셀러·신간의 요청 형식, 필드 매핑, '없음'과 '장애'의 구분.

실제 응답은 커밋하지 않고, 2026-12-11 실측한 응답 모양을 따라 만든 합성 응답만 쓴다.
테스트는 실제 API를 부르지 않는다(한도가 계정 전체 공유).
"""

import asyncio

import httpx
import pytest

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import catalog, client
from app.integrations.yes24.client import RateLimiter

ISBN = "9780000000001"


def raw(**over) -> dict:
    base = {
        "isbn13": ISBN,
        "title": "테스트 책 - 부제",
        "author": "홍길동 저/김철수 역",
        "publisher": "테스트출판",
        "cover": "https://image.example/goods/1/L",
        "link": "https://www.example/product/goods/1",
        "addOnLink": "https://addon.example/1",
        "publishDate": "20261021",
        "goodsSortNm": "국내도서-소설/시/희곡",
        "starScore": 8.8,
        "pages": 376,
        "contentDetail": {"bookIntroduction": "소개", "bookSummary": "", "tableOfContents": "1장"},
    }
    base.update(over)
    return base


def ok(items: list[dict], total: int | None = None) -> httpx.Response:
    data = {"items": items, "currentPage": 1, "pageSize": 10, "totalCount": total or len(items)}
    return httpx.Response(200, json={"success": True, "message": "성공", "data": data})


def err(status: int, code: str, headers: dict | None = None) -> httpx.Response:
    body = {"success": False, "message": "x", "data": None, "errorCode": code}
    return httpx.Response(status, json=body, headers=headers)


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.setattr(settings, "yes24_key", "test-key")
    now = [0.0]

    async def fake_sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(client, "_sleep", fake_sleep)
    monkeypatch.setattr(
        client, "_limiter", RateLimiter(10_000, 1.0, clock=lambda: now[0], sleep=fake_sleep)
    )
    calls: list[httpx.Request] = []

    def install(handler):
        def wrapped(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            result = handler(request, len(calls))
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(client, "_transport", httpx.MockTransport(wrapped))
        return calls

    return install


# ---- 요청 형식 ----


def test_search_request_and_mapping(transport):
    calls = transport(lambda req, n: ok([raw()], total=161115))
    page = asyncio.run(catalog.search("소설", 2))
    req = calls[0]
    assert req.url.path == "/v1/goods/itemList"
    assert req.headers["x-api-key"] == "test-key"
    assert dict(req.url.params) == {
        "query": "소설",
        "page": "2",
        "pageSize": "10",
        "category": "BOOK",
        "detail": "Y",
    }
    assert (page.total_count, page.page, page.page_size) == (161115, 2, 10)
    book = page.items[0]
    assert book.isbn13 == ISBN
    assert book.link == "https://addon.example/1"  # 일반 링크가 아니라 애드온 링크
    assert book.source_category == "국내도서-소설/시/희곡"
    assert (book.star_score, book.pages, book.intro, book.toc) == (8.8, 376, "소개", "1장")


@pytest.mark.parametrize("addon", [None, "", "  "])
def test_falls_back_to_product_link_without_addon(transport, addon):
    transport(lambda req, n: ok([raw(addOnLink=addon)]))
    book = asyncio.run(catalog.lookup(ISBN))
    assert book is not None
    assert book.link == "https://www.example/product/goods/1"


@pytest.mark.parametrize(
    ("kind", "path"),
    [("bestseller", "/v1/category/bestseller"), ("new", "/v1/category/newproduct")],
)
def test_list_ranking_paths(transport, kind, path):
    calls = transport(lambda req, n: ok([raw()]))
    books = asyncio.run(catalog.list_ranking(kind, "001001", 10))
    assert calls[0].url.path == path
    assert dict(calls[0].url.params) == {
        "categoryId": "001001",
        "page": "1",
        "pageSize": "10",
        "detail": "Y",
    }
    assert [b.isbn13 for b in books] == [ISBN]


def test_lookup_request(transport):
    calls = transport(lambda req, n: ok([raw()]))
    book = asyncio.run(catalog.lookup(ISBN))
    assert calls[0].url.path == "/v1/goods/itemDetail"
    assert dict(calls[0].url.params) == {"searchType": "ISBN13", "query": ISBN, "detail": "Y"}
    assert book is not None
    assert book.isbn13 == ISBN


# ---- 항목 걸러내기 ----


def test_skips_items_without_isbn13(transport):
    transport(lambda req, n: ok([raw(isbn13=""), raw(isbn13="12345"), raw()]))
    page = asyncio.run(catalog.search("x", 1))
    assert [b.isbn13 for b in page.items] == [ISBN]


def test_optional_fields_default(transport):
    transport(lambda req, n: ok([raw(starScore=0, pages=None, contentDetail=None, author=None)]))
    book = asyncio.run(catalog.search("x", 1)).items[0]
    assert (book.pages, book.intro, book.toc, book.author) == (None, None, None, "")
    assert book.star_score == 0


# ---- 없음 vs 장애 ----


@pytest.mark.parametrize("status", [400, 404])
def test_not_found_is_empty(transport, status):
    transport(lambda req, n: err(status, "GOODS_002"))
    assert asyncio.run(catalog.lookup(ISBN)) is None
    assert asyncio.run(catalog.search("x", 1)).items == []


def test_empty_data_is_empty(transport):
    transport(lambda req, n: httpx.Response(200, json={"success": True, "data": None}))
    page = asyncio.run(catalog.search("x", 1))
    assert (page.items, page.total_count) == ([], 0)


def test_retries_5xx_once_then_succeeds(transport):
    calls = transport(lambda req, n: httpx.Response(503, text="x") if n == 1 else ok([raw()]))
    assert asyncio.run(catalog.lookup(ISBN)) is not None
    assert len(calls) == 2


def test_5xx_twice_is_upstream_unavailable(transport):
    calls = transport(lambda req, n: httpx.Response(503, text="x"))
    with pytest.raises(UpstreamUnavailable):
        asyncio.run(catalog.lookup(ISBN))
    assert len(calls) == 2


def test_timeout_is_upstream_unavailable(transport):
    transport(lambda req, n: httpx.ReadTimeout("slow"))
    with pytest.raises(UpstreamUnavailable):
        asyncio.run(catalog.search("x", 1))


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "AUTH_001"), (403, ""), (429, "RATE_002"), (400, "SEARCH_002"), (404, "SEARCH_002")],
)
def test_auth_and_daily_limit_stop_without_retry(transport, status, code):
    calls = transport(lambda req, n: err(status, code))
    with pytest.raises(UpstreamUnavailable):
        asyncio.run(catalog.lookup(ISBN))
    assert len(calls) == 1


def test_rate_limited_retries_after_wait(transport):
    calls = transport(
        lambda req, n: err(429, "RATE_001", {"retry-after": "1"}) if n == 1 else ok([raw()])
    )
    assert asyncio.run(catalog.lookup(ISBN)) is not None
    assert len(calls) == 2


def test_rate_limit_wait_too_long_gives_up(transport):
    calls = transport(lambda req, n: err(429, "RATE_001", {"retry-after": "60"}))
    with pytest.raises(UpstreamUnavailable):
        asyncio.run(catalog.lookup(ISBN))
    assert len(calls) == 1


def test_missing_key_is_upstream_unavailable(monkeypatch):
    monkeypatch.setattr(settings, "yes24_key", None)
    with pytest.raises(UpstreamUnavailable):
        asyncio.run(catalog.search("x", 1))

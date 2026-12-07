"""fetch_books()·filter_pages(): 후보 → Book 매핑, 일부·전부 실패, 분량 경계값.

실제 예스24를 부르지 않는다(한도가 계정 전체 공유). 응답은 합성 데이터와 MockTransport.
"""

import asyncio

import httpx
import pytest

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import client
from app.integrations.yes24.client import RateLimiter

from .. import books
from ..schemas import Book, Candidate


def cand(i: int, loans: int = 100) -> Candidate:
    return Candidate(
        isbn13=f"97800000000{i:02d}", title=f"후보{i}", authors="저자", loan_count=loans, ranking=i
    )


def yes24_item(isbn: str, **over) -> dict:
    raw = {
        "isbn13": isbn,
        "title": f"책-{isbn[-2:]}",
        "author": "홍길동 저",
        "publisher": "출판사",
        "pages": 300,
        "cover": f"https://image.example/{isbn}/L",
        "link": f"https://www.example/goods/{isbn}",
        "addOnLink": "https://addon.example",
        "contentDetail": {"bookIntroduction": "<b>소개</b>", "tableOfContents": "1장"},
    }
    raw.update(over)
    return raw


def ok(isbn: str, **over) -> httpx.Response:
    return httpx.Response(
        200, json={"success": True, "data": {"items": [yes24_item(isbn, **over)]}}
    )


def err(status: int, code: str) -> httpx.Response:
    return httpx.Response(
        status, json={"success": False, "data": None, "errorCode": code, "message": "x"}
    )


@pytest.fixture
def transport(monkeypatch):
    """handler(isbn) → Response. 대기·제한기는 실제로 기다리지 않는다."""
    monkeypatch.setattr(settings, "yes24_key", "test-key")

    now = [0.0]  # 가짜 시계: 대기하면 시간이 흐른다(429로 막힌 제한기가 실제로 기다리지 않게)

    async def fake_sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(client, "_sleep", fake_sleep)
    monkeypatch.setattr(
        client, "_limiter", RateLimiter(10_000, 1.0, clock=lambda: now[0], sleep=fake_sleep)
    )
    calls: list[str] = []

    def install(handler):
        def wrapped(request: httpx.Request) -> httpx.Response:
            isbn = request.url.params["query"]
            calls.append(isbn)
            return handler(isbn)

        monkeypatch.setattr(client, "_transport", httpx.MockTransport(wrapped))
        return calls

    return install


def fetch(cands):
    return asyncio.run(books.fetch_books(cands))


# ---- fetch_books ----


def test_maps_candidates_to_books_in_candidate_order(transport):
    cands = [cand(3, loans=30), cand(1, loans=10), cand(2, loans=20)]
    transport(lambda isbn: ok(isbn))
    got = fetch(cands)
    assert [b.isbn13 for b in got] == [c.isbn13 for c in cands]
    first = got[0]
    assert first.title == "책-03"
    assert first.author == "홍길동 저"
    assert first.publisher == "출판사"
    assert first.cover_url == f"https://image.example/{cands[0].isbn13}/L"
    assert first.buy_url == f"https://www.example/goods/{cands[0].isbn13}"  # addOnLink 아님
    assert first.intro == "<b>소개</b>"  # 원문 그대로
    assert first.toc == "1장"
    assert first.pages == 300
    assert [b.loan_count for b in got] == [30, 10, 20]  # 후보에서 이어받음


def test_missing_pages_and_content_detail_become_none(transport):
    transport(lambda isbn: ok(isbn, pages=None, contentDetail=None))
    [book] = fetch([cand(1)])
    assert (book.pages, book.intro, book.toc) == (None, None, None)


def test_some_not_found_are_dropped_and_rest_returned(transport):
    cands = [cand(1), cand(2), cand(3)]
    bad = cands[1].isbn13
    transport(lambda isbn: err(404, "GOODS_002") if isbn == bad else ok(isbn))
    got = fetch(cands)
    assert [b.isbn13 for b in got] == [cands[0].isbn13, cands[2].isbn13]


def test_all_not_found_raises_upstream_unavailable(transport):
    transport(lambda isbn: err(404, "GOODS_002"))
    with pytest.raises(UpstreamUnavailable) as exc_info:
        fetch([cand(1), cand(2)])
    assert exc_info.value.source == "yes24"


def test_all_failing_after_retry_raises(transport):
    transport(lambda isbn: httpx.Response(502, text="bad gateway"))
    with pytest.raises(UpstreamUnavailable):
        fetch([cand(1), cand(2)])


def test_rate_001_is_retried_per_book(transport):
    seen: set[str] = set()

    def handler(isbn: str):
        if isbn not in seen:
            seen.add(isbn)
            return httpx.Response(
                429, json={"success": False, "errorCode": "RATE_001"}, headers={"Retry-After": "1"}
            )
        return ok(isbn)

    transport(handler)
    assert len(fetch([cand(1), cand(2)])) == 2


@pytest.mark.parametrize(("status", "code"), [(429, "RATE_002"), (401, "AUTH_002")])
def test_fatal_error_for_any_book_aborts_everything(transport, status, code):
    cands = [cand(i) for i in range(1, 6)]
    fatal = cands[2].isbn13
    transport(lambda isbn: err(status, code) if isbn == fatal else ok(isbn))
    with pytest.raises(UpstreamUnavailable) as exc_info:
        fetch(cands)
    assert exc_info.value.source == "yes24"


def test_response_isbn_mismatch_is_skipped(transport):
    """예스24가 다른 ISBN의 상품(세트·개정판)을 돌려주면 그 책은 제외한다."""
    cands = [cand(1), cand(2), cand(3)]
    wrong = cands[1].isbn13
    other = cands[0].isbn13  # 1번 책과 같은 ISBN을 돌려준다 → 그대로 두면 Book이 중복된다
    transport(
        lambda isbn: ok(other, link="https://www.example/other") if isbn == wrong else ok(isbn)
    )
    got = fetch(cands)
    assert [b.isbn13 for b in got] == [cands[0].isbn13, cands[2].isbn13]
    assert len({b.isbn13 for b in got}) == len(got)  # 저장 단계의 (request_id, isbn) 유니크 보호


def test_all_isbn_mismatch_raises(transport):
    transport(lambda isbn: ok("9789999999999"))
    with pytest.raises(UpstreamUnavailable):
        fetch([cand(1), cand(2)])


def test_duplicate_candidate_isbn_is_fetched_once(transport):
    c = cand(1)
    calls = transport(lambda isbn: ok(isbn))
    got = fetch([c, c, cand(2)])
    assert [b.isbn13 for b in got] == [c.isbn13, cand(2).isbn13]
    assert sorted(calls) == sorted([c.isbn13, cand(2).isbn13])


def test_empty_candidates_returns_empty_without_calling(transport, monkeypatch):
    calls = transport(lambda isbn: ok(isbn))
    monkeypatch.setattr(settings, "yes24_key", None)  # 키가 없어도 호출하지 않으니 통과
    assert fetch([]) == []
    assert calls == []


def test_missing_key_raises(monkeypatch):
    monkeypatch.setattr(settings, "yes24_key", None)
    with pytest.raises(UpstreamUnavailable):
        fetch([cand(1)])


# ---- filter_pages ----


def book(pages: int | None) -> Book:
    return Book(
        isbn13=f"978{pages if pages is not None else 'none'}",
        title="t",
        author="a",
        publisher="p",
        cover_url="c",
        buy_url="b",
        pages=pages,
        loan_count=1,
    )


@pytest.mark.parametrize(
    ("page_range", "pages", "kept"),
    [
        ("0-200", 1, True),
        ("0-200", 200, True),  # 경계 포함
        ("0-200", 201, False),
        ("201-350", 200, False),
        ("201-350", 201, True),  # 경계 포함
        ("201-350", 350, True),  # 경계 포함
        ("201-350", 351, False),
        ("351+", 350, False),
        ("351+", 351, True),  # 경계 포함
        ("351+", 2000, True),
        ("any", 1, True),
        ("any", 5000, True),
    ],
)
def test_page_boundaries(page_range, pages, kept):
    result = books.filter_pages([book(pages)], page_range)
    assert (len(result) == 1) is kept


@pytest.mark.parametrize(
    ("page_range", "kept"),
    [("0-200", False), ("201-350", False), ("351+", False), ("any", True)],
)
def test_unknown_pages_kept_only_for_any(page_range, kept):
    result = books.filter_pages([book(None)], page_range)
    assert (len(result) == 1) is kept


def test_filter_keeps_order_and_does_not_mutate_input():
    src = [book(300), book(100), book(250), book(None)]
    got = books.filter_pages(src, "201-350")
    assert [b.pages for b in got] == [300, 250]
    assert len(src) == 4


def test_unknown_page_range_raises():
    with pytest.raises(ValueError, match="unknown page_range"):
        books.filter_pages([book(100)], "0-100")

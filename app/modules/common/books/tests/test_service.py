"""변환 규칙(Hono `books.test.ts` 이전)과 캐시."""

import asyncio
from typing import Any

import pytest

from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import SearchPage, Yes24Book
from app.modules.common.books import service


def book(**over) -> Yes24Book:
    base: dict[str, Any] = {
        "isbn13": "9780000000001",
        "title": "테스트 책 - 부제",
        "author": "홍길동 지음 / 김철수 옮김",
        "publisher": "출판사",
        "cover": "https://image.example/1/L",
        "link": "https://www.example/1",
        "publish_date": "20261021",
        "source_category": "국내도서-소설/시/희곡",
        "star_score": 8.8,
        "pages": 376,
        "intro": "소개",
        "toc": "1장",
    }
    base.update(over)
    return Yes24Book(**base)


def test_summary_fields() -> None:
    s = service.to_summary(book())
    assert s.title == "테스트 책"  # 부제 제거
    assert s.author == "홍길동"
    assert s.pub_date == "2026-10-21"
    assert s.category_code == "NOVEL"
    assert s.source_category == "국내도서-소설/시/희곡"
    assert s.rating == 4.5
    assert s.page_count == 376
    assert s.buy_url == "https://www.example/1"


def test_detail_has_description_and_toc() -> None:
    d = service.to_detail(book(intro=None, toc="목차"))
    assert (d.description, d.toc) == ("", "목차")


@pytest.mark.parametrize(
    ("score", "rating"),
    [(None, None), (0, None), (0.2, 0.5), (1, 0.5), (5, 2.5), (8.8, 4.5), (9.5, 5.0), (10, 5.0)],
)
def test_rating(score, rating) -> None:
    assert service.to_rating(score) == rating


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("홍길동 지음 / 김철수 옮김", "홍길동"),
        ("무라카미 하루키 저/홍은주 역", "무라카미 하루키"),
        ("이원표 글", "이원표"),
        ("글 이름 글그림", "글 이름"),
        ("김영하(소설가) 저", "김영하"),
        ("홍길동, 김철수", "홍길동"),
        ("", "저자 미상"),
    ],
)
def test_clean_author(raw, expected) -> None:
    assert service.clean_author(raw) == expected


def test_isbn10_to_13() -> None:
    assert service.isbn10_to_13("8937460580") == "9788937460586"
    assert service.isbn10_to_13("0306406152") == "9780306406157"


def test_pub_date_other_formats_pass_through() -> None:
    assert service.to_summary(book(publish_date="2026-10")).pub_date == "2026-10"
    assert service.to_summary(book(publish_date="")).pub_date == ""


def test_empty_title_falls_back() -> None:
    assert service.to_summary(book(title="")).title == "제목 없음"


def test_search_is_cached(monkeypatch) -> None:
    calls = []

    async def fake_search(q, page):
        calls.append((q, page))
        return SearchPage(total_count=1, page=page, page_size=10, items=[book()])

    monkeypatch.setattr(catalog, "search", fake_search)
    first = asyncio.run(service.search("소설", 1))
    second = asyncio.run(service.search("소설", 1))
    asyncio.run(service.search("소설", 2))
    assert first == second
    assert calls == [("소설", 1), ("소설", 2)]


def test_search_failure_is_not_cached(monkeypatch) -> None:
    attempts = []

    async def flaky_search(q, page):
        attempts.append((q, page))
        if len(attempts) == 1:
            raise UpstreamUnavailable("yes24", "SEARCH_002")
        return SearchPage(total_count=1, page=page, page_size=10, items=[book()])

    monkeypatch.setattr(catalog, "search", flaky_search)
    with pytest.raises(UpstreamUnavailable):
        asyncio.run(service.search("소설", 1))
    result = asyncio.run(service.search("소설", 1))
    assert len(result.items) == 1
    assert attempts == [("소설", 1), ("소설", 1)]


def test_failure_is_not_cached(monkeypatch) -> None:
    attempts = []

    async def flaky(isbn13):
        attempts.append(isbn13)
        if len(attempts) == 1:
            raise UpstreamUnavailable("yes24")
        return book()

    monkeypatch.setattr(catalog, "lookup", flaky)
    with pytest.raises(UpstreamUnavailable):
        asyncio.run(service.get_detail("9780000000001"))
    assert asyncio.run(service.get_detail("9780000000001")) is not None


def test_detail_converts_isbn10_and_caches_by_isbn13(monkeypatch) -> None:
    calls = []

    async def fake_lookup(isbn13):
        calls.append(isbn13)
        return book(isbn13=isbn13)

    monkeypatch.setattr(catalog, "lookup", fake_lookup)
    asyncio.run(service.get_detail("8937460580"))
    asyncio.run(service.get_detail("9788937460586"))
    assert calls == ["9788937460586"]


def test_detail_not_found_is_none_and_not_cached(monkeypatch) -> None:
    calls = []

    async def fake_lookup(isbn13):
        calls.append(isbn13)

    monkeypatch.setattr(catalog, "lookup", fake_lookup)
    assert asyncio.run(service.get_detail("9780000000001")) is None
    assert asyncio.run(service.get_detail("9780000000001")) is None
    assert len(calls) == 2

"""기록 응답의 책 정보 채우기(#56 결정): 서버가 예스24에서 채우고, 실패하면 책 정보만 비운다.

DB 없이 RecordRow를 직접 만든다. 예스24는 catalog.lookup 대역을 쓴다(실제 호출 없음).
"""

import asyncio
from collections.abc import Iterable
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.modules.bookok.records import service
from app.modules.bookok.records.repository import ManualBookRow, RecordRow

CREATED = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def isbn(n: int) -> str:
    return f"979114169{n:04d}"


def row(
    isbn13: str | None = None,
    *,
    title: str | None = None,
    authors: list[str] | None = None,
    book_category: str = "ETC",
    category_override: str | None = None,
) -> RecordRow:
    return RecordRow(
        id=uuid4(),
        read_date=date(2026, 12, 1),
        rating=4.5,
        review="좋았다",
        category_override=category_override,
        created_at=CREATED,
        book_id=uuid4(),
        isbn13=isbn13,
        title=title,
        authors=authors,
        book_category=book_category,
    )


def yes24_book(isbn13: str, **over: Any) -> Yes24Book:
    book = Yes24Book(
        isbn13=isbn13,
        title="예스24 제목 - 부제",
        author="홍길동 지음 / 김철수 옮김",
        publisher="북콕출판",
        cover="https://example.com/cover.jpg",
        link="https://www.yes24.com/goods/1",
        pages=320,
    )
    return book.model_copy(update=over)


@pytest.fixture
def yes24(monkeypatch):
    """catalog.lookup 대역. books에 넣은 ISBN만 찾고, failing에 든 ISBN은 장애를 낸다."""
    catalog.clear_cache()
    state = SimpleNamespace(calls=[], books={}, failing=set())

    async def lookup(isbn13: str) -> Yes24Book | None:
        state.calls.append(isbn13)
        await asyncio.sleep(0)  # 네트워크처럼 양보한다(같은 책을 동시에 조회하면 캐시가 비어 있다)
        if isbn13 in state.failing:
            raise UpstreamUnavailable("yes24", "test")
        return state.books.get(isbn13)

    monkeypatch.setattr(catalog, "lookup", lookup)
    yield state
    catalog.clear_cache()


def add_books(state, isbns: Iterable[str], **over) -> None:
    for i in isbns:
        state.books[i] = yes24_book(i, **over)


def items(rows):
    return asyncio.run(service.to_items(rows))


# ---- 채우기 ----


def test_isbn_book_is_filled_from_yes24_with_cleaned_title_and_author(yes24) -> None:
    add_books(yes24, [isbn(1)])
    (item,) = items([row(isbn(1), book_category="NOVEL", category_override="HISTORY")])

    assert item.book.model_dump() == {
        "id": item.book.id,
        "isbn13": isbn(1),
        "title": "예스24 제목",
        "authors": ["홍길동"],
        "publisher": "북콕출판",
        "cover_url": "https://example.com/cover.jpg",
        "page_count": 320,
        "buy_url": "https://www.yes24.com/goods/1",
    }
    # 기록 자체의 값은 그대로이고, 카테고리는 직접 지정이 우선한다
    assert (item.rating, item.review, item.category, item.category_override) == (
        4.5,
        "좋았다",
        "HISTORY",
        "HISTORY",
    )


def test_missing_optional_yes24_fields_become_null_and_unknown_author_is_empty(yes24) -> None:
    add_books(yes24, [isbn(1)], author="", publisher="", cover="", link="", pages=None)
    (item,) = items([row(isbn(1))])
    assert item.book.authors == []
    assert (item.book.publisher, item.book.cover_url, item.book.buy_url) == (None, None, None)
    assert item.book.page_count is None


def test_manual_book_uses_stored_values_without_calling_yes24(yes24) -> None:
    (item,) = items([row(None, title="우리 동네 그림책", authors=["홍길동"])])
    assert (item.book.isbn13, item.book.title, item.book.authors) == (
        None,
        "우리 동네 그림책",
        ["홍길동"],
    )
    assert (item.book.publisher, item.book.cover_url, item.book.page_count) == (None, None, None)
    assert yes24.calls == []

    (no_authors,) = items([row(None, title="저자 모름", authors=None)])
    assert no_authors.book.authors == []


# ---- 조회 실패: 기록은 그대로, 책 정보만 비움 ----


@pytest.mark.parametrize("cause", ["failure", "not-found"])
def test_unavailable_book_info_is_empty_but_the_record_is_kept(yes24, cause) -> None:
    if cause == "failure":
        yes24.failing.add(isbn(1))
    manual = row(None, title="직접 입력", authors=["저자"])
    broken = row(isbn(1), book_category="NOVEL")

    manual_item, broken_item = items([manual, broken])

    assert manual_item.book.title == "직접 입력"  # 직접 입력 도서는 영향이 없다
    assert broken_item.id == broken.id
    assert (broken_item.rating, broken_item.review, broken_item.category) == (
        4.5,
        "좋았다",
        "NOVEL",
    )
    assert broken_item.book.isbn13 == isbn(1)  # ISBN이 남아 앱이 다시 조회할 수 있다
    assert broken_item.book.title is None
    assert broken_item.book.authors == []
    assert broken_item.book.cover_url is None


def test_failure_does_not_raise_and_is_not_cached(yes24) -> None:
    yes24.failing.add(isbn(1))
    add_books(yes24, [isbn(1)])
    assert items([row(isbn(1))])[0].book.title is None

    yes24.failing.clear()  # 복구되면 다음 요청에서 채워진다
    assert items([row(isbn(1))])[0].book.title == "예스24 제목"


# ---- 호출 수 ----


def test_same_isbn_in_one_page_is_looked_up_once(yes24) -> None:
    add_books(yes24, [isbn(1)])
    result = items([row(isbn(1)), row(isbn(1)), row(isbn(1))])  # 같은 책 재독
    assert yes24.calls == [isbn(1)]
    assert [i.book.title for i in result] == ["예스24 제목"] * 3


def test_cached_books_are_not_looked_up_again(yes24) -> None:
    add_books(yes24, [isbn(1)])
    items([row(isbn(1))])
    items([row(isbn(1))])
    assert yes24.calls == [isbn(1)]


def test_all_books_are_looked_up_in_batches_when_healthy(yes24) -> None:
    isbns = [isbn(i) for i in range(25)]
    add_books(yes24, isbns)
    result = items([row(i) for i in isbns])
    assert sorted(yes24.calls) == sorted(isbns)
    assert all(i.book.title == "예스24 제목" for i in result)


def test_outage_stops_remaining_lookups_after_the_first_batch(yes24) -> None:
    """예스24가 죽었을 때 건당 약 6초씩 몇십 건을 기다리지 않는다."""
    isbns = [isbn(i) for i in range(25)]
    yes24.failing.update(isbns)
    result = items([row(i) for i in isbns])
    assert len(yes24.calls) == service._LOOKUP_BATCH  # 첫 묶음만 시도
    assert all(i.book.title is None for i in result)


def test_partial_failure_keeps_successes_in_the_same_batch(yes24) -> None:
    isbns = [isbn(i) for i in range(3)]
    add_books(yes24, isbns)
    yes24.failing.add(isbn(1))
    titles = [i.book.title for i in items([row(i) for i in isbns])]
    assert titles == ["예스24 제목", None, "예스24 제목"]


# ---- 응답 모양 ----


def test_item_json_shape_is_camel_case(yes24) -> None:
    add_books(yes24, [isbn(1)])
    (item,) = items([row(isbn(1), book_category="NOVEL")])
    data = item.model_dump(by_alias=True, mode="json")
    assert set(data) == {
        "id",
        "readDate",
        "rating",
        "review",
        "category",
        "categoryOverride",
        "createdAt",
        "book",
    }
    assert (data["readDate"], data["categoryOverride"]) == ("2026-12-01", None)
    assert data["createdAt"].startswith("2026-12-01T09:00:00")
    assert set(data["book"]) == {
        "id",
        "isbn13",
        "title",
        "authors",
        "publisher",
        "coverUrl",
        "pageCount",
        "buyUrl",
    }


def test_to_item_returns_a_single_item(yes24) -> None:
    add_books(yes24, [isbn(1)])
    assert asyncio.run(service.to_item(row(isbn(1)))).book.title == "예스24 제목"


def test_manual_book_response() -> None:
    book_id: UUID = uuid4()
    res = service.manual_book_response(ManualBookRow(book_id, "그림책", None, "CHILD_YA"))
    assert res.model_dump(by_alias=True, mode="json") == {
        "id": str(book_id),
        "title": "그림책",
        "authors": [],
        "category": "CHILD_YA",
    }

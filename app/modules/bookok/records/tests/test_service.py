"""독서 기록 서비스·저장 계층(#56 결정): 예스24 확인 시점, 직접 입력 도서 연결, 회원 격리.

메모리 SQLite로 돌려 savepoint·키셋 페이지네이션을 확인한다. RLS와 DB 제약은 실제 Postgres가
필요해 tests/postgres에서 따로 본다. 예스24는 catalog.lookup을 바꿔 끼운다(실제 호출 없음).
"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update

from app.core.books import Book
from app.core.errors import InvalidField, UpstreamUnavailable
from app.core.users import User
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.modules.bookok.models import ReadingRecord
from app.modules.bookok.records import service
from app.modules.bookok.records.cursor import InvalidCursor
from app.modules.bookok.records.errors import BookNotFound, DuplicateRecord, RecordNotFound
from app.modules.bookok.records.schemas import (
    CreateManualBookRequest,
    CreateRecordRequest,
    ListRecordsQuery,
    UpdateRecordRequest,
)

ISBN = "9791141691370"
OTHER_ISBN = "9791141691387"
NOVEL = "국내도서>소설/시/희곡>한국소설"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


async def _add(maker, *rows) -> None:
    async with maker() as session, session.begin():
        session.add_all(rows)


async def _scalar(maker, stmt) -> Any:
    async with maker() as session:
        return (await session.execute(stmt)).scalar_one()


@pytest.fixture
def world(memory_db):
    a, b = User(id=uuid4(), auth_provider="google"), User(id=uuid4(), auth_provider="google")
    run(_add(memory_db, a, b))
    return SimpleNamespace(maker=memory_db, a=a.id, b=b.id)


@pytest.fixture
def yes24(monkeypatch):
    """catalog.lookup 대역. books에 넣은 ISBN만 찾고, down이 켜지면 장애를 낸다."""
    catalog.clear_cache()
    state = SimpleNamespace(calls=[], books={}, down=False)

    async def lookup(isbn13: str) -> Yes24Book | None:
        state.calls.append(isbn13)
        if state.down:
            raise UpstreamUnavailable("yes24", "test")
        return state.books.get(isbn13)

    monkeypatch.setattr(catalog, "lookup", lookup)
    state.books[ISBN] = Yes24Book(isbn13=ISBN, title="예스24 제목", source_category=NOVEL)
    yield state
    catalog.clear_cache()


def record(book: dict[str, Any], day: str = "2026-01-10", **extra: Any) -> CreateRecordRequest:
    return CreateRecordRequest.model_validate({**book, "readDate": day, "rating": 4, **extra})


def isbn(value: str = ISBN) -> dict[str, Any]:
    return {"isbn13": value}


def manual_book(user_id: UUID, title: str = "우리 동네 그림책", **extra: Any) -> UUID:
    req = CreateManualBookRequest.model_validate({"title": title, **extra})
    return run(service.create_manual_book(user_id, req)).id


def count_books(maker) -> int:
    return run(_scalar(maker, select(func.count()).select_from(Book)))


# ---- ISBN으로 기록: 없는 ISBN만 예스24에 확인한다 ----


def test_new_isbn_is_checked_on_yes24_and_only_isbn_and_category_are_stored(world, yes24):
    row = run(service.create_record(world.a, record(isbn())))

    assert yes24.calls == [ISBN]
    assert (row.isbn13, row.book_category, row.category) == (ISBN, "NOVEL", "NOVEL")
    assert row.title is None  # 예스24 제목은 저장하지 않는다
    stored = run(_scalar(world.maker, select(Book).where(Book.id == row.book_id)))
    assert (stored.title, stored.authors, stored.created_by) == (None, None, None)


def test_known_isbn_skips_yes24_and_is_shared_between_members(world, yes24):
    first = run(service.create_record(world.a, record(isbn())))
    yes24.down = True  # 이미 있는 ISBN은 예스24 장애와 관계없다
    second = run(service.create_record(world.b, record(isbn())))

    assert yes24.calls == [ISBN]  # 두 번째는 조회하지 않았다
    assert second.book_id == first.book_id
    assert count_books(world.maker) == 1


def test_new_isbn_while_yes24_is_down_fails_without_storing_a_book(world, yes24):
    yes24.down = True
    with pytest.raises(UpstreamUnavailable):
        run(service.create_record(world.a, record(isbn())))
    assert count_books(world.maker) == 0


@pytest.mark.parametrize("found", [None, "other"], ids=["not-found", "different-isbn"])
def test_isbn_missing_on_yes24_is_not_found_and_stores_nothing(world, yes24, found):
    yes24.books.clear()
    if found:  # 예스24가 다른 책을 돌려주는 경우도 없는 것으로 본다
        yes24.books[ISBN] = Yes24Book(isbn13=OTHER_ISBN, title="다른 책")
    with pytest.raises(BookNotFound):
        run(service.create_record(world.a, record(isbn())))
    assert count_books(world.maker) == 0


def test_unmappable_yes24_category_falls_back_to_etc(world, yes24):
    yes24.books[ISBN] = Yes24Book(isbn13=ISBN, title="x", source_category="")
    assert run(service.create_record(world.a, record(isbn()))).book_category == "ETC"


# ---- 중복 ----


def test_same_book_same_day_conflicts_but_reread_and_other_member_do_not(world, yes24):
    run(service.create_record(world.a, record(isbn())))
    with pytest.raises(DuplicateRecord):
        run(service.create_record(world.a, record(isbn())))
    run(service.create_record(world.a, record(isbn(), day="2026-01-11")))  # 재독
    run(service.create_record(world.b, record(isbn())))  # 다른 회원
    # 충돌한 시도가 같은 트랜잭션을 깨뜨리지 않는다: 기록은 정확히 3건
    assert run(_scalar(world.maker, select(func.count()).select_from(ReadingRecord))) == 3


# ---- 직접 입력 도서와 bookId ----


def test_manual_book_belongs_to_creator_and_can_be_recorded_by_book_id(world, yes24):
    book_id = manual_book(world.a, authors=["홍길동"], category="CHILD_YA")
    stored = run(_scalar(world.maker, select(Book).where(Book.id == book_id)))
    assert (stored.isbn13, stored.created_by) == (None, world.a)
    assert (stored.title, stored.authors, stored.category_code) == (
        "우리 동네 그림책",
        ["홍길동"],
        "CHILD_YA",
    )

    row = run(service.create_record(world.a, record({"bookId": str(book_id)})))
    assert (row.book_id, row.isbn13, row.title, row.authors) == (
        book_id,
        None,
        "우리 동네 그림책",
        ["홍길동"],
    )
    assert yes24.calls == []  # 직접 입력 도서는 예스24와 관계없다
    run(service.create_record(world.a, record({"bookId": str(book_id)}, day="2026-02-01")))  # 재독


def test_book_id_of_other_members_manual_book_or_unknown_id_is_invalid(world, yes24):
    book_id = manual_book(world.a)
    for bad in (book_id, uuid4()):
        with pytest.raises(InvalidField) as exc:
            run(service.create_record(world.b, record({"bookId": str(bad)})))
        assert exc.value.field == "bookId"  # 남의 도서와 없는 도서를 구분하지 않는다
    assert run(_scalar(world.maker, select(func.count()).select_from(ReadingRecord))) == 0


def test_book_id_of_shared_isbn_book_is_allowed(world, yes24):
    isbn_book = run(service.create_record(world.a, record(isbn()))).book_id
    row = run(service.create_record(world.b, record({"bookId": str(isbn_book)})))
    assert row.isbn13 == ISBN


def test_manual_book_defaults(world):
    book_id = manual_book(world.a)
    stored = run(_scalar(world.maker, select(Book).where(Book.id == book_id)))
    assert (stored.authors, stored.category_code) == (None, "ETC")


# ---- 조회·수정·삭제는 내 기록만 ----


def test_get_update_delete_are_limited_to_own_records(world, yes24):
    mine = run(service.create_record(world.a, record(isbn()))).id

    assert run(service.get_record(world.a, mine)).id == mine
    patch = UpdateRecordRequest.model_validate({"rating": 5})
    for action in (
        service.get_record(world.b, mine),
        service.update_record(world.b, mine, patch),
        service.delete_record(world.b, mine),
        service.get_record(world.a, uuid4()),
    ):
        with pytest.raises(RecordNotFound):
            run(action)
    # 남의 시도는 아무것도 바꾸지 못했다
    assert run(service.get_record(world.a, mine)).rating == 4

    run(service.delete_record(world.a, mine))
    with pytest.raises(RecordNotFound):
        run(service.get_record(world.a, mine))


def test_update_changes_only_sent_fields_and_can_clear_review_and_override(world, yes24):
    created = run(
        service.create_record(world.a, record(isbn(), review="좋았다", categoryOverride="HISTORY"))
    )
    assert (created.review, created.category) == ("좋았다", "HISTORY")

    changed = run(
        service.update_record(
            world.a, created.id, UpdateRecordRequest.model_validate({"rating": 2.5})
        )
    )
    assert (changed.rating, changed.review, changed.category_override) == (2.5, "좋았다", "HISTORY")

    cleared = run(
        service.update_record(
            world.a,
            created.id,
            UpdateRecordRequest.model_validate({"review": None, "categoryOverride": None}),
        )
    )
    assert (cleared.review, cleared.category_override) == (None, None)
    assert cleared.category == "NOVEL"  # 직접 지정을 지우면 책의 카테고리로 돌아간다


def test_update_refreshes_updated_at(world, yes24):
    created = run(service.create_record(world.a, record(isbn())))

    async def age() -> None:
        async with world.maker() as session, session.begin():
            await session.execute(
                update(ReadingRecord).values(updated_at=datetime(2000, 1, 1, tzinfo=UTC))
            )

    run(age())
    run(
        service.update_record(
            world.a, created.id, UpdateRecordRequest.model_validate({"rating": 5})
        )
    )
    updated_at = run(_scalar(world.maker, select(ReadingRecord.updated_at)))
    assert updated_at.year > 2000


def test_moving_a_record_onto_the_same_book_and_day_conflicts(world, yes24):
    run(service.create_record(world.a, record(isbn(), day="2026-01-10")))
    other = run(service.create_record(world.a, record(isbn(), day="2026-01-11")))

    move = UpdateRecordRequest.model_validate({"readDate": "2026-01-10"})
    with pytest.raises(DuplicateRecord):
        run(service.update_record(world.a, other.id, move))
    assert run(service.get_record(world.a, other.id)).read_date.isoformat() == "2026-01-11"

    free = UpdateRecordRequest.model_validate({"readDate": "2026-01-12"})
    assert run(service.update_record(world.a, other.id, free)).read_date.isoformat() == "2026-01-12"


# ---- 목록 ----


@pytest.fixture
def library(world, yes24):
    """내 기록 5건(같은 날 2건 포함)과 다른 회원의 기록 1건."""
    book_x, book_y = manual_book(world.a, "책 X"), manual_book(world.a, "책 Y", category="SCIENCE")
    plan = [
        ("2026-03-05", book_x, {}),
        ("2026-03-05", book_y, {}),  # 같은 날: id로 순서를 가른다
        ("2026-03-20", book_x, {"categoryOverride": "HISTORY"}),
        ("2026-04-01", book_y, {}),
        ("2025-12-31", book_x, {}),
    ]
    for day, book, extra in plan:
        run(service.create_record(world.a, record({"bookId": str(book)}, day=day, **extra)))
    run(service.create_record(world.b, record(isbn(), day="2026-03-05")))
    return world


def listing(world, user: UUID | None = None, **query: Any):
    return run(service.list_records(user or world.a, ListRecordsQuery.model_validate(query)))


def test_list_is_newest_first_and_only_mine(library):
    page = listing(library)
    assert [r.read_date.isoformat() for r in page.items] == [
        "2026-04-01",
        "2026-03-20",
        "2026-03-05",
        "2026-03-05",
        "2025-12-31",
    ]
    assert page.next_cursor is None
    assert len(listing(library, user=library.b).items) == 1


def test_pagination_walks_every_record_once_in_order(library):
    seen, cursor = [], None
    for _ in range(10):  # 무한 루프 방지
        page = listing(library, limit=2, **({"cursor": cursor} if cursor else {}))
        seen += [r.id for r in page.items]
        assert len(page.items) <= 2
        cursor = page.next_cursor
        if cursor is None:
            break
    assert seen == [r.id for r in listing(library).items]
    assert len(set(seen)) == 5


def test_list_filters_by_period(library):
    assert len(listing(library, year=2026).items) == 4
    assert len(listing(library, year=2025).items) == 1
    assert len(listing(library, year=2026, month=3).items) == 3
    assert len(listing(library, year=2025, month=12).items) == 1
    assert listing(library, year=2024).items == []


def test_category_filter_prefers_the_records_own_override(library):
    assert len(listing(library, category="HISTORY").items) == 1  # 직접 지정한 기록
    # 책 X는 ETC지만 그중 한 건은 HISTORY로 지정했다: ETC는 책 X의 나머지 2건
    assert len(listing(library, category="ETC").items) == 2
    assert len(listing(library, category="SCIENCE").items) == 2  # 책 Y의 2건


def test_invalid_cursor_is_rejected(library):
    with pytest.raises(InvalidCursor):
        listing(library, cursor="not-a-cursor")


# ---- 옛 앱(Hono) 테스트에서 옮긴 경계 케이스 ----


def test_next_cursor_is_absent_when_exactly_limit_records_remain(library):
    """정확히 limit개가 남았으면 다음 페이지가 없다. 하나라도 더 있으면 있다."""
    assert listing(library, limit=5).next_cursor is None
    assert len(listing(library, limit=5).items) == 5
    assert listing(library, limit=4).next_cursor is not None


def test_pagination_takes_ceil_of_count_over_limit_pages(library):
    pages, cursor = 0, None
    while True:
        page = listing(library, limit=2, **({"cursor": cursor} if cursor else {}))
        pages += 1
        cursor = page.next_cursor
        if cursor is None or pages >= 10:
            break
    assert pages == 3  # 5건을 2건씩: 2 + 2 + 1


def test_period_and_category_filters_combine(library):
    """연·월·카테고리 조합. 정확한 날짜 목록으로 본다(직접 지정한 카테고리가 우선)."""

    def days(**query: Any) -> list[str]:
        return [r.read_date.isoformat() for r in listing(library, **query).items]

    # library: 3/5 책X(ETC), 3/5 책Y(SCIENCE), 3/20 책X(HISTORY로 직접 지정), 4/1 책Y,
    # 2025-12-31 책X
    assert days(year=2026, category="SCIENCE") == ["2026-04-01", "2026-03-05"]
    assert days(year=2026, month=3, category="ETC") == ["2026-03-05"]  # 3/20은 HISTORY로 빠진다
    assert days(year=2025, category="ETC") == ["2025-12-31"]
    assert days(year=2026, month=3, category="HISTORY") == ["2026-03-20"]
    assert days(year=2025, category="SCIENCE") == []

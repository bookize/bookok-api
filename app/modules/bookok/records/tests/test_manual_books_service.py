"""직접 입력 도서 목록·수정·삭제 서비스·저장 계층(#72 결정).

최신순 최대 100권, 이미 기록에 쓰인 도서도 수정 가능(기록에 바로 반영), 기록·찜이 쓰는 도서는 삭제
거부, 남의 도서와 ISBN 도서는 건드리지 않는다. 메모리 SQLite로 돌린다. SQLite에는 RLS와 컬럼 권한이
없어 이 테스트에서는 저장 계층의 `created_by` 조건이 유일한 방어선이다. DB가 같은 규칙을 다시
막는지, 외래 키 오류는 실제 Postgres가 필요해 tests/postgres에서 본다.
"""

import asyncio
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.core.books import Book, BookScrap
from app.core.users import User
from app.modules.bookok.models import ReadingRecord
from app.modules.bookok.records import service
from app.modules.bookok.records.errors import BookInUse, ManualBookNotFound
from app.modules.bookok.records.schemas import CreateRecordRequest, UpdateManualBookRequest

ISBN = "9791141691370"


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


def manual(world, owner: UUID, title: str, minute: int = 0, **extra: Any) -> UUID:
    """직접 입력 도서를 넣는다. SQLite의 기본 시각은 초 단위라 순서를 `minute`으로 명시한다."""
    book = Book(
        title=title,
        created_by=owner,
        created_at=datetime(2026, 12, 1, 9, minute, tzinfo=UTC),
        **extra,
    )
    run(_add(world.maker, book))
    return book.id


def isbn_book(world, category: str = "NOVEL") -> UUID:
    book = Book(isbn13=ISBN, category_code=category)
    run(_add(world.maker, book))
    return book.id


def read(world, owner: UUID, book_id: UUID, day: date = date(2026, 1, 10)) -> UUID:
    record = ReadingRecord(user_id=owner, book_id=book_id, read_date=day, rating=4)
    run(_add(world.maker, record))
    return record.id


def update(**body: Any) -> UpdateManualBookRequest:
    return UpdateManualBookRequest.model_validate(body)


def stored(world, book_id: UUID) -> tuple[str | None, list[str] | None, str]:
    async def fetch():
        async with world.maker() as session:
            row = (
                await session.execute(
                    select(Book.title, Book.authors, Book.category_code).where(Book.id == book_id)
                )
            ).one()
            return row.title, row.authors, row.category_code

    return run(fetch())


def exists(world, book_id: UUID) -> bool:
    return (
        run(_scalar(world.maker, select(func.count()).select_from(Book).where(Book.id == book_id)))
        == 1
    )


# ---- 목록 ----


def test_list_is_empty_without_books(world) -> None:
    assert run(service.list_manual_books(world.a)) == []


def test_list_is_newest_first_and_only_mine(world) -> None:
    oldest = manual(world, world.a, "첫 번째", minute=1)
    newest = manual(world, world.a, "세 번째", minute=3)
    middle = manual(world, world.a, "두 번째", minute=2)
    manual(world, world.b, "남의 도서", minute=9)
    isbn_book(world)  # ISBN 도서(주인 없음)는 내 목록이 아니다

    rows = run(service.list_manual_books(world.a))
    assert [r.id for r in rows] == [newest, middle, oldest]
    assert [r.title for r in rows] == ["세 번째", "두 번째", "첫 번째"]
    assert [r.id for r in run(service.list_manual_books(world.b))] != [r.id for r in rows]


def test_list_carries_authors_and_category(world) -> None:
    manual(world, world.a, "그림책", authors=["홍길동", "김철수"], category_code="ART")
    manual(world, world.a, "저자 없는 책", minute=1)
    by_title = {r.title: r for r in run(service.list_manual_books(world.a))}
    assert (by_title["그림책"].authors, by_title["그림책"].category_code) == (
        ["홍길동", "김철수"],
        "ART",
    )
    assert by_title["저자 없는 책"].authors is None


def test_same_title_is_listed_as_separate_books(world) -> None:
    first = manual(world, world.a, "같은 제목", minute=1)
    second = manual(world, world.a, "같은 제목", minute=2)
    assert [r.id for r in run(service.list_manual_books(world.a))] == [second, first]


def test_list_is_capped_at_the_newest_books(world, monkeypatch) -> None:
    monkeypatch.setattr(service, "MANUAL_BOOK_LIST_MAX", 2)
    manual(world, world.a, "가장 오래됨", minute=1)
    mid = manual(world, world.a, "중간", minute=2)
    newest = manual(world, world.a, "가장 최근", minute=3)
    assert [r.id for r in run(service.list_manual_books(world.a))] == [newest, mid]


# ---- 수정 ----


def test_update_changes_only_sent_fields(world) -> None:
    book = manual(world, world.a, "옛 제목", authors=["홍길동"], category_code="ART")
    row = run(service.update_manual_book(world.a, book, update(title="새 제목")))
    assert (row.title, row.authors, row.category_code) == ("새 제목", ["홍길동"], "ART")
    assert stored(world, book) == ("새 제목", ["홍길동"], "ART")


def test_update_can_change_everything_and_clear_authors(world) -> None:
    book = manual(world, world.a, "옛 제목", authors=["홍길동"])
    row = run(
        service.update_manual_book(
            world.a, book, update(title="새 제목", authors=["가", "나"], category="HISTORY")
        )
    )
    assert (row.title, row.authors, row.category_code) == ("새 제목", ["가", "나"], "HISTORY")

    cleared = run(service.update_manual_book(world.a, book, update(authors=None)))
    assert cleared.authors is None
    assert stored(world, book)[1] is None


def test_update_of_someone_elses_book_is_not_found_and_changes_nothing(world) -> None:
    book = manual(world, world.a, "내 도서")
    with pytest.raises(ManualBookNotFound):
        run(service.update_manual_book(world.b, book, update(title="가로채기")))
    assert stored(world, book)[0] == "내 도서"


def test_update_never_touches_a_shared_isbn_book(world) -> None:
    book = isbn_book(world, "NOVEL")
    with pytest.raises(ManualBookNotFound):
        run(service.update_manual_book(world.a, book, update(category="ART")))
    assert stored(world, book) == (None, None, "NOVEL")  # 모든 회원이 공유하는 도서다


def test_update_of_unknown_book_is_not_found(world) -> None:
    with pytest.raises(ManualBookNotFound):
        run(service.update_manual_book(world.a, uuid4(), update(title="x")))


def test_update_is_reflected_in_the_record_of_a_used_book(world) -> None:
    book = manual(world, world.a, "옛 제목", category_code="NOVEL")
    record_id = read(world, world.a, book)

    run(service.update_manual_book(world.a, book, update(title="새 제목", category="SCIENCE")))

    row = run(service.get_record(world.a, record_id))
    assert (row.title, row.category) == ("새 제목", "SCIENCE")


# ---- 삭제 ----


def test_delete_removes_an_unused_book(world) -> None:
    book = manual(world, world.a, "지울 도서")
    keep = manual(world, world.a, "남길 도서", minute=1)
    run(service.delete_manual_book(world.a, book))
    assert not exists(world, book)
    assert exists(world, keep)
    with pytest.raises(ManualBookNotFound):  # 이미 지웠다
        run(service.delete_manual_book(world.a, book))


def test_delete_of_a_book_used_by_a_record_is_refused(world) -> None:
    book = manual(world, world.a, "기록이 있는 도서")
    record_id = read(world, world.a, book)
    with pytest.raises(BookInUse):
        run(service.delete_manual_book(world.a, book))
    assert exists(world, book)

    # 기록을 지운 뒤에는 지울 수 있다
    run(service.delete_record(world.a, record_id))
    run(service.delete_manual_book(world.a, book))
    assert not exists(world, book)


def test_delete_of_a_book_used_by_a_scrap_is_refused(world) -> None:
    book = manual(world, world.a, "찜한 도서")
    run(_add(world.maker, BookScrap(user_id=world.a, book_id=book)))
    with pytest.raises(BookInUse):
        run(service.delete_manual_book(world.a, book))
    assert exists(world, book)


def test_delete_of_someone_elses_book_is_not_found_even_if_it_is_in_use(world) -> None:
    """남의 도서는 쓰는 중인지(409)도 알려 주지 않는다. 없는 것과 같게 404다."""
    book = manual(world, world.a, "내 도서")
    read(world, world.a, book)
    with pytest.raises(ManualBookNotFound):
        run(service.delete_manual_book(world.b, book))
    assert exists(world, book)


def test_delete_never_touches_a_shared_isbn_book(world) -> None:
    book = isbn_book(world)
    with pytest.raises(ManualBookNotFound):
        run(service.delete_manual_book(world.a, book))
    assert exists(world, book)


def test_a_record_can_still_be_made_with_an_updated_book(world) -> None:
    """수정한 도서로 계속 기록할 수 있다(같은 id)."""
    book = manual(world, world.a, "옛 제목")
    run(service.update_manual_book(world.a, book, update(title="새 제목")))
    req = CreateRecordRequest.model_validate(
        {"bookId": str(book), "readDate": "2026-01-10", "rating": 4}
    )
    assert run(service.create_record(world.a, req)).title == "새 제목"

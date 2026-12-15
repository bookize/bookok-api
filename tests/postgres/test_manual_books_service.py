"""직접 입력 도서 목록·수정·삭제 서비스를 실제 Postgres(api_core 역할, RLS)로 확인한다(#72).

메모리 SQLite 테스트(app/modules/bookok/records/tests/test_manual_books_service.py)가
보지 못하는 것: RLS와 컬럼 권한 아래의 수정·삭제, 최신순(`now()`는 트랜잭션마다 다르다), 확인과 삭제
사이에 다른 요청이 기록을 만든 경쟁에서 외래 키 오류가 `BookInUse`로 바뀌는 경로. 테스트 데이터는
가짜 uuid·ISBN만 쓴다.
"""

import asyncio
import secrets
from collections.abc import Awaitable
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.modules.bookok.records import repository, service
from app.modules.bookok.records.errors import BookInUse, ManualBookNotFound
from app.modules.bookok.records.schemas import (
    CreateManualBookRequest,
    CreateRecordRequest,
    UpdateManualBookRequest,
)

pytestmark = [pytest.mark.postgres, pytest.mark.usefixtures("app_db")]


def run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(coro)  # ty: ignore[invalid-argument-type]


async def _owner(engine: AsyncEngine, sql: str, **params: Any) -> Any:
    async with engine.begin() as conn:
        result = await conn.execute(text(sql), params)
        return result.scalar_one_or_none()


@pytest.fixture
def members(owner_engine: AsyncEngine) -> tuple[UUID, UUID]:
    a, b = uuid4(), uuid4()
    for user_id in (a, b):
        run(
            _owner(
                owner_engine,
                "INSERT INTO users (id, auth_provider) VALUES (:id, 'google') RETURNING 1",
                id=user_id,
            )
        )
    return a, b


def manual(user_id: UUID, title: str, **body: Any) -> UUID:
    req = CreateManualBookRequest.model_validate({"title": title, **body})
    return run(service.create_manual_book(user_id, req)).id


def update(**body: Any) -> UpdateManualBookRequest:
    return UpdateManualBookRequest.model_validate(body)


def read(user_id: UUID, book_id: UUID) -> UUID:
    req = CreateRecordRequest.model_validate(
        {"bookId": str(book_id), "readDate": "2026-01-10", "rating": 4}
    )
    return run(service.create_record(user_id, req)).id


def stored_title(engine: AsyncEngine, book_id: UUID) -> str | None:
    return run(_owner(engine, "SELECT title FROM books WHERE id = :id", id=book_id))


def book_exists(engine: AsyncEngine, book_id: UUID) -> bool:
    return run(_owner(engine, "SELECT count(*) FROM books WHERE id = :id", id=book_id)) == 1


def test_list_update_and_delete_by_the_owner(members, owner_engine):
    a, _ = members
    first = manual(a, "첫 번째", authors=["홍길동"])
    second = manual(a, "두 번째")
    third = manual(a, "세 번째", category="ART")

    rows = run(service.list_manual_books(a))
    assert [r.id for r in rows] == [third, second, first]  # 최신순
    assert rows[0].category_code == "ART"
    assert rows[2].authors == ["홍길동"]

    changed = run(service.update_manual_book(a, first, update(title="고친 제목", authors=None)))
    assert (changed.title, changed.authors) == ("고친 제목", None)
    assert stored_title(owner_engine, first) == "고친 제목"

    run(service.delete_manual_book(a, second))
    assert [r.id for r in run(service.list_manual_books(a))] == [third, first]
    assert not book_exists(owner_engine, second)


def test_other_members_cannot_see_change_or_delete_my_books(members, owner_engine):
    a, b = members
    book = manual(a, "내 도서")
    assert run(service.list_manual_books(b)) == []
    with pytest.raises(ManualBookNotFound):
        run(service.update_manual_book(b, book, update(title="가로채기")))
    with pytest.raises(ManualBookNotFound):
        run(service.delete_manual_book(b, book))
    assert stored_title(owner_engine, book) == "내 도서"


def test_isbn_books_are_never_changed_or_deleted(members, owner_engine):
    a, _ = members
    isbn_id = uuid4()
    run(
        _owner(
            owner_engine,
            "INSERT INTO books (id, isbn13) VALUES (:id, :isbn) RETURNING 1",
            id=isbn_id,
            isbn=f"979{secrets.randbelow(10**10):010d}",
        )
    )
    assert run(service.list_manual_books(a)) == []  # 내 직접 입력 도서가 아니다
    with pytest.raises(ManualBookNotFound):
        run(service.update_manual_book(a, isbn_id, update(category="ART")))
    with pytest.raises(ManualBookNotFound):
        run(service.delete_manual_book(a, isbn_id))
    assert book_exists(owner_engine, isbn_id)


def test_update_is_reflected_in_the_record_of_a_used_book(members):
    a, _ = members
    book = manual(a, "옛 제목")
    record_id = read(a, book)
    run(service.update_manual_book(a, book, update(title="새 제목", category="SCIENCE")))
    row = run(service.get_record(a, record_id))
    assert (row.title, row.category) == ("새 제목", "SCIENCE")


def test_a_used_book_is_refused_until_its_record_is_deleted(members, owner_engine):
    a, _ = members
    book = manual(a, "기록이 있는 도서")
    record_id = read(a, book)
    with pytest.raises(BookInUse):
        run(service.delete_manual_book(a, book))
    assert book_exists(owner_engine, book)

    run(service.delete_record(a, record_id))
    run(service.delete_manual_book(a, book))
    assert not book_exists(owner_engine, book)


def test_foreign_key_error_in_a_race_becomes_book_in_use(members, owner_engine, monkeypatch):
    """확인(쓰는 중이 아님)과 삭제 사이에 다른 요청이 기록을 만든 경우를 흉내 낸다.

    미리 하는 확인이 놓쳐도 외래 키(NO ACTION)가 막고, 그 오류가 500이 아니라 BookInUse(409)여야
    한다.
    """
    a, _ = members
    book = manual(a, "경쟁 중인 도서")
    read(a, book)

    async def not_in_use(*_: Any, **__: Any) -> bool:
        return False

    monkeypatch.setattr(repository, "manual_book_in_use", not_in_use)
    with pytest.raises(BookInUse):
        run(service.delete_manual_book(a, book))
    assert book_exists(owner_engine, book)
    assert [r.id for r in run(service.list_manual_books(a))] == [book]  # 그 뒤에도 정상 동작


def test_a_book_used_by_a_kids_record_is_refused(members, owner_engine):
    """키즈 기록은 api_core가 읽지 못해 미리 확인하지 못한다. 외래 키(NO ACTION)가 막는다."""
    a, _ = members
    book = manual(a, "키즈 기록이 있는 도서")
    run(
        _owner(
            owner_engine,
            "WITH c AS (INSERT INTO kids.children (parent_id) VALUES (:a) RETURNING id)"
            " INSERT INTO kids.read_books (user_id, child_id, book_id)"
            " SELECT :a, c.id, :book FROM c RETURNING 1",
            a=a,
            book=book,
        )
    )
    with pytest.raises(BookInUse):
        run(service.delete_manual_book(a, book))
    assert book_exists(owner_engine, book)

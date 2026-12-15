"""자녀 독서 기록 저장(`kids.read_books`).

모든 쿼리에 회원 조건(`user_id`)과 자녀 조건을 넣는다. RLS(0009, 자녀·직접 입력 도서 소유 검사
포함)는 두 번째 방어선이다. 책은 `books`의 ISBN·카테고리·직접 입력 도서 필드만 읽는다.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.books import Book
from app.modules.kids.models import ReadBook


class DuplicateRecord(Exception):
    """이 자녀가 이 책을 이미 기록했다. 409 duplicate_record."""


@dataclass(frozen=True)
class ReadBookRow:
    id: UUID
    read_date: datetime
    rating: int | None
    difficulty_rating: str | None
    reading_time_minutes: int | None
    observation_data: Any
    book_id: UUID | None
    isbn13: str | None
    title: str | None
    authors: list[str] | None
    category_code: str | None


_SELECT = (
    select(
        ReadBook.id,
        ReadBook.read_date,
        ReadBook.rating,
        ReadBook.difficulty_rating,
        ReadBook.reading_time_minutes,
        ReadBook.observation_data,
        ReadBook.book_id,
        Book.isbn13,
        Book.title,
        Book.authors,
        Book.category_code,
    )
    .select_from(ReadBook)
    .outerjoin(Book, Book.id == ReadBook.book_id)
)


def _row(r: Any) -> ReadBookRow:
    return ReadBookRow(**r._mapping)


async def add(session: AsyncSession, user_id: UUID, child_id: int, **values: Any) -> UUID:
    """기록을 넣고 id를 돌려준다. 같은 자녀·같은 책이면 DuplicateRecord."""
    record = ReadBook(user_id=user_id, child_id=child_id, **values)
    try:
        async with session.begin_nested():
            session.add(record)
            await session.flush()
    except IntegrityError as exc:
        book_id = values.get("book_id")
        if book_id is not None and await _has_book(session, user_id, child_id, book_id):
            raise DuplicateRecord from exc
        raise
    return record.id


async def _has_book(session: AsyncSession, user_id: UUID, child_id: int, book_id: UUID) -> bool:
    stmt = select(ReadBook.id).where(
        ReadBook.user_id == user_id, ReadBook.child_id == child_id, ReadBook.book_id == book_id
    )
    return (await session.execute(stmt.limit(1))).first() is not None


async def get(session: AsyncSession, user_id: UUID, record_id: UUID) -> ReadBookRow | None:
    stmt = _SELECT.where(ReadBook.id == record_id, ReadBook.user_id == user_id)
    row = (await session.execute(stmt)).first()
    return _row(row) if row is not None else None


async def has_challenge_since(
    session: AsyncSession, user_id: UUID, child_id: int, since: datetime
) -> bool:
    """`since` 이후에 챌린지(책 없는 기록)가 있는가."""
    stmt = select(ReadBook.id).where(
        ReadBook.user_id == user_id,
        ReadBook.child_id == child_id,
        ReadBook.book_id.is_(None),
        ReadBook.read_date >= since,
    )
    return (await session.execute(stmt.limit(1))).first() is not None


async def list_page(
    session: AsyncSession,
    user_id: UUID,
    child_id: int,
    *,
    isbn13: str | None,
    limit: int,
    after: tuple[datetime, UUID] | None,
) -> tuple[list[ReadBookRow], bool]:
    """(읽은 시각, id) 내림차순 키셋 페이지네이션. (이번 페이지, 다음이 있는가)."""
    stmt = _SELECT.where(ReadBook.user_id == user_id, ReadBook.child_id == child_id)
    if isbn13 is not None:
        stmt = stmt.where(Book.isbn13 == isbn13)
    if after is not None:
        stmt = stmt.where(tuple_(ReadBook.read_date, ReadBook.id) < tuple_(*after))
    stmt = stmt.order_by(ReadBook.read_date.desc(), ReadBook.id.desc()).limit(limit + 1)
    rows = [_row(r) for r in await session.execute(stmt)]
    return rows[:limit], len(rows) > limit


async def dates_and_categories(
    session: AsyncSession, user_id: UUID, child_id: int
) -> list[tuple[datetime, str | None]]:
    """요약 계산용 (읽은 시각, 책 카테고리). 챌린지는 카테고리가 None이다."""
    stmt = (
        select(ReadBook.read_date, Book.category_code)
        .select_from(ReadBook)
        .outerjoin(Book, Book.id == ReadBook.book_id)
        .where(ReadBook.user_id == user_id, ReadBook.child_id == child_id)
    )
    return [(r.read_date, r.category_code) for r in await session.execute(stmt)]

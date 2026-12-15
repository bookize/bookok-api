"""찜 저장(`public.book_scraps`, `api_kids`는 SELECT·INSERT·DELETE만, RLS 0005).

모든 쿼리에 회원 조건을 넣는다. 책은 `books`의 ISBN·카테고리·직접 입력 도서 필드만 읽는다.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.books import Book, BookScrap


@dataclass(frozen=True)
class ScrapRow:
    created_at: datetime
    book_id: UUID
    isbn13: str | None
    title: str | None
    authors: list[str] | None
    category_code: str


_SELECT = (
    select(
        BookScrap.created_at,
        BookScrap.book_id,
        Book.isbn13,
        Book.title,
        Book.authors,
        Book.category_code,
    )
    .select_from(BookScrap)
    .join(Book, Book.id == BookScrap.book_id)
)


def _row(r: Any) -> ScrapRow:
    return ScrapRow(**r._mapping)


async def list_page(
    session: AsyncSession,
    user_id: UUID,
    *,
    isbn13: str | None,
    limit: int,
    after: tuple[datetime, UUID] | None,
) -> tuple[list[ScrapRow], bool]:
    """(찜한 시각, 도서 id) 내림차순 키셋 페이지네이션."""
    stmt = _SELECT.where(BookScrap.user_id == user_id)
    if isbn13 is not None:
        stmt = stmt.where(Book.isbn13 == isbn13)
    if after is not None:
        stmt = stmt.where(tuple_(BookScrap.created_at, BookScrap.book_id) < tuple_(*after))
    stmt = stmt.order_by(BookScrap.created_at.desc(), BookScrap.book_id.desc()).limit(limit + 1)
    rows = [_row(r) for r in await session.execute(stmt)]
    return rows[:limit], len(rows) > limit


async def add(session: AsyncSession, user_id: UUID, book_id: UUID) -> None:
    """찜한다. 이미 찜했으면 그대로 둔다(찜한 시각도 바꾸지 않는다)."""
    exists = select(BookScrap.book_id).where(
        BookScrap.user_id == user_id, BookScrap.book_id == book_id
    )
    if (await session.execute(exists)).first() is not None:
        return
    try:
        async with session.begin_nested():
            session.add(BookScrap(user_id=user_id, book_id=book_id, created_at=datetime.now(UTC)))
            await session.flush()
    except IntegrityError:
        # 같은 책을 동시에 찜했다. 먼저 들어간 쪽이 남는다
        if (await session.execute(exists)).first() is None:
            raise


async def remove_isbn(session: AsyncSession, user_id: UUID, isbn13: str) -> None:
    book_ids = select(Book.id).where(Book.isbn13 == isbn13).scalar_subquery()
    await session.execute(
        delete(BookScrap).where(BookScrap.user_id == user_id, BookScrap.book_id == book_ids)
    )

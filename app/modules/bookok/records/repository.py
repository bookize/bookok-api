"""독서 기록과 직접 입력 도서 저장.

모든 쿼리에 회원 조건(`user_id`)을 직접 넣는다. RLS(마이그레이션 0007)는 두 번째 방어선이다
(docs/design.md '본인 데이터'). 책 정보는 `books`의 ISBN·카테고리·직접 입력 도서 필드만 읽고,
제목·표지 같은 예스24 정보는 여기 없다(응답에 채우는 일은 service·router의 몫).
중복·경쟁은 savepoint로 감싸 실패해도 같은 트랜잭션에서 계속 쓸 수 있게 한다.
회원 id와 기록 내용은 로그에 남기지 않는다.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.books import Book, BookScrap
from app.modules.bookok.models import ReadingRecord

from .errors import BookInUse, DuplicateRecord


@dataclass(frozen=True)
class RecordRow:
    """기록 한 건과 책의 저장된 정보. 제목은 직접 입력 도서만 있다(ISBN 도서는 저장하지 않는다)."""

    id: UUID
    read_date: date
    rating: float
    review: str | None
    category_override: str | None
    created_at: datetime
    book_id: UUID
    isbn13: str | None
    title: str | None
    authors: list[str] | None
    book_category: str

    @property
    def category(self) -> str:
        """이 기록의 카테고리. 직접 지정한 값이 책의 기본값보다 우선한다."""
        return self.category_override or self.book_category


@dataclass(frozen=True)
class ManualBookRow:
    id: UUID
    title: str
    authors: list[str] | None
    category_code: str


_RECORD_SELECT = (
    select(
        ReadingRecord.id,
        ReadingRecord.read_date,
        ReadingRecord.rating,
        ReadingRecord.review,
        ReadingRecord.category_override,
        ReadingRecord.created_at,
        Book.id.label("book_id"),
        Book.isbn13,
        Book.title,
        Book.authors,
        Book.category_code.label("book_category"),
    )
    .select_from(ReadingRecord)
    .join(Book, Book.id == ReadingRecord.book_id)
)


def _row(r: Any) -> RecordRow:
    return RecordRow(**r._mapping)


# ---- 도서 ----


async def find_isbn_book(session: AsyncSession, isbn13: str) -> UUID | None:
    """ISBN 도서는 모든 회원이 공유한다."""
    stmt = select(Book.id).where(Book.isbn13 == isbn13)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_or_add_isbn_book(session: AsyncSession, isbn13: str, category_code: str) -> UUID:
    """ISBN과 카테고리만 저장한다. 이미 있으면 그 도서의 id."""
    if (found := await find_isbn_book(session, isbn13)) is not None:
        return found
    book = Book(isbn13=isbn13, category_code=category_code)
    try:
        async with session.begin_nested():
            session.add(book)
            await session.flush()
    except IntegrityError:
        # 처음 기록하는 같은 ISBN이 동시에 들어왔다. 먼저 만든 쪽의 도서를 쓴다
        if (found := await find_isbn_book(session, isbn13)) is None:
            raise
        return found
    return book.id


async def add_manual_book(
    session: AsyncSession,
    user_id: UUID,
    title: str,
    authors: list[str] | None,
    category_code: str,
) -> ManualBookRow:
    """직접 입력 도서. 만든 회원만 볼 수 있고 탈퇴하면 함께 지워진다."""
    book = Book(title=title, authors=authors, category_code=category_code, created_by=user_id)
    session.add(book)
    await session.flush()
    return ManualBookRow(id=book.id, title=title, authors=authors, category_code=category_code)


def _manual_row(r: Any) -> ManualBookRow:
    # 직접 입력 도서의 제목은 DB 제약(manual_fields)이 항상 채운다
    return ManualBookRow(id=r.id, title=r.title, authors=r.authors, category_code=r.category_code)


_MANUAL_SELECT = select(Book.id, Book.title, Book.authors, Book.category_code)


async def list_manual_books(
    session: AsyncSession, user_id: UUID, limit: int
) -> list[ManualBookRow]:
    """내가 만든 직접 입력 도서를 최신순으로. ISBN 도서(주인 없음)는 들어오지 않는다."""
    stmt = (
        _MANUAL_SELECT.where(Book.created_by == user_id)
        .order_by(Book.created_at.desc(), Book.id.desc())
        .limit(limit)
    )
    return [_manual_row(r) for r in await session.execute(stmt)]


async def get_manual_book(
    session: AsyncSession, user_id: UUID, book_id: UUID
) -> ManualBookRow | None:
    stmt = _MANUAL_SELECT.where(Book.id == book_id, Book.created_by == user_id)
    row = (await session.execute(stmt)).first()
    return _manual_row(row) if row is not None else None


async def update_manual_book(
    session: AsyncSession, user_id: UUID, book_id: UUID, changes: dict[str, Any]
) -> bool:
    """내 직접 입력 도서면 보낸 컬럼만 고치고 True, 없거나 내 도서가 아니면 False.

    `created_by` 조건이 있어 ISBN 도서(주인 없음)와 남의 도서는 건드리지 않는다. DB도 같은 조건을
    RLS 정책과 컬럼 권한(제목·저자·카테고리만)으로 한 번 더 막는다(마이그레이션 0008).
    """
    stmt = (
        update(Book)
        .where(Book.id == book_id, Book.created_by == user_id)
        .values(**changes)
        .returning(Book.id)
    )
    return (await session.execute(stmt)).first() is not None


async def manual_book_in_use(session: AsyncSession, book_id: UUID) -> bool:
    """기록이나 찜이 이 도서를 쓰고 있는가. 직접 입력 도서는 만든 회원만 참조할 수 있다.

    키즈 독서 기록(`kids.read_books`)은 `api_core`가 읽지 못해 여기서 확인하지 않는다. 그 기록이
    쓰는 도서는 삭제 때 외래 키(NO ACTION) 위반이 나고, `delete_manual_book`이 `BookInUse`로 바꾼다.
    """
    in_records = select(ReadingRecord.id).where(ReadingRecord.book_id == book_id).limit(1)
    in_scraps = select(BookScrap.user_id).where(BookScrap.book_id == book_id).limit(1)
    for stmt in (in_records, in_scraps):
        if (await session.execute(stmt)).first() is not None:
            return True
    return False


async def delete_manual_book(session: AsyncSession, user_id: UUID, book_id: UUID) -> bool:
    """내 직접 입력 도서면 지우고 True, 없거나 내 도서가 아니면 False. 쓰고 있으면 BookInUse."""
    if await get_manual_book(session, user_id, book_id) is None:
        return False  # 없는 도서(404)가 쓰는 중(409)보다 먼저다
    if await manual_book_in_use(session, book_id):
        raise BookInUse
    stmt = delete(Book).where(Book.id == book_id, Book.created_by == user_id).returning(Book.id)
    try:
        async with session.begin_nested():
            return (await session.execute(stmt)).first() is not None
    except IntegrityError as exc:
        # 확인한 뒤 지우기 전에 다른 요청이 이 도서로 기록·찜을 만들었다(외래 키는 NO ACTION)
        raise BookInUse from exc


async def is_usable_book(session: AsyncSession, user_id: UUID, book_id: UUID) -> bool:
    """기록에 쓸 수 있는 도서인가: ISBN 도서이거나 내가 만든 직접 입력 도서."""
    stmt = select(Book.id).where(
        Book.id == book_id, or_(Book.created_by.is_(None), Book.created_by == user_id)
    )
    return (await session.execute(stmt)).first() is not None


# ---- 기록 ----


async def _same_day_record_exists(
    session: AsyncSession,
    user_id: UUID,
    book_id: UUID,
    read_date: date,
    *,
    except_id: UUID | None = None,
) -> bool:
    stmt = select(ReadingRecord.id).where(
        ReadingRecord.user_id == user_id,
        ReadingRecord.book_id == book_id,
        ReadingRecord.read_date == read_date,
    )
    if except_id is not None:
        stmt = stmt.where(ReadingRecord.id != except_id)
    return (await session.execute(stmt.limit(1))).first() is not None


async def add_record(
    session: AsyncSession,
    user_id: UUID,
    book_id: UUID,
    read_date: date,
    rating: float,
    review: str | None,
    category_override: str | None,
) -> UUID:
    """기록을 만들고 id를 돌려준다. 같은 책·같은 날이면 DuplicateRecord."""
    record = ReadingRecord(
        user_id=user_id,
        book_id=book_id,
        read_date=read_date,
        rating=rating,
        review=review,
        category_override=category_override,
    )
    try:
        async with session.begin_nested():
            session.add(record)
            await session.flush()
    except IntegrityError as exc:
        if await _same_day_record_exists(session, user_id, book_id, read_date):
            raise DuplicateRecord from exc
        raise
    return record.id


async def get_record(session: AsyncSession, user_id: UUID, record_id: UUID) -> RecordRow | None:
    stmt = _RECORD_SELECT.where(ReadingRecord.id == record_id, ReadingRecord.user_id == user_id)
    row = (await session.execute(stmt)).first()
    return _row(row) if row is not None else None


def _period_range(year: int | None, month: int | None) -> tuple[date, date] | None:
    """[시작, 끝) 날짜 범위. year 없이 month만 쓰는 조합은 스키마가 막는다."""
    if year is None:
        return None
    if month is None:
        return date(year, 1, 1), date(year + 1, 1, 1)
    end = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return date(year, month, 1), end


async def list_records(
    session: AsyncSession,
    user_id: UUID,
    *,
    year: int | None,
    month: int | None,
    category: str | None,
    isbn13: str | None,
    limit: int,
    after: tuple[date, UUID] | None,
) -> tuple[list[RecordRow], bool]:
    """내 기록을 (읽은 날짜, id) 내림차순 키셋 페이지네이션으로. (이번 페이지, 다음이 있는가).

    `after`는 이전 페이지의 마지막 항목이다. 카테고리는 기록에서 직접 지정한 값을 우선한다.
    `isbn13`을 주면 그 책의 기록만 나온다(직접 입력 도서는 ISBN이 없어 빠진다).
    """
    stmt = _RECORD_SELECT.where(ReadingRecord.user_id == user_id)
    if (period := _period_range(year, month)) is not None:
        stmt = stmt.where(ReadingRecord.read_date >= period[0], ReadingRecord.read_date < period[1])
    if category is not None:
        stmt = stmt.where(
            func.coalesce(ReadingRecord.category_override, Book.category_code) == category
        )
    if isbn13 is not None:
        stmt = stmt.where(Book.isbn13 == isbn13)
    if after is not None:
        stmt = stmt.where(tuple_(ReadingRecord.read_date, ReadingRecord.id) < tuple_(*after))
    stmt = stmt.order_by(ReadingRecord.read_date.desc(), ReadingRecord.id.desc()).limit(limit + 1)
    rows = [_row(r) for r in await session.execute(stmt)]
    return rows[:limit], len(rows) > limit


async def list_all_records(
    session: AsyncSession, user_id: UUID, *, year: int | None = None, month: int | None = None
) -> list[RecordRow]:
    """내 기록 전부를 최신순으로(페이지 없음). 캘린더(한 달)와 CSV 내보내기(전체)가 쓴다."""
    stmt = _RECORD_SELECT.where(ReadingRecord.user_id == user_id)
    if (period := _period_range(year, month)) is not None:
        stmt = stmt.where(ReadingRecord.read_date >= period[0], ReadingRecord.read_date < period[1])
    stmt = stmt.order_by(
        ReadingRecord.read_date.desc(), ReadingRecord.created_at.desc(), ReadingRecord.id.desc()
    )
    return [_row(r) for r in await session.execute(stmt)]


async def update_record(
    session: AsyncSession, user_id: UUID, record_id: UUID, changes: dict[str, Any]
) -> bool:
    """내 기록이면 보낸 필드만 고치고 True, 없거나 내 기록이 아니면 False.

    값이 None이면 그 필드를 지운다(후기·카테고리 직접 지정만, 스키마가 보장한다).
    날짜를 바꿔 같은 책의 다른 기록과 겹치면 DuplicateRecord. `updated_at`은 모델이 갱신한다.
    """
    book_stmt = select(ReadingRecord.book_id).where(
        ReadingRecord.id == record_id, ReadingRecord.user_id == user_id
    )
    if (book_id := (await session.execute(book_stmt)).scalar_one_or_none()) is None:
        return False
    stmt = (
        update(ReadingRecord)
        .where(ReadingRecord.id == record_id, ReadingRecord.user_id == user_id)
        .values(**changes)
    )
    try:
        async with session.begin_nested():
            await session.execute(stmt)
    except IntegrityError as exc:
        new_date = changes.get("read_date")
        if new_date is not None and await _same_day_record_exists(
            session, user_id, book_id, new_date, except_id=record_id
        ):
            raise DuplicateRecord from exc
        raise
    return True


async def delete_record(session: AsyncSession, user_id: UUID, record_id: UUID) -> bool:
    """내 기록이면 지우고 True, 없거나 내 기록이 아니면 False."""
    stmt = (
        delete(ReadingRecord)
        .where(ReadingRecord.id == record_id, ReadingRecord.user_id == user_id)
        .returning(ReadingRecord.id)
    )
    return (await session.execute(stmt)).first() is not None

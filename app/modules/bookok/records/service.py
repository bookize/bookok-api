"""독서 기록 생성·조회·수정·삭제와 직접 입력 도서 등록·목록·수정·삭제.

기록할 책의 ISBN이 `books`에 없을 때만 예스24에 확인한다(#56 결정). 책이 있으면 카테고리를 정해
ISBN과 카테고리만 저장하고(제목·표지 등은 저장하지 않는다), 없으면 BookNotFound다. 이미 있는
ISBN은 예스24를 부르지 않으므로 예스24 장애와 관계없이 기록된다. 처음 나오는 ISBN은 장애 때
UpstreamUnavailable(503)이다. 외부 호출 동안 DB 연결을 붙잡지 않으려고 트랜잭션을 나눈다.

응답에는 `to_items`로 책 정보를 채운다. ISBN 도서의 제목·표지는 DB에 없어서 예스24에서 가져와
(공유 6시간 메모리 캐시) 채우고, 조회에 실패한 책은 기록은 그대로 두고 책 정보만 비운다(#56 결정).
직접 입력 도서는 저장된 값을 쓴다. 조회는 DB 트랜잭션이 끝난 뒤에 한다.
"""

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import groupby
from uuid import UUID

from app.core import db
from app.core.errors import InvalidField, UpstreamUnavailable
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.integrations.yes24.categories import map_category
from app.integrations.yes24.display import UNKNOWN_AUTHOR, clean_author, display_title

from . import repository
from .cursor import decode_cursor, encode_cursor
from .errors import BookNotFound, ManualBookNotFound, RecordNotFound
from .export import to_csv
from .repository import ManualBookRow, RecordRow
from .schemas import (
    MANUAL_BOOK_LIST_MAX,
    CalendarQuery,
    CreateManualBookRequest,
    CreateRecordRequest,
    ListRecordsQuery,
    ManualBookResponse,
    ReadingCalendarDay,
    ReadingCalendarItem,
    ReadingCalendarResponse,
    RecordBook,
    RecordItem,
    UpdateManualBookRequest,
    UpdateRecordRequest,
)

# 예스24 초당 호출 한도(10)와 맞춘 묶음 크기. 묶음 사이에 장애를 확인해, 장애면 남은 조회를 건너뛴다
# (건당 최악 약 6초(타임아웃 3초 × 2회)라 건너뛰지 않으면 한 목록이 몇십 초 걸린다)
_LOOKUP_BATCH = 10
# 페이지가 없는 캘린더와 CSV는 책이 많을 수 있어 예스24 조회에 쓸 시간을 정해 둔다. 넘으면 남은 책은
# 비운다. 조회한 책은 캐시에 남아 다시 부르면 이어서 채워진다. 성인 앱의 기본 요청 제한은 15초다
_CALENDAR_LOOKUP_SECONDS = 8.0
_EXPORT_LOOKUP_SECONDS = 50.0


@dataclass(frozen=True)
class RecordPage:
    items: list[RecordRow]
    next_cursor: str | None


async def create_manual_book(user_id: UUID, req: CreateManualBookRequest) -> ManualBookRow:
    async with db.transaction("api_core", user_id) as session:
        return await repository.add_manual_book(
            session, user_id, req.title, req.authors, req.category
        )


async def list_manual_books(user_id: UUID) -> list[ManualBookRow]:
    async with db.transaction("api_core", user_id) as session:
        return await repository.list_manual_books(session, user_id, MANUAL_BOOK_LIST_MAX)


async def update_manual_book(
    user_id: UUID, book_id: UUID, req: UpdateManualBookRequest
) -> ManualBookRow:
    async with db.transaction("api_core", user_id) as session:
        if not await repository.update_manual_book(session, user_id, book_id, req.changes()):
            raise ManualBookNotFound
        row = await repository.get_manual_book(session, user_id, book_id)
    if row is None:  # 고친 직후 다른 요청이 지웠다
        raise ManualBookNotFound
    return row


async def delete_manual_book(user_id: UUID, book_id: UUID) -> None:
    """기록이나 찜이 쓰는 도서는 지우지 않는다(BookInUse). 기록과 함께 지우면 되돌릴 수 없다."""
    async with db.transaction("api_core", user_id) as session:
        deleted = await repository.delete_manual_book(session, user_id, book_id)
    if not deleted:
        raise ManualBookNotFound


async def _category_for_new_isbn(isbn13: str) -> str:
    """예스24에서 그 ISBN을 확인하고 표준 카테고리로 바꾼다. 없으면 BookNotFound."""
    book = await catalog.lookup_cached(isbn13)
    if book is None or book.isbn13 != isbn13:
        raise BookNotFound
    return map_category(book.source_category)


async def _resolve_isbn_book(user_id: UUID, isbn13: str) -> UUID:
    """ISBN 도서의 id. DB에 없을 때만 예스24에 확인하고 ISBN과 카테고리를 저장한다."""
    async with db.transaction("api_core", user_id) as session:
        found = await repository.find_isbn_book(session, isbn13)
    if found is not None:
        return found
    category = await _category_for_new_isbn(isbn13)  # 외부 호출 동안 DB 연결을 잡지 않는다
    async with db.transaction("api_core", user_id) as session:
        return await repository.get_or_add_isbn_book(session, isbn13, category)


async def create_record(user_id: UUID, req: CreateRecordRequest) -> RecordRow:
    book_id = (
        await _resolve_isbn_book(user_id, req.isbn13) if req.isbn13 is not None else req.book_id
    )
    if book_id is None:  # 스키마가 막는다(isbn13 또는 bookId 중 하나). 타입을 좁히려는 방어
        raise InvalidField("bookId")
    async with db.transaction("api_core", user_id) as session:
        if req.isbn13 is None and not await repository.is_usable_book(session, user_id, book_id):
            # 없는 도서와 남의 직접 입력 도서를 구분하지 않는다
            raise InvalidField("bookId")
        record_id = await repository.add_record(
            session,
            user_id,
            book_id,
            req.read_date,
            req.rating,
            req.review,
            req.category_override,
        )
        row = await repository.get_record(session, user_id, record_id)
    if row is None:
        raise RuntimeError("방금 만든 기록을 읽지 못했다")
    return row


async def get_record(user_id: UUID, record_id: UUID) -> RecordRow:
    async with db.transaction("api_core", user_id) as session:
        row = await repository.get_record(session, user_id, record_id)
    if row is None:
        raise RecordNotFound
    return row


async def list_records(user_id: UUID, query: ListRecordsQuery) -> RecordPage:
    """잘못된 커서는 InvalidCursor(라우터가 400으로 바꾼다)."""
    after = decode_cursor(query.cursor) if query.cursor is not None else None
    async with db.transaction("api_core", user_id) as session:
        items, has_more = await repository.list_records(
            session,
            user_id,
            year=query.year,
            month=query.month,
            category=query.category,
            isbn13=query.isbn13,
            limit=query.limit,
            after=after,
        )
    last = items[-1] if items else None
    next_cursor = encode_cursor(last.read_date, last.id) if has_more and last else None
    return RecordPage(items=items, next_cursor=next_cursor)


async def update_record(user_id: UUID, record_id: UUID, req: UpdateRecordRequest) -> RecordRow:
    async with db.transaction("api_core", user_id) as session:
        if not await repository.update_record(session, user_id, record_id, req.changes()):
            raise RecordNotFound
        row = await repository.get_record(session, user_id, record_id)
    if row is None:  # 고친 직후 다른 요청이 지웠다
        raise RecordNotFound
    return row


async def delete_record(user_id: UUID, record_id: UUID) -> None:
    async with db.transaction("api_core", user_id) as session:
        deleted = await repository.delete_record(session, user_id, record_id)
    if not deleted:
        raise RecordNotFound


# ---- 응답 만들기 ----


def manual_book_response(row: ManualBookRow) -> ManualBookResponse:
    return ManualBookResponse(
        id=row.id, title=row.title, authors=row.authors or [], category=row.category_code
    )


async def _fetch(isbn13: str) -> tuple[Yes24Book | None, bool]:
    """(예스24의 책, 장애 여부). 없는 책은 (None, False), 장애는 (None, True)."""
    try:
        return await catalog.lookup_cached(isbn13), False
    except UpstreamUnavailable:
        return None, True


async def _lookup_books(isbns: Sequence[str], seconds: float | None = None) -> dict[str, Yes24Book]:
    """ISBN별 예스24 책. 없거나 조회하지 못한 책은 빠진다.

    `seconds`를 주면 그 시간이 지난 뒤에는 새 묶음을 조회하지 않는다.
    """
    found: dict[str, Yes24Book] = {}
    started = time.monotonic()
    for start in range(0, len(isbns), _LOOKUP_BATCH):
        if seconds is not None and time.monotonic() - started >= seconds:
            break
        batch = isbns[start : start + _LOOKUP_BATCH]
        results = await asyncio.gather(*(_fetch(isbn) for isbn in batch))
        for isbn, (book, _) in zip(batch, results, strict=True):
            if book is not None:
                found[isbn] = book
        if any(failed for _, failed in results):
            break  # 예스24 장애: 남은 책은 조회하지 않고 책 정보를 비운다
    return found


def _record_book(row: RecordRow, yes24: Yes24Book | None) -> RecordBook:
    if row.isbn13 is None:  # 직접 입력 도서: 저장된 값
        return RecordBook(
            id=row.book_id,
            isbn13=None,
            title=row.title,
            authors=row.authors or [],
            publisher=None,
            cover_url=None,
            page_count=None,
            buy_url=None,
        )
    if yes24 is None:  # 조회하지 못한 ISBN 도서: ISBN은 남겨 앱이 다시 조회할 수 있게 한다
        return RecordBook(
            id=row.book_id,
            isbn13=row.isbn13,
            title=None,
            authors=[],
            publisher=None,
            cover_url=None,
            page_count=None,
            buy_url=None,
        )
    author = clean_author(yes24.author)
    return RecordBook(
        id=row.book_id,
        isbn13=row.isbn13,
        title=display_title(yes24.title),
        authors=[] if author == UNKNOWN_AUTHOR else [author],
        publisher=yes24.publisher or None,
        cover_url=yes24.cover or None,
        page_count=yes24.pages,
        buy_url=yes24.link or None,
    )


async def to_items(rows: Sequence[RecordRow], seconds: float | None = None) -> list[RecordItem]:
    """기록에 책 정보를 채워 응답 항목으로 만든다. 예스24 조회는 ISBN당 한 번만 한다.

    `seconds`는 조회에 쓸 시간이다(`_lookup_books`).
    """
    isbns = list(dict.fromkeys(r.isbn13 for r in rows if r.isbn13 is not None))
    books = await _lookup_books(isbns, seconds)
    return [
        RecordItem(
            id=r.id,
            read_date=r.read_date,
            rating=r.rating,
            review=r.review,
            category=r.category,
            category_override=r.category_override,
            created_at=r.created_at,
            book=_record_book(r, books.get(r.isbn13) if r.isbn13 is not None else None),
        )
        for r in rows
    ]


async def to_item(row: RecordRow) -> RecordItem:
    return (await to_items([row]))[0]


# ---- 캘린더·내보내기 ----


async def calendar(user_id: UUID, query: CalendarQuery) -> ReadingCalendarResponse:
    async with db.transaction("api_core", user_id) as session:
        rows = await repository.list_all_records(
            session, user_id, year=query.year, month=query.month
        )
    items = await to_items(rows[::-1], _CALENDAR_LOOKUP_SECONDS)  # 날짜·등록 순
    return ReadingCalendarResponse(
        year=query.year,
        month=query.month,
        days=[
            ReadingCalendarDay(
                date=day,
                items=[
                    ReadingCalendarItem(
                        record_id=i.id,
                        book_id=i.book.id,
                        isbn13=i.book.isbn13,
                        title=i.book.title,
                        cover_url=i.book.cover_url,
                        rating=i.rating,
                    )
                    for i in group
                ],
            )
            for day, group in groupby(items, key=lambda i: i.read_date)
        ],
    )


async def export_csv(user_id: UUID) -> bytes:
    async with db.transaction("api_core", user_id) as session:
        rows = await repository.list_all_records(session, user_id)
    return to_csv(await to_items(rows, _EXPORT_LOOKUP_SECONDS))

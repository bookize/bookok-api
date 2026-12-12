"""독서 기록 생성·조회·수정·삭제와 직접 입력 도서 등록.

기록할 책의 ISBN이 `books`에 없을 때만 예스24에 확인한다(#56 결정). 책이 있으면 카테고리를 정해
ISBN과 카테고리만 저장하고(제목·표지 등은 저장하지 않는다), 없으면 BookNotFound다. 이미 있는
ISBN은 예스24를 부르지 않으므로 예스24 장애와 관계없이 기록된다. 처음 나오는 ISBN은 장애 때
UpstreamUnavailable(503)이다. 외부 호출 동안 DB 연결을 붙잡지 않으려고 트랜잭션을 나눈다.
"""

from dataclasses import dataclass
from uuid import UUID

from app.core import db
from app.core.errors import InvalidField
from app.integrations.yes24 import catalog
from app.integrations.yes24.categories import map_category

from . import repository
from .cursor import decode_cursor, encode_cursor
from .errors import BookNotFound, RecordNotFound
from .repository import ManualBookRow, RecordRow
from .schemas import (
    CreateManualBookRequest,
    CreateRecordRequest,
    ListRecordsQuery,
    UpdateRecordRequest,
)


@dataclass(frozen=True)
class RecordPage:
    items: list[RecordRow]
    next_cursor: str | None


async def create_manual_book(user_id: UUID, req: CreateManualBookRequest) -> ManualBookRow:
    async with db.transaction("api_core", user_id) as session:
        return await repository.add_manual_book(
            session, user_id, req.title, req.authors, req.category
        )


async def _category_for_new_isbn(isbn13: str) -> str:
    """예스24에서 그 ISBN을 확인하고 표준 카테고리로 바꾼다. 없으면 BookNotFound."""
    book = await catalog.lookup(isbn13)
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

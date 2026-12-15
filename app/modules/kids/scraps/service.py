"""찜 목록·찜하기·해제. 찜할 책이 `books`에 없을 때만 예스24로 확인한다(books.py)."""

from dataclasses import dataclass
from uuid import UUID

from app.modules.kids import books, store
from app.modules.kids.cursor import decode_cursor, encode_cursor
from app.modules.kids.kst import as_utc

from . import repository
from .repository import ScrapRow
from .schemas import ListScrapsQuery, ScrapItem


@dataclass(frozen=True)
class ScrapPage:
    items: list[ScrapRow]
    next_cursor: str | None


async def list_page(user_id: UUID, query: ListScrapsQuery) -> ScrapPage:
    """잘못된 커서는 InvalidCursor(라우터가 400으로 바꾼다)."""
    after = decode_cursor(query.cursor) if query.cursor is not None else None
    async with store.transaction(user_id) as session:
        items, has_more = await repository.list_page(
            session, user_id, isbn13=query.isbn13, limit=query.limit, after=after
        )
    last = items[-1] if items else None
    next_cursor = (
        encode_cursor(as_utc(last.created_at), last.book_id) if has_more and last else None
    )
    return ScrapPage(items=items, next_cursor=next_cursor)


async def add(user_id: UUID, isbn13: str) -> None:
    """예스24에 없는 ISBN은 BookNotFound."""
    book_id = await books.resolve_isbn_book(user_id, isbn13)
    async with store.transaction(user_id) as session:
        await repository.add(session, user_id, book_id)


async def remove(user_id: UUID, isbn13: str) -> None:
    async with store.transaction(user_id) as session:
        await repository.remove_isbn(session, user_id, isbn13)


async def to_items(rows: list[ScrapRow]) -> list[ScrapItem]:
    found = await books.lookup_books([r.isbn13 for r in rows if r.isbn13 is not None])
    return [
        ScrapItem(
            book=books.kids_book(
                r.book_id,
                r.isbn13,
                r.category_code,
                r.title,
                r.authors,
                found.get(r.isbn13) if r.isbn13 is not None else None,
            ),
            created_at=as_utc(r.created_at),
        )
        for r in rows
    ]

"""키즈 기능이 함께 쓰는 도서 처리: ISBN → `books` 행, 응답의 책 정보(예스24).

성인 독서 기록(`app/modules/bookok/records`)과 같은 규칙이다. 모듈 간 import를 막아 두어 같은 일을
키즈 쪽에 따로 둔다.
- 예스24 제목·저자·표지는 DB에 저장하지 않는다(약관). ISBN 도서는 ISBN과 표준 카테고리만 저장한다
  (옛 앱의 `ensure_book` RPC를 대신한다)
- ISBN이 `books`에 없을 때만 예스24로 확인한다. 외부 호출 동안 DB 연결을 붙잡지 않는다
- 응답의 책 정보는 예스24(공유 6시간 메모리 캐시)에서 채우고, 조회에 실패한 책은 비운다
"""

import asyncio
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.books import Book
from app.core.errors import UpstreamUnavailable
from app.core.schema import CamelModel
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.integrations.yes24.categories import map_category
from app.integrations.yes24.display import UNKNOWN_AUTHOR, clean_author, display_title

from . import store

# 예스24 초당 호출 한도(10)와 맞춘 묶음 크기. 장애면 남은 조회를 건너뛴다(성인 기록과 같다)
_LOOKUP_BATCH = 10


class BookNotFound(Exception):
    """예스24에 없는 ISBN이다. 404 book_not_found."""


class KidsBook(CamelModel):
    """응답의 책 정보. ISBN 도서의 제목·저자·표지는 예스24에서 채우고, 못 채우면 null이다.

    `isbn13`이 null이면 직접 입력 도서(이관된 옛 기록)이고 제목·저자는 저장된 값이다.
    `category`는 표준 카테고리 코드(GET /api/v1/categories)다.
    """

    id: UUID
    isbn13: str | None
    title: str | None
    author: str | None
    cover_url: str | None
    category: str


async def find_isbn_book(session: AsyncSession, isbn13: str) -> UUID | None:
    stmt = select(Book.id).where(Book.isbn13 == isbn13)
    return (await session.execute(stmt)).scalar_one_or_none()


async def _get_or_add(session: AsyncSession, isbn13: str, category_code: str) -> UUID:
    if (found := await find_isbn_book(session, isbn13)) is not None:
        return found
    book = Book(isbn13=isbn13, category_code=category_code)
    try:
        async with session.begin_nested():
            session.add(book)
            await session.flush()
    except IntegrityError:
        # 처음 나오는 같은 ISBN이 동시에 들어왔다. 먼저 만든 쪽의 도서를 쓴다
        if (found := await find_isbn_book(session, isbn13)) is None:
            raise
        return found
    return book.id


async def resolve_isbn_book(user_id: UUID, isbn13: str) -> UUID:
    """ISBN 도서의 id. 없으면 예스24로 확인해 ISBN과 카테고리만 저장한다.

    예스24에 없으면 BookNotFound, 예스24 장애면 UpstreamUnavailable(503).
    """
    async with store.transaction(user_id) as session:
        found = await find_isbn_book(session, isbn13)
    if found is not None:
        return found
    yes24 = await catalog.lookup(isbn13)
    if yes24 is None or yes24.isbn13 != isbn13:
        raise BookNotFound
    async with store.transaction(user_id) as session:
        return await _get_or_add(session, isbn13, map_category(yes24.source_category))


async def _fetch(isbn13: str) -> tuple[Yes24Book | None, bool]:
    """(예스24의 책, 장애 여부)."""
    try:
        return await catalog.lookup_cached(isbn13), False
    except UpstreamUnavailable:
        return None, True


async def lookup_books(isbns: Sequence[str], *, strict: bool = False) -> dict[str, Yes24Book]:
    """ISBN별 예스24 책. 없거나 조회하지 못한 책은 빠진다. ISBN당 한 번만 조회한다.

    `strict`이면 예스24 장애를 삼키지 않고 `UpstreamUnavailable("yes24")`로 올린다. 빠진 책을
    '책이 없다'로 읽으면 안 되는 곳(독서 분석처럼 기록 유무로 답이 갈리는 곳)에서 쓴다.
    """
    unique = list(dict.fromkeys(isbns))
    found: dict[str, Yes24Book] = {}
    for start in range(0, len(unique), _LOOKUP_BATCH):
        batch = unique[start : start + _LOOKUP_BATCH]
        results = await asyncio.gather(*(_fetch(isbn) for isbn in batch))
        for isbn, (book, _) in zip(batch, results, strict=True):
            if book is not None:
                found[isbn] = book
        if any(failed for _, failed in results):
            if strict:
                raise UpstreamUnavailable("yes24", "lookup failed")
            break
    return found


def kids_book(
    book_id: UUID,
    isbn13: str | None,
    category: str,
    title: str | None,
    authors: list[str] | None,
    yes24: Yes24Book | None,
) -> KidsBook:
    """DB의 도서 행(제목·저자는 직접 입력 도서만)과 예스24 결과로 응답 책 정보를 만든다."""
    if isbn13 is None:
        return KidsBook(
            id=book_id,
            isbn13=None,
            title=title,
            author=", ".join(authors) if authors else None,
            cover_url=None,
            category=category,
        )
    if yes24 is None:
        return KidsBook(
            id=book_id, isbn13=isbn13, title=None, author=None, cover_url=None, category=category
        )
    author = clean_author(yes24.author)
    return KidsBook(
        id=book_id,
        isbn13=isbn13,
        title=display_title(yes24.title),
        author=None if author == UNKNOWN_AUTHOR else author,
        cover_url=yes24.cover or None,
        category=category,
    )

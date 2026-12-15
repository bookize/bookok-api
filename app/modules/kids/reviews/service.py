"""서평 목록·쓰기. 서평할 책이 `books`에 없을 때만 예스24로 확인한다(books.py)."""

from uuid import UUID

from app.modules.kids import books, store
from app.modules.kids.cursor import decode_cursor, encode_cursor
from app.modules.kids.kst import as_utc

from . import repository
from .repository import ReviewRow
from .schemas import ListReviewsQuery, RatingCount, ReviewItem, ReviewListResponse


def _item(row: ReviewRow, user_id: UUID) -> ReviewItem:
    return ReviewItem(
        id=row.id,
        rating=row.rating,
        review_text=row.review_text,
        nickname=row.nickname,
        created_at=as_utc(row.created_at),
        is_mine=row.user_id == user_id,
    )


async def list_reviews(user_id: UUID, isbn13: str, query: ListReviewsQuery) -> ReviewListResponse:
    """`books`에 없는 책은 서평이 없다(예스24를 부르지 않는다). 잘못된 커서는 InvalidCursor."""
    after = decode_cursor(query.cursor) if query.cursor is not None else None
    async with store.transaction(user_id) as session:
        book_id = await books.find_isbn_book(session, isbn13)
        if book_id is None:
            counts: dict[int, int] = {}
            rows: list[ReviewRow] = []
            has_more = False
        else:
            counts = await repository.stats(session, book_id)
            rows, has_more = await repository.list_page(
                session, book_id, limit=query.limit, after=after
            )
    rated = {r: n for r, n in counts.items() if 1 <= r <= 5}
    rated_total = sum(rated.values())
    last = rows[-1] if rows else None
    return ReviewListResponse(
        average_rating=(
            round(sum(r * n for r, n in rated.items()) / rated_total, 1) if rated_total else None
        ),
        total_count=sum(counts.values()),
        rating_counts=[RatingCount(rating=r, count=rated.get(r, 0)) for r in range(5, 0, -1)],
        items=[_item(r, user_id) for r in rows],
        next_cursor=encode_cursor(as_utc(last.created_at), last.id) if has_more and last else None,
    )


async def create(user_id: UUID, isbn13: str, rating: int, review_text: str) -> ReviewItem:
    """예스24에 없는 ISBN은 BookNotFound, 이미 썼으면 AlreadyReviewed."""
    book_id = await books.resolve_isbn_book(user_id, isbn13)
    async with store.transaction(user_id) as session:
        row = await repository.add(session, user_id, book_id, rating, review_text)
    return _item(row, user_id)

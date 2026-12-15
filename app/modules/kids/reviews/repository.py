"""서평 저장(`kids.reviews`, `api_kids`는 SELECT·INSERT만, RLS 0011).

읽기는 모두에게 공개라 회원 조건이 없다. 쓰기는 본인 이름으로만(앱 코드와 RLS가 함께 막는다).
작성자 닉네임은 `users`에서 읽는다(`api_kids`는 `users` SELECT 권한이 있다, 0005).
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.users import User
from app.modules.kids.models import Review


class AlreadyReviewed(Exception):
    """이 책에 이미 서평을 썼다. 409 already_reviewed."""


@dataclass(frozen=True)
class ReviewRow:
    id: UUID
    user_id: UUID
    rating: int | None
    review_text: str | None
    nickname: str | None
    created_at: datetime


async def stats(session: AsyncSession, book_id: UUID) -> dict[int, int]:
    """평점별 서평 수(평점 없는 옛 서평은 0으로 센다)."""
    stmt = (
        select(Review.rating, func.count()).where(Review.book_id == book_id).group_by(Review.rating)
    )
    return {rating or 0: count for rating, count in (await session.execute(stmt)).all()}


async def list_page(
    session: AsyncSession, book_id: UUID, *, limit: int, after: tuple[datetime, UUID] | None
) -> tuple[list[ReviewRow], bool]:
    stmt = (
        select(
            Review.id,
            Review.user_id,
            Review.rating,
            Review.review_text,
            User.nickname,
            Review.created_at,
        )
        .select_from(Review)
        .outerjoin(User, User.id == Review.user_id)
        .where(Review.book_id == book_id)
    )
    if after is not None:
        stmt = stmt.where(tuple_(Review.created_at, Review.id) < tuple_(*after))
    stmt = stmt.order_by(Review.created_at.desc(), Review.id.desc()).limit(limit + 1)
    rows = [ReviewRow(**r._mapping) for r in await session.execute(stmt)]
    return rows[:limit], len(rows) > limit


async def _has_review(session: AsyncSession, user_id: UUID, book_id: UUID) -> bool:
    stmt = select(Review.id).where(Review.user_id == user_id, Review.book_id == book_id)
    return (await session.execute(stmt.limit(1))).first() is not None


async def add(
    session: AsyncSession, user_id: UUID, book_id: UUID, rating: int, review_text: str
) -> ReviewRow:
    """이미 썼으면 AlreadyReviewed."""
    if await _has_review(session, user_id, book_id):
        raise AlreadyReviewed
    review = Review(
        user_id=user_id,
        book_id=book_id,
        rating=rating,
        review_text=review_text,
        created_at=datetime.now(UTC),
    )
    try:
        async with session.begin_nested():
            session.add(review)
            await session.flush()
    except IntegrityError as exc:
        if await _has_review(session, user_id, book_id):  # 같은 책에 동시에 썼다
            raise AlreadyReviewed from exc
        raise
    nickname = (
        await session.execute(select(User.nickname).where(User.id == user_id))
    ).scalar_one_or_none()
    return ReviewRow(
        id=review.id,
        user_id=user_id,
        rating=rating,
        review_text=review_text,
        nickname=nickname,
        created_at=review.created_at,
    )

"""피드백·클릭 저장. recommendation_item은 다른 기능의 테이블이라 모델 대신 이름으로만 읽는다."""

from uuid import UUID

from sqlalchemy import Text, Uuid, column, select, table
from sqlalchemy.ext.asyncio import AsyncSession

from .models import RecommendationClick, RecommendationFeedback

_item = table("recommendation_item", column("request_id", Uuid), column("isbn", Text))


async def item_exists(session: AsyncSession, request_id: UUID, isbn: str) -> bool:
    """그 추천(request_id)에 그 책(isbn)이 실제로 있었는지."""
    stmt = select(_item.c.isbn).where(_item.c.request_id == request_id, _item.c.isbn == isbn)
    return (await session.execute(stmt.limit(1))).first() is not None


async def add_feedback(session: AsyncSession, request_id: UUID, isbn: str, vote: str) -> None:
    session.add(RecommendationFeedback(request_id=request_id, isbn=isbn, vote=vote))
    await session.flush()  # 중복(PK)이면 여기서 IntegrityError


async def add_click(session: AsyncSession, request_id: UUID, isbn: str, target: str) -> None:
    session.add(RecommendationClick(request_id=request_id, isbn=isbn, target=target))
    await session.flush()

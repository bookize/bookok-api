"""피드백·클릭·프로필 저장.

recommendation_request·recommendation_item은 다른 기능의 테이블이라 모델 대신 이름으로만 다룬다.
"""

from uuid import UUID

from sqlalchemy import Text, Uuid, column, select, table, update
from sqlalchemy.ext.asyncio import AsyncSession

from .models import RecommendationClick, RecommendationFeedback, RecommendationProfile

_item = table(
    "recommendation_item",
    column("request_id", Uuid),
    column("isbn", Text),
    column("reason", Text),
    column("reason_type", Text),
)
_request = table("recommendation_request", column("request_id", Uuid), column("concern", Text))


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


async def request_exists(session: AsyncSession, request_id: UUID) -> bool:
    stmt = select(_request.c.request_id).where(_request.c.request_id == request_id)
    return (await session.execute(stmt.limit(1))).first() is not None


async def add_profile(
    session: AsyncSession, request_id: UUID, gender: str, age_group: str, email: str | None
) -> None:
    session.add(
        RecommendationProfile(
            request_id=request_id, gender=gender, age_group=age_group, email=email
        )
    )
    await session.flush()  # 중복(PK)이면 여기서 IntegrityError


async def delete_concern_texts(session: AsyncSession, request_id: UUID) -> None:
    """그 추천의 고민 원문과 LLM 추천 이유를 null로 만든다(jobs/purge.py와 같은 기준)."""
    await session.execute(
        update(_item)
        .where(_item.c.request_id == request_id, _item.c.reason_type == "llm")
        .values(reason=None)
    )
    await session.execute(
        update(_request).where(_request.c.request_id == request_id).values(concern=None)
    )

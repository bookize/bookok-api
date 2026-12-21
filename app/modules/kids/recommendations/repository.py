"""추천에 쓰는 자녀 정보(관심사·생년월일·연령 구분). 회원·자녀 조건을 모두 넣는다."""

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.kids.models import Child


@dataclass(frozen=True)
class ChildInfo:
    preferred_topics: list[str] | None
    birthdate: date | None
    age_group: str | None


async def get_child(session: AsyncSession, user_id: UUID, child_id: int) -> ChildInfo | None:
    stmt = select(Child.preferred_topics, Child.birthdate, Child.age_group).where(
        Child.id == child_id, Child.parent_id == user_id
    )
    row = (await session.execute(stmt)).first()
    return ChildInfo(*row) if row is not None else None

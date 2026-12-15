"""자녀 독서 목표 저장(`kids.reading_goals`). 모든 쿼리에 회원 조건을 넣는다(RLS는 0009)."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.kids.models import KidsReadingGoal, ReadBook


async def list_goals(
    session: AsyncSession, user_id: UUID, child_id: int, active: bool | None
) -> list[KidsReadingGoal]:
    stmt = select(KidsReadingGoal).where(
        KidsReadingGoal.user_id == user_id, KidsReadingGoal.child_id == child_id
    )
    if active is True:
        stmt = stmt.where(KidsReadingGoal.is_active.is_not(False))  # null은 기본값 true와 같다
    elif active is False:
        stmt = stmt.where(KidsReadingGoal.is_active.is_(False))
    stmt = stmt.order_by(
        KidsReadingGoal.start_date.desc(), KidsReadingGoal.created_at.desc(), KidsReadingGoal.id
    )
    return list((await session.scalars(stmt)).all())


async def get_goal(session: AsyncSession, user_id: UUID, goal_id: UUID) -> KidsReadingGoal | None:
    stmt = select(KidsReadingGoal).where(
        KidsReadingGoal.id == goal_id, KidsReadingGoal.user_id == user_id
    )
    return (await session.scalars(stmt)).first()


async def add_goal(
    session: AsyncSession, user_id: UUID, child_id: int, values: dict[str, Any]
) -> KidsReadingGoal:
    now = datetime.now(UTC)
    goal = KidsReadingGoal(
        user_id=user_id, child_id=child_id, is_active=True, created_at=now, updated_at=now, **values
    )
    session.add(goal)
    await session.flush()
    return goal


async def update_goal(
    session: AsyncSession, user_id: UUID, goal_id: UUID, values: dict[str, Any]
) -> None:
    stmt = (
        update(KidsReadingGoal)
        .where(KidsReadingGoal.id == goal_id, KidsReadingGoal.user_id == user_id)
        .values(**values, updated_at=datetime.now(UTC))
        .execution_options(synchronize_session="fetch")
    )
    await session.execute(stmt)


async def delete_goal(session: AsyncSession, user_id: UUID, goal_id: UUID) -> bool:
    stmt = (
        delete(KidsReadingGoal)
        .where(KidsReadingGoal.id == goal_id, KidsReadingGoal.user_id == user_id)
        .returning(KidsReadingGoal.id)
    )
    return (await session.execute(stmt)).first() is not None


async def read_times(
    session: AsyncSession, user_id: UUID, child_id: int, since: datetime, until: datetime
) -> list[datetime]:
    """[since, until) 동안 그 자녀의 기록 시각."""
    stmt = select(ReadBook.read_date).where(
        ReadBook.user_id == user_id,
        ReadBook.child_id == child_id,
        ReadBook.read_date >= since,
        ReadBook.read_date < until,
    )
    return list((await session.scalars(stmt)).all())

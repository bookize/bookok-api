"""자녀 조회·추가·수정·삭제(Cloud SQL `kids.children`, `api_kids` 역할).

모든 쿼리에 부모 조건(`parent_id`)을 넣는다. RLS(0005)는 두 번째 방어선이다.
"""

from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.kids.models import Child, GuardianConsent

ChildRow = dict[str, Any]

_COLUMNS = (
    Child.id,
    Child.name,
    Child.nickname,
    Child.birthdate,
    Child.gender,
    Child.preferred_topics,
    Child.age_group,
)


def _row(r: Any) -> ChildRow:
    return dict(r._mapping)


async def list_children(session: AsyncSession, parent_id: UUID) -> list[ChildRow]:
    stmt = (
        select(*_COLUMNS).where(Child.parent_id == parent_id).order_by(Child.created_at, Child.id)
    )
    return [_row(r) for r in await session.execute(stmt)]


async def count_children(session: AsyncSession, parent_id: UUID) -> int:
    stmt = select(func.count()).select_from(Child).where(Child.parent_id == parent_id)
    return (await session.execute(stmt)).scalar_one()


async def add_child(
    session: AsyncSession, parent_id: UUID, values: dict[str, Any], consent_version: str
) -> ChildRow:
    """자녀와 법정대리인 동의 1행을 같은 트랜잭션에서 넣는다."""
    child = Child(parent_id=parent_id, **values)
    session.add(child)
    await session.flush()
    session.add(GuardianConsent(child_id=child.id, user_id=parent_id, version=consent_version))
    await session.flush()
    row = (await session.execute(select(*_COLUMNS).where(Child.id == child.id))).one()
    return _row(row)


async def update_child(
    session: AsyncSession, parent_id: UUID, child_id: int, values: dict[str, Any]
) -> ChildRow | None:
    """내 자녀면 고치고 고친 행을, 없거나 내 자녀가 아니면 None."""
    stmt = (
        update(Child)
        .where(Child.id == child_id, Child.parent_id == parent_id)
        .values(**values)
        .returning(*_COLUMNS)
    )
    row = (await session.execute(stmt)).first()
    return _row(row) if row is not None else None


async def delete_child(session: AsyncSession, parent_id: UUID, child_id: int) -> bool:
    """내 자녀면 지우고 True. 기록·목표·진단·동의 기록은 외래 키(CASCADE)로 함께 지워진다."""
    stmt = (
        delete(Child).where(Child.id == child_id, Child.parent_id == parent_id).returning(Child.id)
    )
    return (await session.execute(stmt)).first() is not None

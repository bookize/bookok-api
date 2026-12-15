"""전환기 자녀 조회·수정: Supabase의 기존 `public.children`을 읽고 쓴다(`KIDS_CLOUDSQL_ENABLED` 전).

Cloud SQL `kids.children`은 cloudsql_repository.py다. 여기에는 새 기능을 더하지 않는다(#50 결정).

Supabase 테이블은 Alembic이 만들지 않으므로 Base.metadata가 아닌 별도 MetaData로 선언한다.
RLS에만 기대지 않고 모든 쿼리에 부모 조건(`parent_id`)을 넣는다(docs/09-shared-backend.md 3장).
"""

from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    Column,
    Date,
    DateTime,
    MetaData,
    Table,
    Text,
    Uuid,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

_supabase = MetaData()

# 키즈 Supabase의 children(#46 진행 기록 2). 이 API가 쓰는 컬럼만 적는다
children = Table(
    "children",
    _supabase,
    Column("id", BigInteger, primary_key=True),
    Column("parent_id", Uuid, nullable=False),
    Column("name", Text),
    Column("nickname", Text),
    Column("birthdate", Date),
    Column("gender", Text),
    Column("preferred_topics", ARRAY(Text).with_variant(JSON(), "sqlite")),
    Column("created_at", DateTime(timezone=True)),
    Column("type", Text),  # 연령 구분. 읽기만 한다
)

_COLUMNS = (
    children.c.id,
    children.c.name,
    children.c.nickname,
    children.c.birthdate,
    children.c.gender,
    children.c.preferred_topics,
    children.c.type.label("age_group"),
)

ChildRow = dict[str, Any]


def _row(r: Any) -> ChildRow:
    return dict(r._mapping)


async def list_children(session: AsyncSession, parent_id: UUID) -> list[ChildRow]:
    stmt = (
        select(*_COLUMNS)
        .where(children.c.parent_id == parent_id)
        .order_by(children.c.created_at, children.c.id)
    )
    return [_row(r) for r in await session.execute(stmt)]


async def update_child(
    session: AsyncSession, parent_id: UUID, child_id: int, values: dict[str, str]
) -> ChildRow | None:
    """내 자녀면 고치고 고친 행을, 없거나 내 자녀가 아니면 None."""
    stmt = (
        update(children)
        .where(children.c.id == child_id, children.c.parent_id == parent_id)
        .values(**values)
        .returning(*_COLUMNS)
    )
    row = (await session.execute(stmt)).first()
    return _row(row) if row is not None else None

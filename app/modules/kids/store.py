"""키즈 데이터의 Cloud SQL 연결(`kids` 스키마, #50). 키즈 기능은 이 트랜잭션으로만 DB를 쓴다.

- `KIDS_CLOUDSQL_ENABLED`(기본 꺼짐)가 꺼져 있으면 연결하지 않고 503(`UpstreamUnavailable`)이다.
  켜기 전 운영 서버 동작은 그대로다. 자녀 조회·수정만 그때까지 Supabase를 읽는다(supabase.py)
- 트랜잭션은 `api_kids` 역할과 회원 id(RLS)를 건다(`DB_ROLE_SWITCH`가 켜져 있을 때,
  docs/09-shared-backend.md 3장). RLS에만 기대지 않고 모든 쿼리에 회원 조건을 넣는다
- 회원 id와 자녀 정보는 로그에 남기지 않는다
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import db
from app.core.config import settings
from app.core.errors import UpstreamUnavailable

from .models import Child


def enabled() -> bool:
    return settings.kids_cloudsql_enabled


async def require_cloudsql() -> None:
    """Cloud SQL 기반 키즈 경로의 의존성. 꺼져 있으면 DB에 연결하지 않고 503."""
    if not enabled():
        raise UpstreamUnavailable("kids_store", "disabled")


@asynccontextmanager
async def transaction(user_id: UUID) -> AsyncGenerator[AsyncSession]:
    if not enabled():
        raise UpstreamUnavailable("kids_store", "disabled")
    async with db.transaction("api_kids", user_id) as session:
        yield session


async def lock(session: AsyncSession, key: str) -> None:
    """트랜잭션이 끝날 때까지 같은 `key`의 요청을 줄 세운다(Postgres만, 권한 필요 없음).

    개수 한도·하루 한 번처럼 "세고 나서 넣는" 검사가 동시 요청에 뚫리지 않게 한다. 테스트용
    SQLite는 쓰기를 한 번에 하나만 하므로 건너뛴다. `key`에 회원 id가 들어가도 로그에 남지 않는다.
    """
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}
        )


async def owns_child(session: AsyncSession, user_id: UUID, child_id: int) -> bool:
    """내 자녀인가. 없는 자녀와 남의 자녀를 구분하지 않는다(404 not_found)."""
    stmt = select(Child.id).where(Child.id == child_id, Child.parent_id == user_id)
    return (await session.execute(stmt)).first() is not None

"""전환기(#52 전) 키즈 데이터가 있는 Supabase Postgres 연결(docs/operations.md '전환기 Supabase').

운영 중인 키즈 앱에 영향을 주지 않는 것이 우선이다.
- Supabase의 스키마·RLS·역할·설정은 바꾸지 않는다. 지금 앱과 같은 `authenticated` 역할과 JWT 설정을
  트랜잭션마다 걸어, 지금 RLS(`auth.uid()`)가 그대로 적용되게 한다
- `KIDS_SUPABASE_ENABLED`(기본 꺼짐)가 꺼져 있으면 연결하지 않고 503
- 연결 풀은 작게(2개, 넘치면 기다림) 두고, 문장마다 5초 제한을 걸어 앱의 연결 한도를 빼앗지 않는다

#52 이관이 끝나면 `db.transaction(role="api_kids", user_id=...)`로 바꾼다.
"""

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import lru_cache
from uuid import UUID

from sqlalchemy import exc as sa_exc
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import db
from app.core.config import settings
from app.core.errors import UpstreamUnavailable


@lru_cache(maxsize=1)
def get_kids_sessionmaker() -> async_sessionmaker[AsyncSession]:
    url = settings.supabase_database_url
    if not url:
        raise UpstreamUnavailable("supabase", "not configured")
    engine = db.make_engine(
        db.normalize_database_url(url), pool_size=2, max_overflow=0, pool_timeout=5
    )
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def kids_transaction(user_id: UUID) -> AsyncGenerator[AsyncSession]:
    """회원 `user_id`로 Supabase에 한 트랜잭션을 연다. RLS의 `auth.uid()`가 이 값이 된다."""
    if not settings.kids_supabase_enabled:
        raise UpstreamUnavailable("supabase", "disabled")
    try:
        async with _open(user_id) as session:
            yield session
    except Exception as exc:
        if _is_unavailable(exc):
            # 메시지(SQL)는 넣지 않고 예외 종류만 남긴다. 파라미터는 hide_parameters로 숨겨진다
            raise UpstreamUnavailable("supabase", type(exc).__name__) from exc
        raise


_QUERY_CANCELED = "57014"  # statement_timeout으로 취소됨


def _is_unavailable(exc: Exception) -> bool:
    """연결 실패·풀 대기 초과·문장 시간 초과처럼 다시 시도할 수 있는 저장소 장애인지."""
    if isinstance(
        exc,
        (
            sa_exc.TimeoutError,
            sa_exc.OperationalError,
            sa_exc.InterfaceError,
            OSError,
            TimeoutError,
        ),
    ):
        return True
    if isinstance(exc, sa_exc.DBAPIError):
        return exc.connection_invalidated or getattr(exc.orig, "sqlstate", None) == _QUERY_CANCELED
    return False


@asynccontextmanager
async def _open(user_id: UUID) -> AsyncGenerator[AsyncSession]:
    async with get_kids_sessionmaker()() as session, session.begin():
        if session.get_bind().dialect.name == "postgresql":
            await session.execute(text("SET LOCAL statement_timeout = '5s'"))
            await session.execute(text("SET LOCAL ROLE authenticated"))
            # auth.uid()는 버전에 따라 request.jwt.claim.sub 또는 request.jwt.claims의 sub를 읽는다
            sub = str(user_id)
            claims = json.dumps({"sub": sub, "role": "authenticated"})
            await session.execute(
                text(
                    "SELECT set_config('request.jwt.claims', :claims, true),"
                    " set_config('request.jwt.claim.sub', :sub, true),"
                    " set_config('request.jwt.claim.role', 'authenticated', true)"
                ),
                {"claims": claims, "sub": sub},
            )
        yield session

"""DB 엔진·세션 (BE-2). 저장소는 Neon(Postgres), 드라이버는 asyncpg.

엔진은 항상 hide_parameters=True로 만든다. DB 예외 메시지와 로그에 바인딩 파라미터
(고민 원문 `concern`)가 노출되지 않게 하기 위해서다(CLAUDE.md).
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import JSON, MetaData, Text, event, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings

# 제약 이름을 고정해 Alembic 마이그레이션과 모델이 어긋나지 않게 한다.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    # 컬럼이 여러 개인 제약은 모든 컬럼 이름이 들어가야 한다(column_0_name만 쓰면
    # (request_id, isbn)이 uq_..._request_id로 읽혀 request_id 하나만 유니크한 것처럼 보인다).
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


# Postgres 전용 타입. 로컬 테스트용 SQLite에는 없어 JSON으로 대신한다.
# none_as_null: None을 JSON 'null' 문자열이 아니라 SQL NULL로 저장한다.
# 그래야 `IS NULL` CHECK가 Postgres와 같게 동작한다.
TextArray = ARRAY(Text).with_variant(JSON(none_as_null=True), "sqlite")
JsonB = JSONB(none_as_null=True).with_variant(JSON(none_as_null=True), "sqlite")


class Base(DeclarativeBase):
    """모든 기능의 모델이 공유하는 베이스(Alembic의 target_metadata)."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def normalize_database_url(url: str) -> str:
    """Neon 대시보드의 연결 문자열을 asyncpg용으로 바꾼다.

    - `postgresql://`·`postgres://` → `postgresql+asyncpg://` (그대로 두면 동기 드라이버를 고른다)
    - asyncpg는 `sslmode`를 받지 않으므로 `ssl`로 바꾼다
      (값은 그대로 넘겨 verify-full 등이 require로 약해지지 않게 한다)
    - asyncpg가 모르는 `channel_binding`은 뺀다
    잘못된 설정이 저장 실패로 조용히 묻히지 않도록 엔진을 만들기 전에 고친다.
    다른 드라이버(예: 테스트용 sqlite)는 건드리지 않는다.
    """
    parsed = make_url(url)
    if parsed.drivername not in ("postgresql", "postgres", "postgresql+asyncpg"):
        return url
    query = dict(parsed.query)
    sslmode = query.pop("sslmode", None)
    if sslmode is not None and "ssl" not in query:
        query["ssl"] = sslmode
    query.pop("channel_binding", None)
    parsed = parsed.set(drivername="postgresql+asyncpg", query=query)
    return parsed.render_as_string(hide_password=False)


def make_engine(url: str, **kwargs: Any) -> AsyncEngine:
    """hide_parameters=True인 비동기 엔진. Neon이 유휴 연결을 끊으므로 pool_pre_ping을 켠다."""
    kwargs.setdefault("pool_pre_ping", True)
    engine = create_async_engine(url, hide_parameters=True, **kwargs)
    if engine.dialect.name == "sqlite":
        # 테스트용 SQLite에는 스키마가 없다. `kids` 스키마 테이블을 만들 수 있게 같은 이름의
        # 메모리 DB를 붙인다(운영은 Postgres라 해당 없음).
        event.listen(engine.sync_engine, "connect", _attach_sqlite_schemas)
    return engine


def _attach_sqlite_schemas(dbapi_conn: Any, _: Any) -> None:
    dbapi_conn.execute("ATTACH DATABASE ':memory:' AS kids")


@lru_cache(maxsize=1)
def get_engine() -> AsyncEngine:
    if not settings.database_url:
        raise RuntimeError("DATABASE_URL not set")
    return make_engine(normalize_database_url(settings.database_url))


@lru_cache(maxsize=1)
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


DbRole = Literal["api_core", "api_kids", "api_kids_admin", "api_purge"]
_ROLES: tuple[DbRole, ...] = ("api_core", "api_kids", "api_kids_admin", "api_purge")


@asynccontextmanager
async def transaction(
    role: DbRole = "api_core", user_id: UUID | None = None
) -> AsyncGenerator[AsyncSession]:
    """세션 하나를 한 트랜잭션으로 연다. 블록이 끝나면 커밋, 예외가 나면 롤백한다.

    `DB_ROLE_SWITCH`가 켜져 있으면(Postgres만) 트랜잭션 시작 때 DB 역할과 RLS용 회원 id를 건다
    (docs/09-shared-backend.md 3장). 둘 다 `LOCAL`이라 트랜잭션이 끝나면 풀린다.
    - role: 성인·공통 기능은 api_core, 키즈 기능(/api/kids/*)만 api_kids,
      키즈 관리자 API(/api/v1/kids/admin/*)만 api_kids_admin,
      탈퇴 삭제 작업(jobs/delete_accounts.py)만 api_purge
    - user_id: 로그인 회원. RLS 정책이 `app.user_id`와 비교한다. 비로그인이면 None
    꺼져 있으면 지금처럼 로그인 역할 그대로 쓴다(운영 DB에 역할이 준비되기 전).
    """
    if role not in _ROLES:  # SET ROLE은 바인딩 파라미터를 받지 않아 허용 목록으로만 넣는다
        raise ValueError(f"unknown db role: {role}")
    async with get_sessionmaker()() as session, session.begin():
        if settings.db_role_switch and session.get_bind().dialect.name == "postgresql":
            await session.execute(text(f"SET LOCAL ROLE {role}"))
            if user_id is not None:
                await session.execute(
                    text("SELECT set_config('app.user_id', :uid, true)"), {"uid": str(user_id)}
                )
        yield session

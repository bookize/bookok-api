"""DB 엔진·세션 (BE-2). 저장소는 Neon(Postgres), 드라이버는 asyncpg.

엔진은 항상 hide_parameters=True로 만든다. DB 예외 메시지와 로그에 바인딩 파라미터
(고민 원문 `concern`)가 노출되지 않게 하기 위해서다(CLAUDE.md).
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Any

from sqlalchemy import JSON, MetaData, Text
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
    return create_async_engine(url, hide_parameters=True, **kwargs)


@lru_cache(maxsize=1)
def get_engine() -> AsyncEngine:
    if not settings.database_url:
        raise RuntimeError("DATABASE_URL not set")
    return make_engine(normalize_database_url(settings.database_url))


@lru_cache(maxsize=1)
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


@asynccontextmanager
async def transaction() -> AsyncGenerator[AsyncSession]:
    """세션 하나를 한 트랜잭션으로 연다. 블록이 끝나면 커밋, 예외가 나면 롤백한다."""
    async with get_sessionmaker()() as session, session.begin():
        yield session

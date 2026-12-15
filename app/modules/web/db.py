"""웹 모듈(bookok-web) 전용 Neon DB 엔진·세션·메타데이터.

`WEB_DATABASE_URL`이 설정되면 웹 전용 Neon Postgres에 연결하며(`DB_ROLE_SWITCH` 미적용),
비어 있으면 코어 DB(`app.core.db`)로 폴백한다.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import lru_cache

from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase

from app.core import db as core_db
from app.core.config import settings


class WebBase(DeclarativeBase):
    """웹 모듈 모델이 공유하는 베이스(`migrations_web`의 target_metadata)."""

    metadata = MetaData(naming_convention=core_db.NAMING_CONVENTION)


@lru_cache(maxsize=1)
def _get_dedicated_engine() -> AsyncEngine:
    if not settings.web_database_url:
        raise RuntimeError("WEB_DATABASE_URL not set")
    return core_db.make_engine(core_db.normalize_database_url(settings.web_database_url))


@lru_cache(maxsize=1)
def _get_dedicated_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(_get_dedicated_engine(), expire_on_commit=False)


def get_engine() -> AsyncEngine:
    """웹 모듈용 비동기 엔진. `WEB_DATABASE_URL`이 비어 있으면 코어 엔진을 쓴다."""
    if settings.web_database_url:
        return _get_dedicated_engine()
    return core_db.get_engine()


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """웹 모듈용 세션 팩토리. `WEB_DATABASE_URL`이 비어 있으면 코어 세션 팩토리를 쓴다."""
    if settings.web_database_url:
        return _get_dedicated_sessionmaker()
    return core_db.get_sessionmaker()


@asynccontextmanager
async def transaction() -> AsyncGenerator[AsyncSession]:
    """웹 모듈 트랜잭션을 연다. 전용 Neon DB면 역할 전환 없이 커밋/롤백한다."""
    if settings.web_database_url:
        async with _get_dedicated_sessionmaker()() as session, session.begin():
            yield session
        return
    async with core_db.transaction(role="api_core") as session:
        yield session


def clear_cache() -> None:
    """테스트·재설정용 엔진/세션 팩토리 캐시 초기화."""
    for cached in (_get_dedicated_sessionmaker, _get_dedicated_engine):
        if (clear := getattr(cached, "cache_clear", None)) is not None:
            clear()

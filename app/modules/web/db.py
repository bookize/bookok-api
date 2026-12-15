"""웹 모듈(bookok-web) 전용 Neon DB 엔진·세션·메타데이터.

`WEB_DATABASE_URL`(웹 전용 Neon Postgres)이 반드시 있어야 하고, 코어 DB로 대신 연결하지 않는다.
웹 스키마는 `migrations_web`에서만 바뀌어(예: 0004의 `recommendation_profile`) 코어 DB에 연결하면
추천 저장이 조용히 실패하고 프로필은 500이 난다. 앱은 시작할 때 `require_configured()`로 확인한다.
역할 전환(`DB_ROLE_SWITCH`)은 적용하지 않는다.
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


def require_configured() -> str:
    """`WEB_DATABASE_URL`을 돌려준다. 없으면 RuntimeError.

    웹 라우터를 붙인 앱이 시작할 때도 부른다(`create_app`의 `startup_checks`).
    """
    if not settings.web_database_url:
        raise RuntimeError("WEB_DATABASE_URL not set")
    return settings.web_database_url


@lru_cache(maxsize=1)
def get_engine() -> AsyncEngine:
    """웹 모듈용 비동기 엔진. `WEB_DATABASE_URL`이 없으면 RuntimeError."""
    return core_db.make_engine(core_db.normalize_database_url(require_configured()))


@lru_cache(maxsize=1)
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """웹 모듈용 세션 팩토리. `WEB_DATABASE_URL`이 없으면 RuntimeError."""
    return async_sessionmaker(get_engine(), expire_on_commit=False)


@asynccontextmanager
async def transaction() -> AsyncGenerator[AsyncSession]:
    """웹 모듈 트랜잭션을 연다. 역할 전환(`DB_ROLE_SWITCH`) 없이 커밋/롤백한다."""
    async with get_sessionmaker()() as session, session.begin():
        yield session


def clear_cache() -> None:
    """테스트·재설정용 엔진/세션 팩토리 캐시 초기화."""
    get_sessionmaker.cache_clear()
    get_engine.cache_clear()

"""Alembic 환경. DB 주소는 settings.database_url(DATABASE_URL)에서 읽는다.

새 기능의 모델을 추가하면 아래에서 import해 Base.metadata에 등록한다(autogenerate 대상).
"""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection

from app.core import books as _book_models  # noqa: F401
from app.core import users as _user_models  # noqa: F401
from app.core.config import settings
from app.core.db import Base, make_engine, normalize_database_url
from app.modules.bookok import models as _bookok_models  # noqa: F401
from app.modules.common.account import models as _account_models  # noqa: F401
from app.modules.kids import models as _kids_models  # noqa: F401

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# 웹 추천 테이블(WebBase)은 웹 DB(Neon, migrations_web)에만 있다. 0012가 코어 DB에서 지웠으므로
# 코어 autogenerate 대상에 넣지 않는다(넣으면 다시 만들려는 마이그레이션이 생긴다)
target_metadata = Base.metadata


def _database_url() -> str:
    if not settings.database_url:
        raise RuntimeError("DATABASE_URL not set")
    return normalize_database_url(settings.database_url)


def run_migrations_offline() -> None:
    """DB에 연결하지 않고 SQL만 출력한다(`alembic upgrade head --sql`)."""
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = make_engine(_database_url(), poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())

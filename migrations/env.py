"""Alembic 환경. DB 주소는 settings.database_url(DATABASE_URL)에서 읽는다.

새 기능의 모델을 추가하면 아래에서 import해 Base.metadata에 등록한다(autogenerate 대상).
"""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection

from app.core import books as _book_models  # noqa: F401
from app.core import reading_records as _reading_record_models  # noqa: F401
from app.core import users as _user_models  # noqa: F401
from app.core.config import settings
from app.core.db import Base, make_engine, normalize_database_url
from app.features.kids import models as _kids_models  # noqa: F401
from app.modules.common.account import models as _account_models  # noqa: F401
from app.modules.web.db import WebBase
from app.modules.web.engagement import models as _engagement_models  # noqa: F401
from app.modules.web.recommendations import models as _recommendation_models  # noqa: F401

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = [Base.metadata, WebBase.metadata]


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

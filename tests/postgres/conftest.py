"""실제 Postgres로 DB 역할·RLS를 확인하는 테스트(`@pytest.mark.postgres`).

`TEST_DATABASE_URL`(DB를 만들 수 있는 관리자 접속, 예: postgresql://postgres:pw@localhost/postgres)이
없으면 건너뛴다. 세션마다 임시 DB에 마이그레이션을 끝까지 적용하고, 운영과 같은 모양의 앱 로그인
역할(자기 권한 없음, api_core·api_kids·api_kids_admin·api_purge 멤버)을 만든다.
끝나면 DB와 역할을 지운다.
테스트 데이터는 가짜 uuid만 쓴다.
"""

import asyncio
import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from sqlalchemy.pool import NullPool

from app.core import db
from app.core.config import settings

ROOT = Path(__file__).resolve().parents[2]
ADMIN_URL = os.environ.get("TEST_DATABASE_URL")


@dataclass
class PgUrls:
    owner: str  # 테이블 주인(마이그레이션 사용자)
    app: str  # 앱 로그인 역할


def _async_url(url: str) -> str:
    return db.normalize_database_url(url)


async def _admin_exec(url: str, *statements: str) -> None:
    engine = db.make_engine(_async_url(url), poolclass=NullPool, isolation_level="AUTOCOMMIT")
    async with engine.connect() as conn:
        for stmt in statements:
            await conn.execute(text(stmt))
    await engine.dispose()


@pytest.fixture(scope="session")
def pg_urls() -> Iterator[PgUrls]:
    if not ADMIN_URL:
        pytest.skip("TEST_DATABASE_URL이 없어 Postgres 테스트를 건너뛴다")
    suffix = secrets.token_hex(4)
    db_name, app_role = f"bookok_test_{suffix}", f"app_login_{suffix}"
    app_password = secrets.token_hex(16)
    admin = make_url(_async_url(ADMIN_URL))
    asyncio.run(_admin_exec(ADMIN_URL, f"CREATE DATABASE {db_name}"))
    owner_url = admin.set(database=db_name).render_as_string(hide_password=False)

    saved = settings.database_url
    settings.database_url = owner_url
    try:
        cfg = Config()
        cfg.set_main_option("script_location", str(ROOT / "migrations"))
        command.upgrade(cfg, "head")
    finally:
        settings.database_url = saved

    # 운영과 같은 모양: 로그인만 되고 자기 권한은 없다. 역할을 걸어야(SET ROLE) 권한이 생긴다
    asyncio.run(
        _admin_exec(
            owner_url,
            f"CREATE ROLE {app_role} LOGIN NOINHERIT PASSWORD '{app_password}'",
            f"GRANT api_core, api_kids, api_kids_admin, api_purge TO {app_role}",
            f"GRANT CONNECT ON DATABASE {db_name} TO {app_role}",
        )
    )
    app_url = (
        admin.set(database=db_name, username=app_role, password=app_password)
    ).render_as_string(hide_password=False)
    yield PgUrls(owner=owner_url, app=app_url)

    asyncio.run(
        _admin_exec(
            ADMIN_URL,
            f"DROP DATABASE {db_name} WITH (FORCE)",
            f"DROP ROLE {app_role}",
        )
    )


@pytest.fixture
def owner_engine(pg_urls: PgUrls) -> Iterator[AsyncEngine]:
    """테스트 데이터를 넣는 주인 접속(RLS 적용 안 됨)."""
    engine = db.make_engine(pg_urls.owner, poolclass=NullPool)
    yield engine
    asyncio.run(engine.dispose())


@pytest.fixture
def app_db(pg_urls: PgUrls, monkeypatch) -> Iterator[None]:
    """db.transaction()이 앱 로그인 역할로 접속하고 역할 전환을 켠다(운영에서 켠 상태)."""
    engine = db.make_engine(pg_urls.app, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db, "get_sessionmaker", lambda: maker)
    monkeypatch.setattr(settings, "db_role_switch", True)
    yield
    asyncio.run(engine.dispose())

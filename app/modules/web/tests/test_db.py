import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text

from app.core import db as core_db
from app.core.config import settings
from app.modules.web import db as web_db


def test_web_db_falls_back_to_core_engine_when_web_url_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web_db.clear_cache()
    core_db.get_engine.cache_clear()
    core_db.get_sessionmaker.cache_clear()
    monkeypatch.setattr(settings, "web_database_url", None)
    monkeypatch.setattr(settings, "database_url", "sqlite+aiosqlite:///:memory:")

    assert web_db.get_engine() is core_db.get_engine()
    assert web_db.get_sessionmaker() is core_db.get_sessionmaker()

    web_db.clear_cache()
    core_db.get_engine.cache_clear()
    core_db.get_sessionmaker.cache_clear()


def test_web_db_uses_dedicated_neon_engine_without_role_switch_when_web_url_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web_db.clear_cache()
    core_db.get_engine.cache_clear()
    core_db.get_sessionmaker.cache_clear()
    monkeypatch.setattr(settings, "database_url", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(settings, "web_database_url", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(settings, "db_role_switch", True)

    executed: list[str] = []

    async def go() -> None:
        engine = web_db.get_engine()
        assert engine is not core_db.get_engine()
        assert engine.sync_engine.hide_parameters is True
        async with web_db.transaction() as session:
            result = await session.execute(text("SELECT 1"))
            executed.append(str(result.scalar_one()))
        await engine.dispose()

    asyncio.run(go())
    assert executed == ["1"]
    web_db.clear_cache()


def test_web_db_normalizes_neon_postgres_url(monkeypatch: pytest.MonkeyPatch) -> None:
    web_db.clear_cache()
    monkeypatch.setattr(
        settings,
        "web_database_url",
        "postgresql://user:pass@ep-demo.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require",
    )

    engine = web_db.get_engine()
    assert engine.url.drivername == "postgresql+asyncpg"
    assert engine.url.query.get("ssl") == "require"
    assert "sslmode" not in engine.url.query
    assert "channel_binding" not in engine.url.query
    assert engine.sync_engine.hide_parameters is True
    asyncio.run(engine.dispose())
    web_db.clear_cache()


def test_web_db_raises_when_neither_url_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    web_db.clear_cache()
    core_db.get_engine.cache_clear()
    core_db.get_sessionmaker.cache_clear()
    monkeypatch.setattr(settings, "web_database_url", None)
    monkeypatch.setattr(settings, "database_url", None)

    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        web_db.get_engine()


def test_web_db_dedicated_engine_does_not_issue_set_local_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web_db.clear_cache()
    monkeypatch.setattr(settings, "web_database_url", "postgresql://u:p@localhost/webdb")
    monkeypatch.setattr(settings, "db_role_switch", True)

    sql_calls: list[str] = []

    class _FakeSession:
        async def __aenter__(self) -> "_FakeSession":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        def begin(self) -> "_FakeSession":
            return self

        async def execute(self, stmt: Any, *args: Any) -> None:
            sql_calls.append(str(stmt))

    monkeypatch.setattr(web_db, "_get_dedicated_sessionmaker", lambda: lambda: _FakeSession())

    async def go() -> None:
        async with web_db.transaction():
            pass

    asyncio.run(go())
    assert sql_calls == []
    assert web_db.WebBase.metadata is not core_db.Base.metadata
    assert web_db.WebBase.metadata.naming_convention == core_db.NAMING_CONVENTION
    web_db.clear_cache()


def test_web_db_transaction_falls_back_to_core_transaction_when_web_url_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web_db.clear_cache()
    core_db.get_engine.cache_clear()
    core_db.get_sessionmaker.cache_clear()
    monkeypatch.setattr(settings, "web_database_url", None)
    monkeypatch.setattr(settings, "database_url", "sqlite+aiosqlite:///:memory:")

    recorded_roles: list[core_db.DbRole] = []
    original_transaction = core_db.transaction

    @asynccontextmanager
    async def _spy_transaction(
        role: core_db.DbRole = "api_core", user_id: UUID | None = None
    ) -> AsyncGenerator[Any]:
        recorded_roles.append(role)
        async with original_transaction(role=role, user_id=user_id) as session:
            yield session

    monkeypatch.setattr(core_db, "transaction", _spy_transaction)

    executed: list[str] = []

    async def go() -> None:
        async with web_db.transaction() as session:
            result = await session.execute(text("SELECT 1"))
            executed.append(str(result.scalar_one()))
        await core_db.get_engine().dispose()

    asyncio.run(go())
    assert recorded_roles == ["api_core"]
    assert executed == ["1"]
    web_db.clear_cache()
    core_db.get_engine.cache_clear()
    core_db.get_sessionmaker.cache_clear()


def test_web_db_get_dedicated_engine_raises_when_web_url_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web_db.clear_cache()
    monkeypatch.setattr(settings, "web_database_url", None)

    with pytest.raises(RuntimeError, match="WEB_DATABASE_URL not set"):
        web_db._get_dedicated_engine()

    web_db.clear_cache()

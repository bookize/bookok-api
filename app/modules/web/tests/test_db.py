import asyncio
from typing import Any

import pytest
from sqlalchemy import text

from app.core import db as core_db
from app.core.config import settings
from app.modules.web import db as web_db


def test_web_db_never_falls_back_to_core_db_when_web_url_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """코어 DB에는 migrations_web 스키마(0004 등)가 없어, 폴백하면 저장이 조용히 실패한다."""
    web_db.clear_cache()
    monkeypatch.setattr(settings, "web_database_url", None)
    monkeypatch.setattr(settings, "database_url", "sqlite+aiosqlite:///:memory:")

    with pytest.raises(RuntimeError, match="WEB_DATABASE_URL not set"):
        web_db.get_engine()
    with pytest.raises(RuntimeError, match="WEB_DATABASE_URL not set"):
        web_db.require_configured()

    async def go() -> None:
        async with web_db.transaction():
            pass

    with pytest.raises(RuntimeError, match="WEB_DATABASE_URL not set"):
        asyncio.run(go())
    web_db.clear_cache()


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

    with pytest.raises(RuntimeError, match="WEB_DATABASE_URL not set"):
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

    monkeypatch.setattr(web_db, "get_sessionmaker", lambda: lambda: _FakeSession())

    async def go() -> None:
        async with web_db.transaction():
            pass

    asyncio.run(go())
    assert sql_calls == []
    assert web_db.WebBase.metadata is not core_db.Base.metadata
    assert web_db.WebBase.metadata.naming_convention == core_db.NAMING_CONVENTION
    monkeypatch.undo()  # 가짜 get_sessionmaker를 되돌린 뒤 캐시를 비운다
    web_db.clear_cache()

"""DB 연결 문자열 정규화와 엔진·세션메이커 캐시."""

import pytest
from sqlalchemy.engine import make_url

from app.core import db
from app.core.config import settings


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Neon 대시보드 기본 형식
        (
            "postgresql://u:pw@host/db?sslmode=require&channel_binding=require",
            "postgresql+asyncpg://u:pw@host/db?ssl=require",
        ),
        ("postgres://u:pw@host/db", "postgresql+asyncpg://u:pw@host/db"),
        # 이미 asyncpg용이면 그대로
        (
            "postgresql+asyncpg://u:pw@host/db?ssl=require",
            "postgresql+asyncpg://u:pw@host/db?ssl=require",
        ),
        # 엄격한 값이 require로 약해지지 않는다
        (
            "postgresql://u:pw@host/db?sslmode=verify-full",
            "postgresql+asyncpg://u:pw@host/db?ssl=verify-full",
        ),
        # ssl이 이미 있으면 sslmode가 덮어쓰지 않는다
        (
            "postgresql+asyncpg://u:pw@host/db?ssl=verify-full&sslmode=require",
            "postgresql+asyncpg://u:pw@host/db?ssl=verify-full",
        ),
    ],
)
def test_normalizes_neon_urls_for_asyncpg(raw, expected):
    assert db.normalize_database_url(raw) == expected


def test_other_drivers_are_untouched():
    url = "sqlite+aiosqlite://"
    assert db.normalize_database_url(url) == url


def test_special_characters_in_password_survive():
    got = db.normalize_database_url("postgresql://u:p%40ss%2Fw@host/db?sslmode=require")
    assert make_url(got).password == "p@ss/w"


def test_get_engine_uses_normalized_url_and_sessionmaker_is_cached(monkeypatch):
    monkeypatch.setattr(
        settings,
        "database_url",
        "postgresql://u:pw@host/db?sslmode=require&channel_binding=require",
    )
    db.get_engine.cache_clear()
    db.get_sessionmaker.cache_clear()
    try:
        engine = db.get_engine()
        assert engine.url.drivername == "postgresql+asyncpg"
        assert "channel_binding" not in engine.url.query
        assert db.get_sessionmaker() is db.get_sessionmaker()
    finally:
        db.get_engine.cache_clear()
        db.get_sessionmaker.cache_clear()

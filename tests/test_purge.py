"""jobs/purge.py: 90일 지난 고민 원문·LLM 이유만 지우고 나머지는 남긴다.

실제 DB 대신 메모리 SQLite(aiosqlite)를 쓴다.
"""

import asyncio
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import db as core_db
from app.core.config import settings
from app.modules.web import db as web_db
from app.modules.web.db import WebBase
from app.modules.web.engagement.models import RecommendationClick, RecommendationFeedback
from app.modules.web.recommendations.models import RecommendationItem, RecommendationRequest
from jobs.purge import RETENTION_DAYS, PurgeResult, purge_expired

NOW = datetime(2026, 12, 8, 3, 0, tzinfo=UTC)
CONCERN = "이직을 고민 중인데 용기가 나지 않아요"
LLM_REASON = "고민과 맞닿은 이야기를 차분하게 풀어 주는 책입니다."
TEMPLATE_REASON = "선택한 조건에 맞는 인기 대출 도서입니다."


@pytest.fixture
def maker() -> Iterator[async_sessionmaker]:
    engine = core_db.make_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )

    async def create_all() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(WebBase.metadata.create_all)

    asyncio.run(create_all())
    yield async_sessionmaker(engine, expire_on_commit=False)
    asyncio.run(engine.dispose())


def seed(maker: async_sessionmaker, age_days: float) -> UUID:
    """`age_days`일 전에 만든 추천 1건: LLM 이유 책 2권 + 템플릿 이유 책 1권, 피드백·클릭 1건씩."""
    request_id = uuid4()

    async def go() -> None:
        async with maker() as session, session.begin():
            session.add(
                RecommendationRequest(
                    request_id=request_id,
                    created_at=NOW - timedelta(days=age_days),
                    age_group="30",
                    kdc=["1"],
                    page_range="any",
                    concern=CONCERN,
                    selection="embedding",
                    result_count=3,
                    latency_ms=1,
                    degraded=[],
                )
            )
            await session.flush()
            for rank, (reason, kind) in enumerate(
                [(LLM_REASON, "llm"), (TEMPLATE_REASON, "template"), (LLM_REASON, "llm")], start=1
            ):
                session.add(
                    RecommendationItem(
                        request_id=request_id,
                        rank=rank,
                        isbn=f"979110000000{rank}",
                        reason=reason,
                        reason_type=kind,
                    )
                )
            await session.flush()
            session.add(
                RecommendationFeedback(request_id=request_id, isbn="9791100000001", vote="like")
            )
            session.add(
                RecommendationClick(request_id=request_id, isbn="9791100000001", target="buy")
            )

    asyncio.run(go())
    return request_id


def purge(maker: async_sessionmaker) -> PurgeResult:
    async def go() -> PurgeResult:
        async with maker() as session, session.begin():
            return await purge_expired(session, NOW)

    return asyncio.run(go())


def state(maker: async_sessionmaker, request_id: UUID) -> dict[str, Any]:
    async def go() -> dict[str, Any]:
        async with maker() as session:
            request = (
                await session.execute(
                    select(RecommendationRequest).where(
                        RecommendationRequest.request_id == request_id
                    )
                )
            ).scalar_one()
            items = (
                (
                    await session.execute(
                        select(RecommendationItem)
                        .where(RecommendationItem.request_id == request_id)
                        .order_by(RecommendationItem.rank)
                    )
                )
                .scalars()
                .all()
            )
            feedback = (await session.execute(select(RecommendationFeedback))).scalars().all()
            clicks = (await session.execute(select(RecommendationClick))).scalars().all()
            return {
                "concern": request.concern,
                "reasons": [i.reason for i in items],
                "feedback": len(feedback),
                "clicks": len(clicks),
            }

    return asyncio.run(go())


def test_purges_concern_and_llm_reasons_after_retention(maker):
    old = seed(maker, RETENTION_DAYS + 1)

    result = purge(maker)

    assert result == PurgeResult(concerns=1, reasons=2)
    assert state(maker, old)["concern"] is None
    # 템플릿 이유는 고정 문구라 남기고, LLM 이유만 지운다.
    assert state(maker, old)["reasons"] == [None, TEMPLATE_REASON, None]


def test_keeps_recent_requests_untouched(maker):
    recent = seed(maker, RETENTION_DAYS - 1)

    assert purge(maker) == PurgeResult(concerns=0, reasons=0)
    assert state(maker, recent)["concern"] == CONCERN
    assert state(maker, recent)["reasons"] == [LLM_REASON, TEMPLATE_REASON, LLM_REASON]


def test_request_exactly_at_retention_is_kept_until_it_is_older(maker):
    boundary = seed(maker, RETENTION_DAYS)

    assert purge(maker) == PurgeResult(concerns=0, reasons=0)
    assert state(maker, boundary)["concern"] == CONCERN


def test_purges_only_expired_requests(maker):
    old = seed(maker, 200)
    recent = seed(maker, 5)

    assert purge(maker) == PurgeResult(concerns=1, reasons=2)
    assert state(maker, old)["concern"] is None
    assert state(maker, recent)["concern"] == CONCERN


def test_keeps_rows_feedback_and_clicks_for_anonymous_stats(maker):
    old = seed(maker, 365)

    purge(maker)

    after = state(maker, old)
    assert len(after["reasons"]) == 3  # 책 행은 남는다
    assert after["feedback"] == 1
    assert after["clicks"] == 1


def test_is_idempotent(maker):
    seed(maker, 100)

    assert purge(maker) == PurgeResult(concerns=1, reasons=2)
    assert purge(maker) == PurgeResult(concerns=0, reasons=0)


class _SpyEngine:
    """run()이 끝나고 dispose를 부르는지만 본다(메모리 SQLite는 닫으면 DB가 사라진다)."""

    disposed = False

    async def dispose(self) -> None:
        self.disposed = True


def test_run_purges_through_the_configured_engine_and_logs_counts_only(maker, monkeypatch, caplog):
    from jobs import purge as purge_job

    old = seed(maker, 365)
    engine = _SpyEngine()

    @asynccontextmanager
    async def _tx():
        async with maker() as session, session.begin():
            yield session

    monkeypatch.setattr(web_db, "get_engine", lambda: engine)
    monkeypatch.setattr(web_db, "get_sessionmaker", lambda: maker)
    monkeypatch.setattr(web_db, "transaction", _tx)

    with caplog.at_level("INFO", logger="jobs.purge"):
        result = asyncio.run(purge_job.run())

    assert result == PurgeResult(concerns=1, reasons=2)
    assert state(maker, old)["concern"] is None
    assert engine.disposed  # 작업이 끝나면 연결을 닫는다
    assert "concerns=1 reasons=2" in caplog.text
    assert CONCERN not in caplog.text
    assert LLM_REASON not in caplog.text


def test_run_works_with_web_database_url(tmp_path, monkeypatch):
    from jobs import purge as purge_job

    db_file = tmp_path / "web.db"
    web_db.clear_cache()
    core_db.get_engine.cache_clear()
    core_db.get_sessionmaker.cache_clear()
    monkeypatch.setattr(settings, "web_database_url", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setattr(settings, "database_url", None)

    async def prepare() -> tuple[UUID, async_sessionmaker]:
        engine = web_db.get_engine()
        async with engine.begin() as conn:
            await conn.run_sync(WebBase.metadata.create_all)
        return uuid4(), web_db.get_sessionmaker()

    _, session_factory = asyncio.run(prepare())
    old = seed(session_factory, RETENTION_DAYS + 1)
    web_db.clear_cache()

    result = asyncio.run(purge_job.run())
    assert result == PurgeResult(concerns=1, reasons=2)

    verify_maker = web_db.get_sessionmaker()
    assert state(verify_maker, old)["concern"] is None
    asyncio.run(web_db.get_engine().dispose())
    web_db.clear_cache()


def test_run_fails_clearly_without_database_url(monkeypatch):
    from jobs import purge as purge_job

    web_db.clear_cache()
    core_db.get_engine.cache_clear()
    monkeypatch.setattr(settings, "web_database_url", None)
    monkeypatch.setattr(settings, "database_url", None)

    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        asyncio.run(purge_job.run())
    web_db.clear_cache()
    core_db.get_engine.cache_clear()


def _seed_sqlite_file(
    url: str, *, create_tables: bool, expired_days: float | None = None
) -> UUID | None:
    engine = core_db.make_engine(url)
    try:
        if create_tables:

            async def create_all() -> None:
                async with engine.begin() as conn:
                    await conn.run_sync(WebBase.metadata.create_all)

            asyncio.run(create_all())
        if expired_days is not None:
            maker = async_sessionmaker(engine, expire_on_commit=False)
            return seed(maker, expired_days)
        return None
    finally:
        asyncio.run(engine.dispose())


def _read_concern(url: str, request_id: UUID) -> str | None:
    engine = core_db.make_engine(url)
    try:
        maker = async_sessionmaker(engine, expire_on_commit=False)
        return state(maker, request_id)["concern"]
    finally:
        asyncio.run(engine.dispose())


def test_run_purges_both_web_and_distinct_core_db_during_cutover(tmp_path, monkeypatch):
    from jobs import purge as purge_job

    web_url = f"sqlite+aiosqlite:///{tmp_path / 'web.db'}"
    core_url = f"sqlite+aiosqlite:///{tmp_path / 'core.db'}"
    web_req = _seed_sqlite_file(web_url, create_tables=True, expired_days=RETENTION_DAYS + 1)
    core_req = _seed_sqlite_file(core_url, create_tables=True, expired_days=RETENTION_DAYS + 5)
    assert web_req is not None
    assert core_req is not None

    web_db.clear_cache()
    core_db.get_engine.cache_clear()
    core_db.get_sessionmaker.cache_clear()
    monkeypatch.setattr(settings, "web_database_url", web_url)
    monkeypatch.setattr(settings, "database_url", core_url)

    try:
        result = asyncio.run(purge_job.run())
        assert result == PurgeResult(concerns=2, reasons=4)
        assert _read_concern(web_url, web_req) is None
        assert _read_concern(core_url, core_req) is None
    finally:
        monkeypatch.undo()
        web_db.clear_cache()
        core_db.get_engine.cache_clear()
        core_db.get_sessionmaker.cache_clear()


def test_run_skips_distinct_core_db_when_legacy_tables_are_dropped(tmp_path, monkeypatch):
    from jobs import purge as purge_job

    web_url = f"sqlite+aiosqlite:///{tmp_path / 'web.db'}"
    core_url = f"sqlite+aiosqlite:///{tmp_path / 'core_without_web_tables.db'}"
    web_req = _seed_sqlite_file(web_url, create_tables=True, expired_days=RETENTION_DAYS + 1)
    _seed_sqlite_file(core_url, create_tables=False)
    assert web_req is not None

    web_db.clear_cache()
    core_db.get_engine.cache_clear()
    core_db.get_sessionmaker.cache_clear()
    monkeypatch.setattr(settings, "web_database_url", web_url)
    monkeypatch.setattr(settings, "database_url", core_url)

    try:
        result = asyncio.run(purge_job.run())
        assert result == PurgeResult(concerns=1, reasons=2)
        assert _read_concern(web_url, web_req) is None
    finally:
        monkeypatch.undo()
        web_db.clear_cache()
        core_db.get_engine.cache_clear()
        core_db.get_sessionmaker.cache_clear()


def test_run_does_not_double_purge_when_web_and_core_urls_match(tmp_path, monkeypatch):
    from jobs import purge as purge_job

    shared_url = f"sqlite+aiosqlite:///{tmp_path / 'shared.db'}"
    shared_req = _seed_sqlite_file(shared_url, create_tables=True, expired_days=RETENTION_DAYS + 1)
    assert shared_req is not None

    web_db.clear_cache()
    core_db.get_engine.cache_clear()
    core_db.get_sessionmaker.cache_clear()
    monkeypatch.setattr(settings, "web_database_url", shared_url)
    monkeypatch.setattr(settings, "database_url", shared_url)

    def _unexpected_core_engine():
        raise AssertionError("core_db.get_engine should not be called when URLs match")

    monkeypatch.setattr(core_db, "get_engine", _unexpected_core_engine)

    try:
        result = asyncio.run(purge_job.run())
        assert result == PurgeResult(concerns=1, reasons=2)
        assert _read_concern(shared_url, shared_req) is None
    finally:
        monkeypatch.undo()
        web_db.clear_cache()
        core_db.get_engine.cache_clear()
        core_db.get_sessionmaker.cache_clear()

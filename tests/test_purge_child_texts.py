"""jobs/purge_child_texts.py: 초등("8") 추천의 고민 원문·LLM 이유·이메일만 지우고 나머지는 남긴다.

실제 DB 대신 메모리 SQLite(aiosqlite)를 쓴다.
"""

import asyncio
import logging
from collections.abc import Iterator
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import db as core_db
from app.modules.web import db as web_db
from app.modules.web.db import WebBase
from app.modules.web.engagement.models import RecommendationProfile
from app.modules.web.recommendations.models import RecommendationItem, RecommendationRequest
from jobs import purge_child_texts
from jobs.purge_child_texts import ChildTexts

CONCERN = "친구와 다퉈서 속상해요"
LLM_REASON = "고민과 맞닿은 이야기를 차분하게 풀어 주는 책입니다."
TEMPLATE_REASON = "고민과 관련된 도서입니다."
EMAIL = "reader@example.com"


@pytest.fixture
def maker(monkeypatch) -> Iterator[async_sessionmaker]:
    engine = core_db.make_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )

    async def create_all() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(WebBase.metadata.create_all)

    asyncio.run(create_all())
    maker = async_sessionmaker(engine, expire_on_commit=False)
    # 작업이 끝에 dispose하면 메모리 DB가 사라지므로 진짜 엔진은 여기서만 닫는다
    monkeypatch.setattr(web_db, "get_engine", lambda: AsyncMock())
    monkeypatch.setattr(web_db, "get_sessionmaker", lambda: maker)
    yield maker
    asyncio.run(engine.dispose())


def seed(
    maker: async_sessionmaker, profile_age: str | None, request_age: str | None = None
) -> UUID:
    """추천 1건: LLM 이유 1권 + 템플릿 이유 1권. `profile_age`가 None이면 프로필이 없다."""
    request_id = uuid4()

    async def go() -> None:
        async with maker() as session, session.begin():
            session.add(
                RecommendationRequest(
                    request_id=request_id,
                    age_group=request_age,
                    concern=CONCERN,
                    result_count=2,
                    latency_ms=1,
                    degraded=[],
                )
            )
            await session.flush()
            for rank, (reason, kind) in enumerate(
                [(LLM_REASON, "llm"), (TEMPLATE_REASON, "template")], start=1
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
            if profile_age is not None:
                session.add(
                    RecommendationProfile(
                        request_id=request_id, gender="female", age_group=profile_age, email=EMAIL
                    )
                )

    asyncio.run(go())
    return request_id


def texts(maker: async_sessionmaker, request_id: UUID) -> tuple:
    """(고민, 이유들, (성별, 연령대, 이메일) 또는 None)"""

    async def go() -> tuple:
        async with maker() as session:
            request = await session.get_one(RecommendationRequest, request_id)
            reasons = await session.scalars(
                select(RecommendationItem.reason)
                .where(RecommendationItem.request_id == request_id)
                .order_by(RecommendationItem.rank)
            )
            p = await session.get(RecommendationProfile, request_id)
            profile = (p.gender, p.age_group, p.email) if p else None
            return request.concern, list(reasons), profile

    return asyncio.run(go())


KEPT_TEXTS = (CONCERN, [LLM_REASON, TEMPLATE_REASON])


def test_default_only_counts(maker):
    child = seed(maker, "8")
    seed(maker, "14")

    purge_child_texts.main([])

    assert texts(maker, child) == (*KEPT_TEXTS, ("female", "8", EMAIL))


def test_apply_clears_only_child_texts(maker):
    child = seed(maker, "8")
    teen = seed(maker, "14")
    no_profile = seed(maker, None)

    counted = asyncio.run(purge_child_texts.run(apply=False))
    deleted = asyncio.run(purge_child_texts.run(apply=True))

    assert counted == deleted == ChildTexts(concerns=1, reasons=1, emails=1)
    assert texts(maker, child) == (None, [None, TEMPLATE_REASON], ("female", "8", None))
    assert texts(maker, teen) == (*KEPT_TEXTS, ("female", "14", EMAIL))
    assert texts(maker, no_profile) == (*KEPT_TEXTS, None)
    # 여러 번 실행해도 같다
    assert asyncio.run(purge_child_texts.run(apply=True)) == ChildTexts(0, 0, 0)


def test_old_requests_marked_child_without_child_profile_are_reported_not_deleted(maker, caplog):
    """고민만 받기 전(0004)에는 연령을 요청 행에 저장했다. 합의한 삭제 범위 밖이라 건수만 알린다."""
    old = seed(maker, None, request_age="8")
    seed(maker, "8", request_age="8")  # 프로필로 이미 지우는 추천은 따로 세지 않는다

    with caplog.at_level(logging.INFO):
        asyncio.run(purge_child_texts.run(apply=True))

    assert "old_request_concerns=1 old_request_reasons=1" in caplog.text
    assert texts(maker, old) == (*KEPT_TEXTS, None)


def test_logs_have_no_texts(maker, caplog):
    child = seed(maker, "8")
    with caplog.at_level(logging.INFO):
        asyncio.run(purge_child_texts.run(apply=False))
        asyncio.run(purge_child_texts.run(apply=True))
    for secret in (CONCERN, LLM_REASON, EMAIL, str(child)):
        assert secret not in caplog.text

"""POST /api/v1/recommendations/{request_id}/profile (및 구버전 /api/recommendations/{id}/profile):
저장, 추천당 1회, 입력 검증, 이메일 비로그, 앱 출시 안내 후 이메일 일괄 삭제(jobs/purge_emails).

실제 DB 대신 메모리 SQLite(aiosqlite)를 쓴다. 추천 요청 행은 SQL로 직접 넣는다.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Table, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import db as core_db
from app.core.ratelimit import RateLimiter
from app.main import app
from app.modules.web import db as web_db
from app.modules.web.db import WebBase
from app.modules.web.engagement import router as engagement_router
from app.modules.web.engagement.models import RecommendationProfile
from jobs import purge_emails

REQUEST_ID = uuid4()
EMAIL = "reader@example.com"


@pytest.fixture
def sessionmaker(monkeypatch):
    engine = core_db.make_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )

    async def create_all():
        async with engine.begin() as conn:
            await conn.run_sync(WebBase.metadata.create_all)

    asyncio.run(create_all())
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def _tx():
        async with maker() as session, session.begin():
            yield session

    monkeypatch.setattr(web_db, "get_sessionmaker", lambda: maker)
    monkeypatch.setattr(web_db, "transaction", _tx)
    yield maker
    asyncio.run(engine.dispose())


@pytest.fixture
def client(sessionmaker, monkeypatch):
    monkeypatch.setattr(engagement_router, "_limiter", RateLimiter(10_000, 60.0))
    seed(sessionmaker, REQUEST_ID)
    return TestClient(app)


def seed(maker, request_id: UUID) -> None:
    async def go():
        async with maker() as session, session.begin():
            await session.execute(
                text(
                    "insert into recommendation_request"
                    " (request_id, result_count, latency_ms, degraded)"
                    " values (:id, 3, 1, '[]')"
                ),
                {"id": request_id.hex},
            )

    asyncio.run(go())


def profiles(maker) -> list[RecommendationProfile]:
    async def go():
        async with maker() as session:
            return list((await session.execute(select(RecommendationProfile))).scalars())

    return asyncio.run(go())


def post(client, body: dict, *, request_id=REQUEST_ID, legacy=False):
    prefix = "/api" if legacy else "/api/v1"
    return client.post(f"{prefix}/recommendations/{request_id}/profile", json=body)


def test_profile_with_email_is_stored(client, sessionmaker):
    res = post(client, {"gender": "female", "ageGroup": "30", "email": f"  {EMAIL} "})
    assert res.status_code == 204
    [p] = profiles(sessionmaker)
    assert (p.request_id, p.gender, p.age_group, p.email) == (REQUEST_ID, "female", "30", EMAIL)


@pytest.mark.parametrize("email", [None, "", "   "])
def test_email_is_optional(client, sessionmaker, email):
    body = {"gender": "none", "ageGroup": "60"}
    if email is not None:
        body["email"] = email
    assert post(client, body).status_code == 204
    [p] = profiles(sessionmaker)
    assert p.email is None


def test_second_profile_is_409_and_not_changed(client, sessionmaker):
    assert post(client, {"gender": "male", "ageGroup": "20"}).status_code == 204
    res = post(client, {"gender": "female", "ageGroup": "40"})
    assert res.status_code == 409
    assert res.json() == {"error": "already_submitted"}
    [p] = profiles(sessionmaker)
    assert (p.gender, p.age_group) == ("male", "20")


def test_unknown_request_is_404(client, sessionmaker):
    res = post(client, {"gender": "male", "ageGroup": "20"}, request_id=uuid4())
    assert res.status_code == 404
    assert res.json() == {"error": "not_found"}
    assert profiles(sessionmaker) == []


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"ageGroup": "30"}, "gender"),
        ({"gender": "other", "ageGroup": "30"}, "gender"),
        ({"gender": "male"}, "ageGroup"),
        ({"gender": "male", "ageGroup": "6"}, "ageGroup"),
        ({"gender": "male", "ageGroup": "8"}, "ageGroup"),  # 초등: 웹은 만 14세 이상만(#130)
        ({"gender": "male", "ageGroup": "30", "email": "not-an-email"}, "email"),
        ({"gender": "male", "ageGroup": "30", "email": "a b@example.com"}, "email"),
        ({"gender": "male", "ageGroup": "30", "email": "a@" + "x" * 250 + ".com"}, "email"),
    ],
)
def test_invalid_input_is_400(client, sessionmaker, body, field):
    res = post(client, body)
    assert res.status_code == 400
    assert res.json() == {"error": "invalid_input", "field": field}
    assert profiles(sessionmaker) == []


def test_legacy_route_sets_deprecation_header(client, sessionmaker):
    res = post(client, {"gender": "female", "ageGroup": "14"}, legacy=True)
    assert res.status_code == 204
    assert res.headers["Deprecation"] == "true"
    assert len(profiles(sessionmaker)) == 1


def test_profile_shares_engagement_rate_limit(client, monkeypatch):
    monkeypatch.setattr(engagement_router, "_limiter", RateLimiter(1, 60.0))
    assert post(client, {"gender": "female", "ageGroup": "30"}).status_code == 204
    assert post(client, {"gender": "female", "ageGroup": "30"}).status_code == 429


def test_email_is_not_logged(client, caplog):
    # 테스트용 aiosqlite 드라이버의 DEBUG 로그는 파라미터를 찍으므로 앱 로그 수준(INFO)에서 본다.
    with caplog.at_level("INFO"):
        post(client, {"gender": "female", "ageGroup": "30", "email": EMAIL})
        post(client, {"gender": "female", "ageGroup": "30", "email": EMAIL})  # 409 경로
    assert EMAIL not in caplog.text


def test_profile_columns_are_fixed():
    table = WebBase.metadata.tables["recommendation_profile"]
    assert isinstance(table, Table)
    assert {c.name for c in table.columns} == {
        "request_id",
        "gender",
        "age_group",
        "email",
        "created_at",
    }


# ---- 앱 출시 안내 후 이메일 일괄 삭제 ----


def _add(maker, email: str | None, created_at: datetime) -> UUID:
    request_id = uuid4()
    seed(maker, request_id)

    async def go():
        async with maker() as session, session.begin():
            session.add(
                RecommendationProfile(
                    request_id=request_id, gender="none", age_group="30", email=email
                )
            )
            await session.flush()
            await session.execute(
                update(RecommendationProfile)
                .where(RecommendationProfile.request_id == request_id)
                .values(created_at=created_at)
            )

    asyncio.run(go())
    return request_id


def _purge(maker, before: datetime | None = None) -> int:
    async def go():
        async with maker() as session, session.begin():
            return await purge_emails.purge_emails(session, before)

    return asyncio.run(go())


def test_purge_emails_clears_all_emails_and_keeps_profile(sessionmaker):
    now = datetime.now(UTC)
    _add(sessionmaker, "a@example.com", now - timedelta(days=400))
    _add(sessionmaker, "b@example.com", now)
    _add(sessionmaker, None, now)

    assert _purge(sessionmaker) == 2
    rows = profiles(sessionmaker)
    assert len(rows) == 3
    assert {p.email for p in rows} == {None}
    assert {p.age_group for p in rows} == {"30"}
    assert _purge(sessionmaker) == 0  # 여러 번 실행해도 같다


def test_purge_emails_before_keeps_later_emails(sessionmaker):
    cutoff = datetime(2027, 3, 1, tzinfo=UTC)
    old = _add(sessionmaker, "old@example.com", cutoff - timedelta(days=1))
    new = _add(sessionmaker, "new@example.com", cutoff + timedelta(days=1))

    assert _purge(sessionmaker, cutoff) == 1
    emails = {p.request_id: p.email for p in profiles(sessionmaker)}
    assert emails == {old: None, new: "new@example.com"}


def test_purge_emails_before_requires_timezone():
    with pytest.raises(SystemExit):
        purge_emails.main(["--before", "2027-03-01T00:00:00"])

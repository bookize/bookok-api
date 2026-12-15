"""POST /api/v1/recommendations/{request_id}/feedback · /clicks (및 구버전 /api/feedback · /clicks):
저장 규칙, 오류 응답, 익명성, 요청 제한.

실제 DB 대신 메모리 SQLite(aiosqlite)를 쓴다. recommendations 기능을 import하지 않으려고
추천 요청·책 행은 SQL로 직접 넣는다(컬럼은 docs/02-design.md).
"""

import asyncio
import json
import logging
from collections import deque
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Table, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import db as core_db
from app.core.ratelimit import RateLimiter
from app.main import app
from app.modules.web import db as web_db
from app.modules.web.db import WebBase
from app.modules.web.engagement import repository as engagement_repository
from app.modules.web.engagement import router as engagement_router
from app.modules.web.engagement.models import RecommendationClick, RecommendationFeedback

REQUEST_ID = uuid4()
ISBN = "9791100000001"
OTHER_ISBN = "9791100000002"
NOT_RECOMMENDED = "9791100000099"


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
    asyncio.run(engine.dispose())  # 연결 스레드가 닫힌 이벤트 루프를 건드리지 않게 정리한다


@pytest.fixture
def client(sessionmaker, monkeypatch):
    monkeypatch.setattr(engagement_router, "_limiter", RateLimiter(10_000, 60.0))
    seed(sessionmaker, REQUEST_ID, [ISBN, OTHER_ISBN])
    return TestClient(app)


def seed(maker, request_id: UUID, isbns: list[str]) -> None:
    async def go():
        async with maker() as session, session.begin():
            await session.execute(
                text(
                    "insert into recommendation_request"
                    " (request_id, age_group, kdc, page_range, result_count, latency_ms, degraded)"
                    " values (:id, '30', '[]', 'any', :n, 1, '[]')"
                ),
                {"id": request_id.hex, "n": len(isbns)},  # SQLite의 Uuid는 hex 문자열로 저장된다
            )
            for rank, isbn in enumerate(isbns, start=1):
                await session.execute(
                    text(
                        "insert into recommendation_item (request_id, rank, isbn, reason_type)"
                        " values (:id, :rank, :isbn, 'template')"
                    ),
                    {"id": request_id.hex, "rank": rank, "isbn": isbn},
                )

    asyncio.run(go())


_ROW_QUERIES = {
    "recommendation_feedback": text("select * from recommendation_feedback"),
    "recommendation_click": text("select * from recommendation_click"),
}


def rows(maker, table: str) -> list[dict]:
    async def go():
        async with maker() as session:
            result = await session.execute(_ROW_QUERIES[table])
            return [dict(r) for r in result.mappings()]

    return asyncio.run(go())


def feedback(client, vote="like", *, request_id=REQUEST_ID, isbn=ISBN):
    return client.post(
        f"/api/v1/recommendations/{request_id}/feedback", json={"isbn": isbn, "vote": vote}
    )


def click(client, target="buy", *, request_id=REQUEST_ID, isbn=ISBN):
    return client.post(
        f"/api/v1/recommendations/{request_id}/clicks", json={"isbn": isbn, "target": target}
    )


def legacy_feedback(client, vote="like", *, request_id=REQUEST_ID, isbn=ISBN):
    return client.post(
        "/api/feedback", json={"requestId": str(request_id), "isbn": isbn, "vote": vote}
    )


def legacy_click(client, target="buy", *, request_id=REQUEST_ID, isbn=ISBN):
    return client.post(
        "/api/clicks", json={"requestId": str(request_id), "isbn": isbn, "target": target}
    )


# ---- 피드백 ----


@pytest.mark.parametrize("vote", ["like", "already_read", "dislike"])
def test_each_vote_is_stored(client, sessionmaker, vote):
    res = feedback(client, vote)
    assert res.status_code == 204
    assert res.content == b""
    [row] = rows(sessionmaker, "recommendation_feedback")
    assert (row["isbn"], row["vote"]) == (ISBN, vote)


def test_second_feedback_on_same_book_is_rejected_and_not_changed(client, sessionmaker):
    assert feedback(client, "like").status_code == 204
    res = feedback(client, "dislike")
    assert res.status_code == 409
    assert res.json() == {"error": "already_submitted"}
    [row] = rows(sessionmaker, "recommendation_feedback")
    assert row["vote"] == "like"  # 수정·취소 없음


def test_integrity_error_other_than_duplicate_is_not_reported_as_409(client, monkeypatch):
    """FK 위반 같은 다른 원인은 already_submitted로 둔갑하지 않고 서버 오류로 드러나야 한다."""

    async def fk_violation(*_args):
        raise IntegrityError("insert", None, Exception("FOREIGN KEY constraint failed"))

    monkeypatch.setattr(engagement_repository, "add_feedback", fk_violation)
    with pytest.raises(IntegrityError):
        TestClient(app, raise_server_exceptions=True).post(
            f"/api/v1/recommendations/{REQUEST_ID}/feedback",
            json={"isbn": ISBN, "vote": "like"},
        )


def test_postgres_unique_violation_sqlstate_is_reported_as_409(client, monkeypatch):
    class UniqueViolation(Exception):
        sqlstate = "23505"

    async def duplicate(*_args):
        raise IntegrityError("insert", None, UniqueViolation("duplicate key value"))

    monkeypatch.setattr(engagement_repository, "add_feedback", duplicate)
    assert feedback(client).status_code == 409


def test_feedback_is_per_book(client, sessionmaker):
    assert feedback(client, "like", isbn=ISBN).status_code == 204
    assert feedback(client, "dislike", isbn=OTHER_ISBN).status_code == 204
    assert len(rows(sessionmaker, "recommendation_feedback")) == 2


def test_feedback_for_unknown_request_or_book_is_404(client, sessionmaker):
    for res in (feedback(client, request_id=uuid4()), feedback(client, isbn=NOT_RECOMMENDED)):
        assert res.status_code == 404
        assert res.json() == {"error": "not_found"}
    assert rows(sessionmaker, "recommendation_feedback") == []


# ---- 클릭 ----


def test_click_twice_records_two_rows(client, sessionmaker):
    assert click(client).status_code == 204
    assert click(client).status_code == 204
    clicks = rows(sessionmaker, "recommendation_click")
    assert len(clicks) == 2
    assert {(c["request_id"], c["isbn"], c["target"]) for c in clicks} == {
        (REQUEST_ID.hex, ISBN, "buy")
    }


def test_click_for_unknown_request_or_book_is_404(client, sessionmaker):
    for res in (click(client, request_id=uuid4()), click(client, isbn=NOT_RECOMMENDED)):
        assert res.status_code == 404
        assert res.json() == {"error": "not_found"}
    assert rows(sessionmaker, "recommendation_click") == []


def beacon(client, body: str, content_type="text/plain;charset=UTF-8", *, request_id=REQUEST_ID):
    return client.post(
        f"/api/v1/recommendations/{request_id}/clicks",
        content=body,
        headers={"content-type": content_type},
    )


def legacy_beacon(client, body: str, content_type="text/plain;charset=UTF-8"):
    return client.post("/api/clicks", content=body, headers={"content-type": content_type})


def test_click_accepts_send_beacon_text_plain(client, sessionmaker):
    """sendBeacon(url, JSON.stringify(...))는 text/plain으로 간다. 이걸 거절하면 클릭이 유실된다."""
    body = json.dumps({"isbn": ISBN, "target": "buy"})
    for content_type in ("text/plain;charset=UTF-8", "text/plain", "TEXT/PLAIN; charset=utf-8"):
        assert beacon(client, body, content_type).status_code == 204
    assert len(rows(sessionmaker, "recommendation_click")) == 3


def test_click_text_plain_still_validates(client, sessionmaker):
    bad_target = json.dumps({"isbn": ISBN, "target": "library"})
    res = beacon(client, bad_target)
    assert (res.status_code, res.json()["field"]) == (400, "target")
    assert beacon(client, "not json").status_code == 400
    unknown = json.dumps({"isbn": ISBN, "target": "buy"})
    assert beacon(client, unknown, request_id=uuid4()).status_code == 404
    assert rows(sessionmaker, "recommendation_click") == []


def test_click_text_plain_counts_toward_rate_limit(client, monkeypatch):
    monkeypatch.setattr(engagement_router, "_limiter", RateLimiter(1, 60.0))
    body = json.dumps({"isbn": ISBN, "target": "buy"})
    assert beacon(client, body).status_code == 204
    assert beacon(client, body).status_code == 429


def test_only_clicks_accept_text_plain_and_other_types_stay_rejected(client):
    body = json.dumps({"isbn": ISBN, "vote": "like"})
    res = client.post(
        f"/api/v1/recommendations/{REQUEST_ID}/feedback",
        content=body,
        headers={"content-type": "text/plain;charset=UTF-8"},
    )
    assert res.status_code == 400  # 피드백은 fetch로 보내므로 application/json만 받는다
    form = client.post(
        f"/api/v1/recommendations/{REQUEST_ID}/clicks",
        content="a=b",
        headers={"content-type": "text/csv"},
    )
    assert form.status_code == 400


# ---- 입력 검증 ----


@pytest.mark.parametrize(
    ("call", "field"),
    [
        (lambda c: feedback(c, "love"), "vote"),
        (lambda c: feedback(c, "up"), "vote"),  # 옛 값
        (lambda c: feedback(c, isbn="123"), "isbn"),
        (lambda c: feedback(c, isbn="97911000000ab"), "isbn"),
        (
            lambda c: c.post(
                "/api/v1/recommendations/nope/feedback", json={"isbn": ISBN, "vote": "like"}
            ),
            "request_id",
        ),
        (lambda c: click(c, "library"), "target"),  # 이번 범위는 buy만
        (lambda c: click(c, "x"), "target"),
        (lambda c: click(c, isbn="123"), "isbn"),
        (
            lambda c: c.post(
                "/api/v1/recommendations/nope/clicks", json={"isbn": ISBN, "target": "buy"}
            ),
            "request_id",
        ),
        (
            lambda c: c.post(
                "/api/clicks", json={"requestId": "nope", "isbn": ISBN, "target": "buy"}
            ),
            "requestId",
        ),
        (lambda c: c.post("/api/feedback", json={"isbn": ISBN, "vote": "like"}), "requestId"),
    ],
)
def test_invalid_input_is_400(client, call, field):
    res = call(client)
    assert res.status_code == 400
    assert res.json()["error"] == "invalid_input"
    assert res.json()["field"] == field


# ---- 구버전(/api/feedback, /api/clicks) 호환 및 Deprecation 헤더 ----


def test_legacy_feedback_sets_deprecation_and_parity(client, sessionmaker):
    ok = legacy_feedback(client, "like")
    assert ok.status_code == 204
    assert ok.headers["Deprecation"] == "true"

    dup = legacy_feedback(client, "dislike")
    assert dup.status_code == 409
    assert dup.headers["Deprecation"] == "true"
    assert dup.json() == {"error": "already_submitted"}

    missing = legacy_feedback(client, request_id=uuid4())
    assert missing.status_code == 404
    assert missing.headers["Deprecation"] == "true"
    assert missing.json() == {"error": "not_found"}

    [row] = rows(sessionmaker, "recommendation_feedback")
    assert (row["isbn"], row["vote"]) == (ISBN, "like")


def test_legacy_clicks_including_text_plain_beacon_set_deprecation(client, sessionmaker):
    res = legacy_click(client)
    assert res.status_code == 204
    assert res.headers["Deprecation"] == "true"

    body = json.dumps({"requestId": str(REQUEST_ID), "isbn": ISBN, "target": "buy"})
    beacon_res = legacy_beacon(client, body, "text/plain;charset=UTF-8")
    assert beacon_res.status_code == 204
    assert beacon_res.headers["Deprecation"] == "true"

    missing = legacy_click(client, request_id=uuid4())
    assert missing.status_code == 404
    assert missing.headers["Deprecation"] == "true"
    assert len(rows(sessionmaker, "recommendation_click")) == 2


def test_legacy_and_v1_share_rate_limiter(client, monkeypatch):
    monkeypatch.setattr(engagement_router, "_limiter", RateLimiter(2, 60.0))
    assert feedback(client, "like", isbn=ISBN).status_code == 204
    assert legacy_click(client).status_code == 204
    assert click(client).status_code == 429
    assert legacy_feedback(client, "like", isbn=OTHER_ISBN).status_code == 429


# ---- 익명성 ----


def test_stored_columns_have_no_ip_or_user_identifier():
    feedback_table = RecommendationFeedback.__table__
    click_table = RecommendationClick.__table__
    assert isinstance(feedback_table, Table)
    assert isinstance(click_table, Table)
    assert {c.name for c in feedback_table.columns} == {"request_id", "isbn", "vote", "created_at"}
    assert {c.name for c in click_table.columns} == {
        "click_id",
        "request_id",
        "isbn",
        "target",
        "created_at",
    }


def test_client_ip_is_not_logged(client, caplog):
    caplog.set_level("DEBUG")
    ip_client = TestClient(app, client=("203.0.113.7", 50000))
    feedback(ip_client)
    click(ip_client)
    assert "203.0.113.7" not in caplog.text


def test_uvicorn_access_log_does_not_contain_client_ip(caplog):
    """uvicorn은 기본으로 클라이언트 주소를 access log에 남긴다. 앱이 뜨면 그 자리가 가려진다."""
    caplog.set_level("INFO")
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "203.0.113.7:50000", "POST", "/api/feedback", "1.1", 204
    )
    assert "203.0.113.7" not in caplog.text
    assert 'POST /api/feedback HTTP/1.1" 204' in caplog.text  # 경로·상태 코드는 그대로 남는다


# ---- 요청 제한 ----


def test_rate_limit_returns_429_per_ip(client, sessionmaker, monkeypatch):
    monkeypatch.setattr(engagement_router, "_limiter", RateLimiter(2, 60.0))
    a = TestClient(app, client=("203.0.113.1", 1111))
    b = TestClient(app, client=("203.0.113.2", 2222))
    assert click(a).status_code == 204
    assert click(a).status_code == 204
    limited = click(a)
    assert limited.status_code == 429
    assert limited.json() == {"error": "rate_limited"}
    assert feedback(a).status_code == 429  # 피드백·클릭이 한 IP의 한도를 함께 쓴다
    assert click(b).status_code == 204  # 다른 IP는 영향 없음
    assert len(rows(sessionmaker, "recommendation_click")) == 3  # 제한된 요청은 저장하지 않는다


def test_requests_failing_validation_count_toward_the_limit(client, monkeypatch):
    monkeypatch.setattr(engagement_router, "_limiter", RateLimiter(2, 60.0))
    assert feedback(client, "love").status_code == 400
    assert click(client, "library").status_code == 400
    # 한도를 검증 실패 요청이 다 썼으므로, 올바른 요청도 잘못된 요청도 429다
    assert click(client).status_code == 429
    assert feedback(client, "love").status_code == 429


# ---- 요청 제한기 ----


def test_limiter_allows_again_after_window_and_forgets_idle_keys():
    now = [0.0]
    limiter = RateLimiter(2, 10.0, clock=lambda: now[0])
    assert [limiter.allow("ip") for _ in range(3)] == [True, True, False]
    now[0] = 10.0
    assert limiter.allow("ip") is True
    now[0] = 100.0
    limiter.allow("other")
    assert "ip" not in limiter._hits  # 윈도우가 지난 IP 기록은 지워 메모리가 늘지 않는다


def test_limiter_request_cost_does_not_grow_with_number_of_ips():
    """다른 IP의 기록은 요청마다 훑지 않는다(윈도우마다 한 번만 쓸어낸다)."""
    now = [0.0]
    limiter = RateLimiter(2, 10.0, clock=lambda: now[0])
    scans = 0

    class CountingDict(dict):
        def items(self):
            nonlocal scans
            scans += 1
            return super().items()

    limiter._hits = CountingDict({f"ip{i}": deque([0.0]) for i in range(1000)})
    now[0] = 5.0  # 윈도우 안: 한 key만 처리하고 전체를 훑지 않는다
    for _ in range(50):
        limiter.allow("new-ip")
    assert scans == 0
    now[0] = 10.0  # 윈도우가 지나면 한 번 쓸어내 지난 IP를 지운다
    limiter.allow("new-ip")
    assert scans == 1
    assert list(limiter._hits) == ["new-ip"]

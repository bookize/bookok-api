"""로그인 회원 기준 호출 제한(app/core/ratelimit.py `user_rate_limit`, 09 문서 7장)."""

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core import ratelimit
from app.core.auth import CurrentUser
from app.core.errors import RateLimited, register_error_handlers
from app.core.ratelimit import KST, UserLimit, user_rate_limit
from tests.auth_tokens import firebase_token


class Clock:
    def __init__(self, wall: datetime):
        self.wall = wall
        self.mono = 0.0

    def advance(self, seconds: float) -> None:
        self.wall += timedelta(seconds=seconds)
        self.mono += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 12, 12, 23, 0, tzinfo=KST))


def window(clock: Clock, max_calls: int = 3, period: float = 600) -> UserLimit:
    return UserLimit(max_calls, period, wall=lambda: clock.wall, clock=lambda: clock.mono)


class TestWindow:
    def test_blocks_after_limit_and_tells_wait(self, clock):
        limit = window(clock)
        for _ in range(3):
            limit.acquire("u1")
        with pytest.raises(RateLimited) as err:
            limit.acquire("u1")
        assert err.value.reason == "minute"
        assert err.value.retry_after == pytest.approx(600)

    def test_rejected_calls_are_not_counted(self, clock):
        limit = window(clock, max_calls=1, period=60)
        limit.acquire("u1")
        clock.advance(30)
        with pytest.raises(RateLimited):
            limit.acquire("u1")
        clock.advance(31)  # 첫 호출로부터 61초: 거절된 호출은 세지 않았으므로 다시 받는다
        limit.acquire("u1")

    def test_counts_each_member_separately(self, clock):
        limit = window(clock, max_calls=1)
        limit.acquire("u1")
        limit.acquire("u2")
        with pytest.raises(RateLimited):
            limit.acquire("u1")


class TestDaily:
    def test_resets_at_kst_midnight(self, clock):
        limit = window(clock, max_calls=2, period=86400)
        limit.acquire("u1")
        limit.acquire("u1")
        with pytest.raises(RateLimited) as err:
            limit.acquire("u1")
        assert err.value.reason == "daily"
        assert err.value.retry_after == pytest.approx(3600)  # 23:00 → 자정
        clock.advance(3601)
        limit.acquire("u1")


@pytest.mark.parametrize(("max_calls", "period"), [(0, 60), (1, 0), (1, 86401)])
def test_rejects_bad_values(max_calls, period):
    with pytest.raises(ValueError, match="max_calls"):
        UserLimit(max_calls, period)


def test_same_name_shares_counter_and_must_match(monkeypatch):
    monkeypatch.setattr(ratelimit, "_user_limits", {})
    user_rate_limit("shared", 5, 60)
    user_rate_limit("shared", 5, 60)  # 같은 값이면 같은 카운터
    assert list(ratelimit._user_limits) == ["shared"]
    with pytest.raises(ValueError, match="already defined"):
        user_rate_limit("shared", 6, 60)


@pytest.fixture
def api(monkeypatch, auth_settings, memory_db) -> TestClient:
    monkeypatch.setattr(ratelimit, "_user_limits", {})
    app = FastAPI()
    register_error_handlers(app)

    @app.post("/limited", dependencies=[Depends(user_rate_limit("test", 2, 600))])
    async def limited(user: CurrentUser) -> dict[str, str]:
        return {"ok": "yes"}

    return TestClient(app)


def auth(uid: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {firebase_token(uid)}"}


def test_endpoint_returns_429_with_retry_after(api):
    me = auth(f"uid{uuid4().hex[:8]}")
    assert api.post("/limited", headers=me).status_code == 200
    assert api.post("/limited", headers=me).status_code == 200
    resp = api.post("/limited", headers=me)
    assert resp.status_code == 429
    assert resp.json() == {"error": "rate_limited", "reason": "minute"}
    assert 0 < int(resp.headers["Retry-After"]) <= 600
    # 다른 회원은 따로 센다
    assert api.post("/limited", headers=auth(f"uid{uuid4().hex[:8]}")).status_code == 200


def test_unauthenticated_requests_are_rejected_and_not_counted(api):
    for _ in range(3):
        assert api.post("/limited").status_code == 401
    me = auth(f"uid{uuid4().hex[:8]}")
    assert api.post("/limited", headers=me).status_code == 200

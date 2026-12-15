from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.errors import RateLimited
from app.main import app
from app.modules.web.recommendations import router, service
from app.modules.web.recommendations.quota import KST, RecommendQuota
from app.modules.web.recommendations.schemas import RecommendResponse

PAYLOAD = {"ageGroup": "30", "kdc": ["1"], "pageRange": "any", "concern": "이직 고민"}
SID = "3f1c2e7a-1b2c-4d3e-8f90-123456789abc"


class Clock:
    """벽시계(한국 시간)와 단조 시계를 함께 움직인다."""

    def __init__(self, start: datetime):
        self.now = start
        self.mono = 0.0

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)
        self.mono += seconds


@pytest.fixture
def clock():
    return Clock(datetime(2026, 12, 10, 12, 0, tzinfo=KST))


def make_quota(clock: Clock, **limits) -> RecommendQuota:
    return RecommendQuota(wall=lambda: clock.now, clock=lambda: clock.mono, **limits)


def reason(quota: RecommendQuota, ip: str, sid: str | None = None) -> str | None:
    try:
        quota.acquire(ip, sid)
    except RateLimited as exc:
        return exc.reason
    return None


# ---- 제한 규칙 ----


def test_three_per_minute_per_ip(clock):
    quota = make_quota(clock)
    assert [reason(quota, "1.1.1.1") for _ in range(4)] == [None, None, None, "minute"]
    assert reason(quota, "2.2.2.2") is None  # 다른 IP는 영향 없음
    clock.advance(60)
    assert reason(quota, "1.1.1.1") is None


def test_ten_per_day_per_ip_resets_at_kst_midnight(clock):
    quota = make_quota(clock)
    for _ in range(10):
        assert reason(quota, "1.1.1.1") is None
        clock.advance(60)
    assert reason(quota, "1.1.1.1") == "daily"

    clock.now = datetime(2026, 12, 10, 23, 59, 59, tzinfo=KST)
    assert reason(quota, "1.1.1.1") == "daily"
    clock.now = datetime(2026, 12, 11, 0, 0, tzinfo=KST)
    assert reason(quota, "1.1.1.1") is None


def test_day_boundary_uses_kst_even_if_clock_is_utc(clock):
    quota = make_quota(clock, per_key_daily=1)
    clock.now = datetime(2026, 12, 10, 14, 59, tzinfo=UTC)  # KST 10일 23:59
    assert reason(quota, "1.1.1.1") is None
    clock.now = datetime(2026, 12, 10, 15, 1, tzinfo=UTC)  # KST 11일 00:01
    clock.mono += 120
    assert reason(quota, "1.1.1.1") is None


def test_session_is_limited_even_when_ip_changes(clock):
    """세션 한도: 같은 브라우저가 IP를 바꿔도(모바일↔와이파이) 막는다."""
    quota = make_quota(clock)
    assert [reason(quota, f"10.0.0.{i}", SID) for i in range(4)] == [None, None, None, "minute"]


def test_ip_is_limited_even_when_session_changes(clock):
    """IP 한도: 세션 ID를 바꿔 보내도 막는다."""
    quota = make_quota(clock)
    assert [reason(quota, "1.1.1.1", f"session-{i:04d}") for i in range(4)] == [
        None,
        None,
        None,
        "minute",
    ]


def test_ipv6_addresses_in_one_slash64_share_the_limit(clock):
    """IPv6는 /64 대역 하나를 한 사용자로 센다. 대역 안에서 주소를 바꿔도 우회할 수 없다."""
    quota = make_quota(clock)
    got = [reason(quota, f"2001:db8:1:2::{i:x}") for i in range(4)]
    assert got == [None, None, None, "minute"]
    assert reason(quota, "2001:db8:1:3::1") is None  # 다른 대역은 따로


def test_global_daily_limit(clock):
    quota = make_quota(clock, global_daily=5)
    for i in range(5):
        assert reason(quota, f"10.0.0.{i}") is None
    assert reason(quota, "10.0.0.99") == "global"


def test_rejected_requests_are_not_counted(clock):
    """한 key에서 막혀도 다른 key의 한도와 전체 한도는 쓰지 않는다."""
    quota = make_quota(clock, global_daily=3)
    for _ in range(3):
        assert reason(quota, "1.1.1.1", SID) is None
    for _ in range(5):
        assert reason(quota, "2.2.2.2", SID) == "global"
    clock.now += timedelta(days=1)
    clock.mono += 60
    for _ in range(3):  # 막힌 요청이 2.2.2.2의 1분 한도를 쓰지 않았다
        assert reason(quota, "2.2.2.2") is None


def test_retry_after(clock):
    quota = make_quota(clock, per_key_daily=4)
    for _ in range(3):
        quota.acquire("1.1.1.1", None)
    clock.advance(20)
    with pytest.raises(RateLimited) as minute:
        quota.acquire("1.1.1.1", None)
    assert minute.value.retry_after == pytest.approx(40)

    clock.advance(40)
    quota.acquire("1.1.1.1", None)
    with pytest.raises(RateLimited) as daily:
        quota.acquire("1.1.1.1", None)
    midnight = datetime(2026, 12, 11, tzinfo=KST)
    assert daily.value.retry_after == pytest.approx((midnight - clock.now).total_seconds())


# ---- 라우터 ----


@pytest.fixture
def fake_recommend(monkeypatch):
    calls = []

    async def recommend(req):
        calls.append(req)
        return RecommendResponse(
            request_id="6f1c2e7a-1b2c-4d3e-8f90-123456789abc", concern_applied=True, items=[]
        )

    monkeypatch.setattr(service, "recommend", recommend)
    return calls


def test_router_returns_429_with_reason_and_retry_after(monkeypatch, clock, fake_recommend):
    monkeypatch.setattr(router, "_quota", make_quota(clock))
    client = TestClient(app)
    codes = [client.post("/api/v1/recommendations", json=PAYLOAD).status_code for _ in range(3)]
    assert codes == [200, 200, 200]
    limited = client.post("/api/v1/recommendations", json=PAYLOAD)
    assert limited.status_code == 429
    assert limited.json() == {"error": "rate_limited", "reason": "minute"}
    assert limited.headers["retry-after"] == "60"
    assert len(fake_recommend) == 3  # 제한된 요청은 추천을 만들지 않는다


def test_legacy_and_v1_recommendations_share_quota(monkeypatch, clock, fake_recommend):
    monkeypatch.setattr(router, "_quota", make_quota(clock))
    client = TestClient(app)
    assert client.post("/api/v1/recommendations", json=PAYLOAD).status_code == 200
    assert client.post("/api/v1/recommendations", json=PAYLOAD).status_code == 200
    legacy = client.post("/api/recommendations", json=PAYLOAD)
    assert legacy.status_code == 200
    assert legacy.headers["Deprecation"] == "true"
    assert client.post("/api/v1/recommendations", json=PAYLOAD).status_code == 429
    assert client.post("/api/recommendations", json=PAYLOAD).status_code == 429
    assert len(fake_recommend) == 3


def test_invalid_input_does_not_use_the_limit(monkeypatch, clock, fake_recommend):
    monkeypatch.setattr(router, "_quota", make_quota(clock))
    client = TestClient(app)
    for _ in range(5):
        bad = client.post("/api/v1/recommendations", json={**PAYLOAD, "concern": ""})
        assert bad.status_code == 400
    assert client.post("/api/v1/recommendations", json=PAYLOAD).status_code == 200


def test_session_header_is_validated(fake_recommend):
    client = TestClient(app)
    ok = client.post("/api/v1/recommendations", json=PAYLOAD, headers={"X-Session-Id": SID})
    assert ok.status_code == 200
    bad = client.post("/api/v1/recommendations", json=PAYLOAD, headers={"X-Session-Id": "x y"})
    assert bad.status_code == 400
    assert bad.json() == {"error": "invalid_input", "field": "X-Session-Id"}


def test_router_limits_by_forwarded_ip_behind_cloud_run(monkeypatch, clock, fake_recommend):
    """Cloud Run 뒤(믿는 프록시 1개): 맨 오른쪽 값이 사용자 IP. 왼쪽 값을 바꿔도 우회할 수 없다."""
    monkeypatch.setattr(router, "_quota", make_quota(clock))
    monkeypatch.setattr("app.core.client_ip.settings.trusted_proxy_hops", 1)
    client = TestClient(app)

    def post(xff: str) -> int:
        headers = {"X-Forwarded-For": xff}
        return client.post("/api/v1/recommendations", json=PAYLOAD, headers=headers).status_code

    assert [post(f"9.9.9.{i}, 203.0.113.1") for i in range(4)] == [200, 200, 200, 429]
    assert post("203.0.113.2") == 200  # 다른 사용자는 영향 없음

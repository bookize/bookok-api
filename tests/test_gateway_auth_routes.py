"""/api/* 네 엔드포인트가 모두 게이트웨이 공유 시크릿을 요구하고, 검사가 맨 먼저 돈다."""

import pytest
from fastapi.testclient import TestClient

from app.core.auth import GATEWAY_HEADER
from app.features.engagement import router as engagement_router
from app.features.engagement.ratelimit import RateLimiter
from app.features.recommendations import service as recommendations_service
from app.main import app

ISBN = "9791162544327"

# 시크릿이 맞으면 입력 검증(400)까지 가도록, 서비스를 부르기 전에 실패하는 입력을 쓴다.
ROUTES = [
    pytest.param("post", "/api/recommendations", {"json": {}}, id="recommendations"),
    pytest.param(
        "get", f"/api/books/{ISBN}/libraries", {"params": {"region": "00000"}}, id="libraries"
    ),
    pytest.param("post", "/api/feedback", {"json": {}}, id="feedback"),
    pytest.param("post", "/api/clicks", {"json": {}}, id="clicks"),
]


def client_with(header: str | None) -> TestClient:
    client = TestClient(app)
    del client.headers[GATEWAY_HEADER]
    if header is not None:
        client.headers[GATEWAY_HEADER] = header
    return client


@pytest.mark.parametrize(("method", "path", "kwargs"), ROUTES)
def test_rejects_requests_without_the_secret(method, path, kwargs):
    res = getattr(client_with(None), method)(path, **kwargs)

    assert res.status_code == 401
    assert res.json() == {"error": "unauthorized"}


@pytest.mark.parametrize(("method", "path", "kwargs"), ROUTES)
def test_rejects_requests_with_a_wrong_secret(method, path, kwargs):
    res = getattr(client_with("wrong"), method)(path, **kwargs)

    assert res.status_code == 401
    assert res.json() == {"error": "unauthorized"}


@pytest.mark.parametrize(("method", "path", "kwargs"), ROUTES)
def test_correct_secret_reaches_input_validation(method, path, kwargs):
    res = getattr(TestClient(app), method)(path, **kwargs)

    assert res.status_code == 400
    assert res.json()["error"] == "invalid_input"


def test_auth_is_checked_before_input_validation():
    """시크릿이 없으면 입력이 틀려도 400이 아니라 401이다."""
    res = client_with(None).get("/api/books/not-an-isbn/libraries", params={"region": "x"})

    assert res.status_code == 401


def test_rejected_request_never_reaches_the_service(monkeypatch):
    async def must_not_run(*args, **kwargs):
        raise AssertionError("service must not run for an unauthenticated request")

    monkeypatch.setattr(recommendations_service, "recommend", must_not_run)
    body = {"ageGroup": "30", "kdc": ["1"], "pageRange": "any", "concern": "고민"}

    res = client_with(None).post("/api/recommendations", json=body)

    assert res.status_code == 401


def test_gateway_authenticated_requests_skip_the_ip_rate_limit(monkeypatch):
    """시크릿이 맞는 요청은 IP 제한을 건너뛴다(게이트웨이 뒤에서는 모두 한 IP로 보인다)."""
    limiter = RateLimiter(1, 60.0)
    monkeypatch.setattr(engagement_router, "_limiter", limiter)
    authed = TestClient(app)

    statuses = [authed.post("/api/feedback", json={}).status_code for _ in range(5)]

    assert statuses == [400] * 5  # 한도(1회)를 넘어도 429가 없다
    assert limiter._hits == {}  # 제한기에 기록조차 하지 않는다


def test_rejected_requests_do_not_use_the_ip_rate_limit_either(monkeypatch):
    limiter = RateLimiter(1, 60.0)
    monkeypatch.setattr(engagement_router, "_limiter", limiter)
    anonymous = client_with(None)

    statuses = [anonymous.post("/api/feedback", json={}).status_code for _ in range(5)]

    assert statuses == [401] * 5
    assert limiter._hits == {}

"""Supabase Auth 계정 삭제(전환기). Auth Admin API를 MockTransport로 바꿔 끼운다."""

import asyncio
from uuid import uuid4

import httpx
import pytest

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.supabase import admin

URL = "https://test-ref.supabase.co"


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(settings, "supabase_url", URL + "/")
    monkeypatch.setattr(settings, "supabase_service_role_key", "sb_secret_test")


def use(monkeypatch, response) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(admin, "_transport", httpx.MockTransport(handler))
    return seen


def test_deletes_auth_user(monkeypatch):
    user_id = uuid4()
    seen = use(monkeypatch, httpx.Response(200, json={}))
    asyncio.run(admin.delete_auth_user(user_id))
    (req,) = seen
    assert req.method == "DELETE"
    assert str(req.url) == f"{URL}/auth/v1/admin/users/{user_id}"
    assert req.headers["apikey"] == "sb_secret_test"
    assert "Authorization" not in req.headers


def test_legacy_jwt_key_also_goes_in_authorization(monkeypatch):
    monkeypatch.setattr(settings, "supabase_service_role_key", "eyJlegacy")
    seen = use(monkeypatch, httpx.Response(200, json={}))
    asyncio.run(admin.delete_auth_user(uuid4()))
    assert seen[0].headers["Authorization"] == "Bearer eyJlegacy"


@pytest.mark.parametrize(
    "body",
    [
        {"code": 404, "error_code": "user_not_found", "msg": "User not found"},
        {"msg": "User not found"},
    ],
)
def test_already_deleted_counts_as_success(monkeypatch, body):
    use(monkeypatch, httpx.Response(404, json=body))
    asyncio.run(admin.delete_auth_user(uuid4()))


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404, text="<html>not found</html>"),  # 주소가 틀렸다
        httpx.Response(401, json={"msg": "invalid key"}),
        httpx.Response(500, json={"msg": "Database error deleting user"}),  # 외래 키 등
        httpx.ConnectError("down"),
    ],
    ids=["wrong-url", "bad-key", "db-error", "network"],
)
def test_failures_are_upstream(monkeypatch, response):
    use(monkeypatch, response)
    with pytest.raises(UpstreamUnavailable) as err:
        asyncio.run(admin.delete_auth_user(uuid4()))
    assert err.value.source == "supabase"


@pytest.mark.parametrize("missing", ["supabase_url", "supabase_service_role_key"])
def test_not_configured_makes_no_request(monkeypatch, missing):
    monkeypatch.setattr(settings, missing, None)
    seen = use(monkeypatch, httpx.Response(200, json={}))
    with pytest.raises(UpstreamUnavailable):
        asyncio.run(admin.delete_auth_user(uuid4()))
    assert seen == []

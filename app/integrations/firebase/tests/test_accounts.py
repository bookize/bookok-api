"""Firebase 계정 삭제. 메타데이터 서버와 Identity Toolkit을 MockTransport로 바꿔 끼운다."""

import asyncio
import json

import httpx
import pytest

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.firebase import accounts


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(settings, "firebase_project_id", "test-project")
    monkeypatch.setattr(accounts, "_token", None)


def use(monkeypatch, delete_response, token_response=None) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if str(request.url) == accounts.METADATA_TOKEN_URL:
            return token_response or httpx.Response(
                200, json={"access_token": "sa-token", "expires_in": 3599}
            )
        return delete_response(request) if callable(delete_response) else delete_response

    monkeypatch.setattr(accounts, "_transport", httpx.MockTransport(handler))
    return seen


def delete(uid: str = "uid-1") -> None:
    asyncio.run(accounts.delete_account(uid))


def test_deletes_with_service_account_token(monkeypatch):
    seen = use(monkeypatch, httpx.Response(200, json={"kind": "x"}))
    delete("uid-1")
    token_req, delete_req = seen
    assert token_req.headers["Metadata-Flavor"] == "Google"
    assert str(delete_req.url) == (
        "https://identitytoolkit.googleapis.com/v1/projects/test-project/accounts:delete"
    )
    assert delete_req.headers["Authorization"] == "Bearer sa-token"
    assert json.loads(delete_req.content) == {"localId": "uid-1"}


def test_reuses_token_until_it_expires(monkeypatch):
    seen = use(monkeypatch, httpx.Response(200, json={}))
    delete("a")
    delete("b")
    assert [str(r.url) for r in seen].count(accounts.METADATA_TOKEN_URL) == 1


def test_already_deleted_counts_as_success(monkeypatch):
    use(monkeypatch, httpx.Response(400, json={"error": {"message": "USER_NOT_FOUND"}}))
    delete()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(403, json={"error": {"message": "PERMISSION_DENIED"}}),
        httpx.Response(500, text="oops"),
        httpx.Response(400, json={"error": {"message": "INVALID_ID_TOKEN"}}),
    ],
    ids=["no-permission", "server-error", "other-400"],
)
def test_failures_are_upstream(monkeypatch, response):
    use(monkeypatch, response)
    with pytest.raises(UpstreamUnavailable) as err:
        delete()
    assert err.value.source == "firebase"


def test_network_error_is_upstream(monkeypatch):
    def boom(request):
        raise httpx.ConnectError("down", request=request)

    use(monkeypatch, boom)
    with pytest.raises(UpstreamUnavailable):
        delete()


@pytest.mark.parametrize(
    "token_response",
    [httpx.Response(404), httpx.Response(200, json={"nope": 1}), httpx.Response(200, text="x")],
    ids=["no-metadata-server", "no-token", "not-json"],
)
def test_token_failures_are_upstream(monkeypatch, token_response):
    seen = use(monkeypatch, httpx.Response(200, json={}), token_response)
    with pytest.raises(UpstreamUnavailable):
        delete()
    assert len(seen) == 1  # 삭제는 부르지 않았다


def test_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "firebase_project_id", None)
    seen = use(monkeypatch, httpx.Response(200, json={}))
    with pytest.raises(UpstreamUnavailable):
        delete()
    assert seen == []

"""연결된 Firebase 계정 찾기·만들기와 커스텀 토큰 서명. Google API는 MockTransport로 바꾼다."""

import asyncio
import json
import time

import httpx
import pytest

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.firebase import accounts, custom_token

BASE = "https://identitytoolkit.googleapis.com/v1/projects/test-project/accounts"
SA = "api@test-project.iam.gserviceaccount.com"
SIGN_URL = f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{SA}:signJwt"


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(settings, "firebase_project_id", "test-project")
    monkeypatch.setattr(accounts, "_token", ("sa-token", float("inf")))
    monkeypatch.setattr(custom_token, "_email", None)


def use(monkeypatch, responses: dict[str, httpx.Response]) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return responses[str(request.url)]

    monkeypatch.setattr(accounts, "_transport", httpx.MockTransport(handler))
    return seen


def linked(uid: str, raw_id: str = "44", **extra) -> dict:
    return {
        "localId": uid,
        "providerUserInfo": [{"providerId": "oidc.kakao", "rawId": raw_id}],
        **extra,
    }


def find():
    return asyncio.run(accounts.find_linked_account("oidc.kakao", "44"))


def test_finds_account_by_provider_and_raw_id(monkeypatch):
    seen = use(monkeypatch, {f"{BASE}:lookup": httpx.Response(200, json={"users": [linked("u1")]})})
    assert find() == accounts.LinkedAccount(uid="u1", disabled=False)
    assert json.loads(seen[0].content) == {
        "federatedUserId": [{"providerId": "oidc.kakao", "rawId": "44"}]
    }
    assert seen[0].headers["Authorization"] == "Bearer sa-token"


def test_reports_disabled_account(monkeypatch):
    body = {"users": [linked("u1", disabled=True)]}
    use(monkeypatch, {f"{BASE}:lookup": httpx.Response(200, json=body)})
    account = find()
    assert account is not None
    assert account.disabled


def test_no_account(monkeypatch):
    use(monkeypatch, {f"{BASE}:lookup": httpx.Response(200, json={"kind": "x"})})
    assert find() is None


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"users": [linked("u1", raw_id="55")]}),  # 다른 사람의 계정
        httpx.Response(200, json={"users": "x"}),
        httpx.Response(200, text="not json"),
        httpx.Response(403, json={"error": {"message": "PERMISSION_DENIED 44"}}),
    ],
    ids=["other-member", "bad-shape", "not-json", "no-permission"],
)
def test_unusable_lookup_is_upstream(monkeypatch, response):
    use(monkeypatch, {f"{BASE}:lookup": response})
    with pytest.raises(UpstreamUnavailable) as err:
        find()
    assert err.value.source == "firebase"
    assert "44" not in str(err.value)


def create():
    asyncio.run(accounts.create_linked_account("new-uid", "oidc.kakao", "44"))


def test_creates_linked_account_without_email_or_overwrite(monkeypatch):
    seen = use(monkeypatch, {f"{BASE}:batchCreate": httpx.Response(200, json={})})
    create()
    body = json.loads(seen[0].content)
    (user,) = body.pop("users")
    assert body == {"sanityCheck": True, "allowOverwrite": False}
    assert abs(int(user.pop("createdAt")) / 1000 - time.time()) < 60
    assert user == {
        "localId": "new-uid",
        "providerUserInfo": [{"providerId": "oidc.kakao", "rawId": "44"}],
    }


def test_create_conflict_is_left_to_the_next_lookup(monkeypatch):
    conflict = {"error": [{"index": 0, "message": "DUPLICATE_LOCAL_ID"}]}
    use(monkeypatch, {f"{BASE}:batchCreate": httpx.Response(200, json=conflict)})
    create()


def test_create_failure_is_upstream(monkeypatch):
    use(monkeypatch, {f"{BASE}:batchCreate": httpx.Response(500, text="44")})
    with pytest.raises(UpstreamUnavailable):
        create()


def sign_responses(sign: httpx.Response) -> dict[str, httpx.Response]:
    return {custom_token.METADATA_EMAIL_URL: httpx.Response(200, text=SA), SIGN_URL: sign}


def issue() -> str:
    return asyncio.run(custom_token.issue("u1"))


def test_signs_custom_token_with_iam(monkeypatch):
    seen = use(monkeypatch, sign_responses(httpx.Response(200, json={"signedJwt": "signed"})))
    assert issue() == "signed"
    email_req, sign_req = seen
    assert email_req.headers["Metadata-Flavor"] == "Google"
    assert sign_req.headers["Authorization"] == "Bearer sa-token"
    claims = json.loads(json.loads(sign_req.content)["payload"])
    assert abs(claims["iat"] - time.time()) < 60
    assert claims["exp"] == claims["iat"] + 3600
    assert (claims["iss"], claims["sub"], claims["uid"]) == (SA, SA, "u1")
    assert claims["aud"] == (
        "https://identitytoolkit.googleapis.com/google.identity.identitytoolkit.v1.IdentityToolkit"
    )
    issue()
    assert len(seen) == 3  # 서비스 계정 이메일은 한 번만 묻는다


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(403, json={"error": {"message": "denied u1"}}),
        httpx.Response(200, json={}),
        httpx.Response(200, text="x"),
    ],
    ids=["no-permission", "no-token", "not-json"],
)
def test_sign_failure_is_upstream(monkeypatch, response):
    use(monkeypatch, sign_responses(response))
    with pytest.raises(UpstreamUnavailable) as err:
        issue()
    assert "u1" not in str(err.value)


def test_missing_service_account_email_is_upstream(monkeypatch):
    use(monkeypatch, {custom_token.METADATA_EMAIL_URL: httpx.Response(404)})
    with pytest.raises(UpstreamUnavailable):
        issue()

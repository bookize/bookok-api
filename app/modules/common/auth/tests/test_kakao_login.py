"""POST /api/v1/auth/kakao. 카카오 클라이언트와 Google API(가짜 Firebase)만 바꿔 끼운다."""

import json
import logging
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.core.ratelimit import RateLimiter
from app.integrations.firebase import accounts, custom_token
from app.integrations.kakao import client as kakao
from app.main import app
from app.modules.common.auth import router as auth_router
from app.modules.common.auth import service

URL = "/api/v1/auth/kakao"
REDIRECT = "https://web.test/admin/kakao/callback"
BODY = {"code": "secret-code", "redirectUri": REDIRECT, "nonce": "secret-nonce"}
MEMBER = "4400001"

client = TestClient(app)


class FakeFirebase:
    def __init__(self) -> None:
        self.users: list[dict] = []
        self.created: list[dict] = []
        self.steps: list[str] = []
        self.race_uid: str | None = None  # 만들기 직전에 앱이 먼저 만든 계정
        self.create_works = True

    def add(self, uid: str, **extra) -> None:
        info = [{"providerId": "oidc.kakao", "rawId": MEMBER}]
        self.users.append({"localId": uid, "providerUserInfo": info, **extra})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == custom_token.METADATA_EMAIL_URL:
            return httpx.Response(200, text="sa@test")
        step = url.rsplit(":", 1)[1]
        self.steps.append(step)
        body = json.loads(request.content)
        if step == "lookup":
            return httpx.Response(200, json={"users": self.users} if self.users else {})
        if step == "batchCreate":
            self.created += body["users"]
            if self.race_uid:
                self.add(self.race_uid)
            if self.race_uid or not self.create_works:
                error = [{"index": 0, "message": "DUPLICATE_RAW_ID"}]
                return httpx.Response(200, json={"error": error})
            self.users += body["users"]
            return httpx.Response(200, json={})
        uid = json.loads(body["payload"])["uid"]
        return httpx.Response(200, json={"signedJwt": f"token-for-{uid}"})


@pytest.fixture(autouse=True)
def firebase(monkeypatch) -> FakeFirebase:
    fake = FakeFirebase()
    monkeypatch.setattr(settings, "firebase_project_id", "test-project")
    monkeypatch.setattr(settings, "kakao_rest_api_key", "rest-key")
    monkeypatch.setattr(settings, "kakao_redirect_uris", [REDIRECT])
    monkeypatch.setattr(accounts, "_token", ("sa-token", float("inf")))
    monkeypatch.setattr(accounts, "_transport", httpx.MockTransport(fake))
    monkeypatch.setattr(custom_token, "_email", None)
    monkeypatch.setattr(auth_router, "_limiter", RateLimiter(10, 60.0))
    kakao_answers(monkeypatch, MEMBER)
    return fake


def kakao_answers(monkeypatch, answer: str | Exception) -> list[tuple[str, str, str]]:
    calls: list[tuple[str, str, str]] = []

    async def member_number(code: str, redirect_uri: str, nonce: str) -> str:
        calls.append((code, redirect_uri, nonce))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(kakao, "member_number", member_number)
    return calls


def test_existing_member_gets_token_for_the_same_uid(monkeypatch, firebase):
    calls = kakao_answers(monkeypatch, MEMBER)
    firebase.add("app-uid")
    res = client.post(URL, json=BODY)
    assert res.status_code == 200
    assert res.json() == {"customToken": "token-for-app-uid"}
    assert res.headers["Cache-Control"] == "no-store"
    assert calls == [("secret-code", REDIRECT, "secret-nonce")]
    assert firebase.created == []


def test_new_member_is_created_with_kakao_link_and_fixed_uid(firebase):
    uid = service.kakao_uid(MEMBER)
    # 이 값이 바뀌면 이미 가입한 회원과 uid가 갈라진다. 고정 namespace를 바꾸지 않는다
    assert uid == "e4e9a1d1-2f0c-56f6-a2b9-35b85c5866c7"
    assert UUID(uid).version == 5
    assert client.post(URL, json=BODY).json() == {"customToken": f"token-for-{uid}"}
    (created,) = firebase.created
    assert created["localId"] == uid
    assert created["providerUserInfo"] == [{"providerId": "oidc.kakao", "rawId": MEMBER}]
    assert "email" not in created
    # 두 번째 로그인은 새로 만들지 않는다
    assert client.post(URL, json=BODY).json() == {"customToken": f"token-for-{uid}"}
    assert len(firebase.created) == 1


def test_concurrent_signup_uses_the_account_that_won(firebase):
    firebase.race_uid = "app-uid"
    assert client.post(URL, json=BODY).json() == {"customToken": "token-for-app-uid"}
    assert firebase.steps == ["lookup", "batchCreate", "lookup", "signJwt"]


def test_account_missing_after_create_is_unavailable(firebase):
    firebase.create_works = False
    res = client.post(URL, json=BODY)
    assert (res.status_code, res.json()) == (503, {"error": "upstream_unavailable"})
    assert "signJwt" not in firebase.steps


def test_disabled_account_gets_no_token(firebase):
    firebase.add("app-uid", disabled=True)
    res = client.post(URL, json=BODY)
    assert (res.status_code, res.json()) == (403, {"error": "account_disabled"})
    assert "signJwt" not in firebase.steps


def test_rejected_by_kakao(monkeypatch, firebase):
    kakao_answers(monkeypatch, kakao.KakaoLoginRejected())
    res = client.post(URL, json=BODY)
    assert (res.status_code, res.json()) == (401, {"error": "kakao_login_failed"})
    assert firebase.steps == []


def test_kakao_outage(monkeypatch):
    kakao_answers(monkeypatch, UpstreamUnavailable("kakao", "token 500"))
    res = client.post(URL, json=BODY)
    assert (res.status_code, res.json()) == (503, {"error": "upstream_unavailable"})


@pytest.mark.parametrize("uri", [REDIRECT + "/", REDIRECT + "?a=1", "https://evil.test/callback"])
def test_redirect_uri_must_match_exactly(monkeypatch, uri):
    calls = kakao_answers(monkeypatch, MEMBER)
    res = client.post(URL, json={**BODY, "redirectUri": uri})
    assert res.status_code == 400
    assert res.json() == {"error": "invalid_input", "field": "redirectUri"}
    assert calls == []


@pytest.mark.parametrize("field", ["code", "redirectUri", "nonce"])
@pytest.mark.parametrize("value", [None, "", "x" * 5000])
def test_invalid_input(field, value):
    res = client.post(URL, json={**BODY, field: value})
    assert res.status_code == 400
    assert res.json() == {"error": "invalid_input", "field": field}


@pytest.mark.parametrize(
    ("name", "value"),
    [("kakao_rest_api_key", None), ("kakao_redirect_uris", []), ("firebase_project_id", None)],
)
def test_off_until_configured(monkeypatch, firebase, name, value):
    monkeypatch.setattr(settings, name, value)
    calls = kakao_answers(monkeypatch, MEMBER)
    res = client.post(URL, json=BODY)
    assert (res.status_code, res.json()) == (503, {"error": "upstream_unavailable"})
    assert calls == []
    assert firebase.steps == []


def test_rate_limited_per_ip():
    assert auth_router.RATE_LIMIT_PER_MINUTE == 10
    for _ in range(10):
        assert client.post(URL, json=BODY).status_code == 200
    res = client.post(URL, json=BODY)
    assert (res.status_code, res.json()) == (429, {"error": "rate_limited"})
    assert 1 <= int(res.headers["Retry-After"]) <= 60


def test_no_sensitive_values_in_logs(monkeypatch, caplog, firebase):
    with caplog.at_level(logging.DEBUG):
        token = client.post(URL, json=BODY).json()["customToken"]
        firebase.users.clear()
        firebase.create_works = False
        client.post(URL, json=BODY)
        kakao_answers(monkeypatch, kakao.KakaoLoginRejected())
        client.post(URL, json=BODY)
    for value in (BODY["code"], BODY["nonce"], MEMBER, token, service.kakao_uid(MEMBER)):
        assert value not in caplog.text

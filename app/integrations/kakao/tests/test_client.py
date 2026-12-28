"""카카오 코드 교환과 ID 토큰 검증. 카카오는 MockTransport, 서명 키는 테스트 키를 쓴다."""

import asyncio
import time
from typing import Any
from urllib.parse import parse_qs

import httpx
import jwt
import jwt.algorithms
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core import auth
from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.kakao import client as kakao

REST_KEY = "test-rest-key"
REDIRECT = "https://web.test/kakao/callback"
NONCE = "nonce-1"
KID = "kakao-kid"

_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_jwk = jwt.algorithms.RSAAlgorithm.to_jwk(_key.public_key(), as_dict=True)
JWKS = {"keys": [{**_jwk, "kid": KID, "alg": "RS256", "use": "sig"}]}


def id_token(key: Any = _key, kid: str | None = KID, **overrides: Any) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": "https://kauth.kakao.com",
        "aud": REST_KEY,
        "sub": "4400001",
        "iat": now,
        "exp": now + 3600,
        "nonce": NONCE,
        **overrides,
    }
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid} if kid else None)


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(settings, "kakao_rest_api_key", REST_KEY)
    monkeypatch.setattr(settings, "kakao_client_secret", None)

    async def fetch():
        return JWKS, 3600.0

    monkeypatch.setattr(kakao, "kakao_keys", auth.FirebaseKeys(fetch=fetch, source="kakao"))


def use(monkeypatch, response) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response(request) if callable(response) else response

    monkeypatch.setattr(kakao, "_transport", httpx.MockTransport(handler))
    return seen


def token_response(token: str) -> httpx.Response:
    return httpx.Response(200, json={"access_token": "at", "id_token": token})


def login() -> str:
    return asyncio.run(kakao.member_number("the-code", REDIRECT, NONCE))


def test_exchanges_code_and_returns_member_number(monkeypatch):
    seen = use(monkeypatch, token_response(id_token()))
    assert login() == "4400001"
    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == "https://kauth.kakao.com/oauth/token"
    assert parse_qs(request.content.decode()) == {
        "grant_type": ["authorization_code"],
        "client_id": [REST_KEY],
        "redirect_uri": [REDIRECT],
        "code": ["the-code"],
    }


def test_sends_client_secret_only_when_configured(monkeypatch):
    monkeypatch.setattr(settings, "kakao_client_secret", "shh")
    seen = use(monkeypatch, token_response(id_token()))
    login()
    assert parse_qs(seen[0].content.decode())["client_secret"] == ["shh"]


@pytest.mark.parametrize(
    "token",
    [
        id_token(key=_other_key),
        id_token(kid="unknown"),
        id_token(kid=None),
        id_token(iss="https://evil.test"),
        id_token(aud="native-app-key"),
        id_token(exp=int(time.time()) - 3600),
        id_token(nonce="other"),
        id_token(nonce=None),
        id_token(sub=None),
        id_token(sub=""),
        jwt.encode({"sub": "1"}, "x" * 32, algorithm="HS256", headers={"kid": KID}),
        "not-a-jwt",
    ],
    ids=[
        "signature",
        "unknown-kid",
        "no-kid",
        "iss",
        "aud",
        "exp",
        "nonce",
        "no-nonce",
        "no-sub",
        "empty-sub",
        "hs256",
        "garbage",
    ],
)
def test_invalid_id_token_is_rejected(monkeypatch, token):
    use(monkeypatch, token_response(token))
    with pytest.raises(kakao.KakaoLoginRejected) as err:
        login()
    assert str(err.value) == ""


def test_rejected_code(monkeypatch):
    use(monkeypatch, httpx.Response(400, json={"error": "invalid_grant", "error_code": "KOE320"}))
    with pytest.raises(kakao.KakaoLoginRejected):
        login()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, json={"error": "invalid_client", "error_description": "the-code"}),
        httpx.Response(400, json={"error": "invalid_request"}),
        httpx.Response(429, json={}),
        httpx.Response(500, text="the-code"),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"access_token": "at"}),  # OpenID Connect가 꺼져 있음
    ],
    ids=["bad-client", "bad-request", "quota", "5xx", "not-json", "not-object", "no-id-token"],
)
def test_kakao_or_config_failure_is_upstream(monkeypatch, response):
    use(monkeypatch, response)
    with pytest.raises(UpstreamUnavailable) as err:
        login()
    assert err.value.source == "kakao"
    assert "the-code" not in str(err.value)


def test_network_error_is_upstream(monkeypatch):
    def boom(request):
        raise httpx.ConnectError("down", request=request)

    use(monkeypatch, boom)
    with pytest.raises(UpstreamUnavailable) as err:
        login()
    assert err.value.source == "kakao"


def test_missing_signing_keys_are_a_kakao_outage(monkeypatch):
    async def fetch():
        raise UpstreamUnavailable("kakao", "jwks")

    monkeypatch.setattr(kakao, "kakao_keys", auth.FirebaseKeys(fetch=fetch, source="kakao"))
    use(monkeypatch, token_response(id_token()))
    with pytest.raises(UpstreamUnavailable) as err:
        login()
    assert err.value.source == "kakao"


def test_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "kakao_rest_api_key", None)
    seen = use(monkeypatch, token_response(id_token()))
    with pytest.raises(UpstreamUnavailable):
        login()
    assert seen == []

"""Apple 토큰 해지 클라이언트. 실제 Apple을 부르지 않고 MockTransport와 테스트 키를 쓴다."""

import asyncio
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.apple import client as apple

CLIENT_ID = "kr.example.kids"
_key = ec.generate_private_key(ec.SECP256R1())
PEM = _key.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
).decode()


@pytest.fixture(autouse=True)
def apple_settings(monkeypatch):
    monkeypatch.setattr(settings, "apple_team_id", "TEAM123456")
    monkeypatch.setattr(settings, "apple_key_id", "KEY1234567")
    monkeypatch.setattr(settings, "apple_private_key", PEM)


def use(monkeypatch, handler) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(apple, "_transport", httpx.MockTransport(record))
    return seen


def form(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


def ok_flow(token_body: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url == apple.TOKEN_URL:
            return httpx.Response(200, json=token_body)
        return httpx.Response(200)

    return handler


def revoke() -> None:
    asyncio.run(apple.revoke_with_code("the-code", CLIENT_ID))


def test_web_code_is_exchanged_with_its_redirect_uri(monkeypatch):
    seen = use(monkeypatch, ok_flow({"refresh_token": "rt"}))
    asyncio.run(apple.revoke_with_code("the-code", CLIENT_ID, "https://api.test/callback"))

    exchange, revoked = form(seen[0]), form(seen[1])
    assert exchange["redirect_uri"] == "https://api.test/callback"
    assert "redirect_uri" not in revoked


def test_exchanges_code_and_revokes_refresh_token(monkeypatch):
    seen = use(monkeypatch, ok_flow({"access_token": "at", "refresh_token": "rt"}))
    revoke()

    assert [str(r.url) for r in seen] == [apple.TOKEN_URL, apple.REVOKE_URL]
    exchange, revoked = form(seen[0]), form(seen[1])
    assert exchange["code"] == "the-code"
    assert exchange["grant_type"] == "authorization_code"
    assert exchange["client_id"] == CLIENT_ID
    assert "redirect_uri" not in exchange  # 네이티브 앱에서 받은 코드
    assert revoked == {
        "client_id": CLIENT_ID,
        "client_secret": exchange["client_secret"],
        "token": "rt",
        "token_type_hint": "refresh_token",
    }
    secret = exchange["client_secret"]
    assert jwt.get_unverified_header(secret)["kid"] == "KEY1234567"
    claims = jwt.decode(secret, _key.public_key(), algorithms=["ES256"], audience=apple.AUDIENCE)
    assert claims["iss"] == "TEAM123456"
    assert claims["sub"] == CLIENT_ID
    assert claims["exp"] - claims["iat"] <= apple.SECRET_TTL_SECONDS


def test_falls_back_to_access_token(monkeypatch):
    seen = use(monkeypatch, ok_flow({"access_token": "at"}))
    revoke()
    assert form(seen[1])["token"] == "at"
    assert form(seen[1])["token_type_hint"] == "access_token"


def test_accepts_key_with_escaped_newlines(monkeypatch):
    monkeypatch.setattr(settings, "apple_private_key", PEM.replace("\n", "\\n"))
    use(monkeypatch, ok_flow({"refresh_token": "rt"}))
    revoke()


def test_rejected_code(monkeypatch):
    seen = use(monkeypatch, lambda r: httpx.Response(400, json={"error": "invalid_grant"}))
    with pytest.raises(apple.AppleCodeRejected):
        revoke()
    assert len(seen) == 1


@pytest.mark.parametrize(
    "handler",
    [
        lambda r: httpx.Response(400, json={"error": "invalid_client"}),
        lambda r: httpx.Response(500),
        lambda r: httpx.Response(200, text="not json"),
        lambda r: httpx.Response(200, json={"id_token": "only"}),
    ],
    ids=["our-config", "apple-down", "not-json", "no-token"],
)
def test_token_exchange_failures_are_upstream(monkeypatch, handler):
    use(monkeypatch, handler)
    with pytest.raises(UpstreamUnavailable) as err:
        revoke()
    assert err.value.source == "apple"


def test_network_error_is_upstream(monkeypatch):
    def handler(request):
        raise httpx.ConnectTimeout("timeout", request=request)

    use(monkeypatch, handler)
    with pytest.raises(UpstreamUnavailable):
        revoke()


def test_revoke_failure_is_upstream(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url == apple.TOKEN_URL:
            return httpx.Response(200, json={"refresh_token": "rt"})
        return httpx.Response(400, json={"error": "invalid_request"})

    use(monkeypatch, handler)
    with pytest.raises(UpstreamUnavailable):
        revoke()


@pytest.mark.parametrize("missing", ["apple_team_id", "apple_key_id", "apple_private_key"])
def test_not_configured_makes_no_request(monkeypatch, missing):
    monkeypatch.setattr(settings, missing, None)
    seen = use(monkeypatch, ok_flow({"refresh_token": "rt"}))
    with pytest.raises(UpstreamUnavailable):
        revoke()
    assert seen == []


def test_bad_key_is_upstream(monkeypatch):
    monkeypatch.setattr(settings, "apple_private_key", "not a pem")
    seen = use(monkeypatch, ok_flow({"refresh_token": "rt"}))
    with pytest.raises(UpstreamUnavailable):
        revoke()
    assert seen == []

"""Sign in with Apple 토큰 해지(탈퇴, docs/09-shared-backend.md 6장).

앱이 탈퇴 직전에 새로 받은 authorization code를 리프레시 토큰으로 바꾸고 바로 해지한다.
리프레시 토큰은 저장하지 않는다. code·토큰·client secret은 로그에 남기지 않는다.
https://developer.apple.com/documentation/sign_in_with_apple/revoke_tokens

오류
- code가 잘못됐거나 만료됐다(토큰 교환 400 invalid_grant) → AppleCodeRejected
- 설정이 비었거나, 우리 설정이 틀렸거나(invalid_client 등), Apple 장애·타임아웃
  → UpstreamUnavailable("apple")
재시도하지 않는다. 실패하면 탈퇴를 기록하지 않으므로 사용자가 다시 시도한다.
"""

import time

import httpx
import jwt

from app.core.config import settings
from app.core.errors import UpstreamUnavailable

TOKEN_URL = "https://appleid.apple.com/auth/token"  # noqa: S105 (주소일 뿐 비밀값이 아니다)
REVOKE_URL = "https://appleid.apple.com/auth/revoke"
AUDIENCE = "https://appleid.apple.com"
TIMEOUT_SECONDS = 5.0
SECRET_TTL_SECONDS = 300  # client secret은 요청마다 새로 만들어 짧게 쓴다

# 테스트에서 httpx.MockTransport로 바꿔 끼운다.
_transport: httpx.AsyncBaseTransport | None = None


class AppleCodeRejected(Exception):
    """authorization code가 잘못됐거나 만료됐다(앱이 Apple 로그인을 다시 받아야 한다)."""


def _client_secret(client_id: str) -> str:
    team_id, key_id, key = settings.apple_team_id, settings.apple_key_id, settings.apple_private_key
    if not (team_id and key_id and key):
        raise UpstreamUnavailable("apple", "not configured")
    now = int(time.time())
    claims = {
        "iss": team_id,
        "iat": now,
        "exp": now + SECRET_TTL_SECONDS,
        "aud": AUDIENCE,
        "sub": client_id,
    }
    pem = key.replace("\\n", "\n")  # 한 줄로 넣은 .p8도 받는다
    try:
        return jwt.encode(claims, pem, algorithm="ES256", headers={"kid": key_id})
    except (ValueError, TypeError, jwt.PyJWTError) as exc:
        raise UpstreamUnavailable("apple", "invalid key") from exc


async def revoke_with_code(code: str, client_id: str, redirect_uri: str | None = None) -> None:
    """code를 토큰으로 바꾼 뒤 해지한다. 성공하면 그 Apple 계정과 앱의 연결이 끊긴다.

    `redirect_uri`는 웹 로그인에서 받은 code에만 넣는다(인가 요청에 쓴 주소와 같아야 한다).
    """
    secret = _client_secret(client_id)
    exchange = {
        "client_id": client_id,
        "client_secret": secret,
        "code": code,
        "grant_type": "authorization_code",
    }
    if redirect_uri is not None:
        exchange["redirect_uri"] = redirect_uri
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=_transport) as client:
        try:
            resp = await client.post(TOKEN_URL, data=exchange)
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable("apple", "token") from exc
        if resp.status_code == 400 and _error_code(resp) == "invalid_grant":
            raise AppleCodeRejected
        if resp.status_code != 200:
            raise UpstreamUnavailable("apple", f"token {resp.status_code}")
        try:
            body = resp.json()
        except ValueError as exc:
            raise UpstreamUnavailable("apple", "token") from exc
        token, hint = _pick_token(body)

        try:
            resp = await client.post(
                REVOKE_URL,
                data={
                    "client_id": client_id,
                    "client_secret": secret,
                    "token": token,
                    "token_type_hint": hint,
                },
            )
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable("apple", "revoke") from exc
        if resp.status_code != 200:
            raise UpstreamUnavailable("apple", f"revoke {resp.status_code}")


def _pick_token(body: object) -> tuple[str, str]:
    """리프레시 토큰을 해지한다(연결된 액세스 토큰도 함께 끊긴다). 없으면 액세스 토큰."""
    if isinstance(body, dict):
        for name in ("refresh_token", "access_token"):
            value = body.get(name)
            if isinstance(value, str) and value:
                return value, name
    raise UpstreamUnavailable("apple", "token")


def _error_code(resp: httpx.Response) -> str | None:
    try:
        body = resp.json()
    except ValueError:
        return None
    return body.get("error") if isinstance(body, dict) else None

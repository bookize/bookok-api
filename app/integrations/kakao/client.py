"""카카오 로그인: 인증 코드를 ID 토큰으로 바꾸고 검증해 회원번호를 얻는다(#119).

https://developers.kakao.com/docs/latest/ko/kakaologin/rest-api
코드·토큰·회원번호·응답 본문은 로그와 오류 메시지에 남기지 않는다. 카카오 토큰은 저장하지 않는다.

오류
- 코드가 잘못됐거나 만료됐다(400 invalid_grant), ID 토큰 검증 실패 → KakaoLoginRejected
- 설정이 비었거나 틀렸다(invalid_client, OpenID Connect 꺼짐 등), 카카오 장애·타임아웃
  → UpstreamUnavailable("kakao")
코드는 한 번만 쓸 수 있어 재시도하지 않는다.
"""

import httpx
import jwt

from app.core.auth import LEEWAY_SECONDS, FirebaseKeys, jwks_fetcher
from app.core.config import settings
from app.core.errors import UpstreamUnavailable

ISSUER = "https://kauth.kakao.com"
TOKEN_URL = f"{ISSUER}/oauth/token"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
TIMEOUT_SECONDS = 5.0

# 테스트에서 httpx.MockTransport로 바꿔 끼운다.
_transport: httpx.AsyncBaseTransport | None = None

kakao_keys = FirebaseKeys(fetch=jwks_fetcher(JWKS_URL, "kakao"), source="kakao")


class KakaoLoginRejected(Exception):
    """인증 코드나 ID 토큰을 받아들일 수 없다(카카오 로그인을 처음부터 다시 해야 한다)."""


async def member_number(code: str, redirect_uri: str, nonce: str) -> str:
    """인증 코드의 카카오 회원번호(ID 토큰 `sub`). 앱의 `oidc.kakao` 로그인과 같은 값이다."""
    client_id = settings.kakao_rest_api_key
    if not client_id:
        raise UpstreamUnavailable("kakao", "not configured")
    return await _verify(await _exchange(code, redirect_uri, client_id), client_id, nonce)


async def _exchange(code: str, redirect_uri: str, client_id: str) -> str:
    form = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code": code,
    }
    if settings.kakao_client_secret:
        form["client_secret"] = settings.kakao_client_secret
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=_transport) as client:
        try:
            resp = await client.post(TOKEN_URL, data=form)
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable("kakao", "token") from exc
    try:
        body = resp.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        body = {}
    if resp.status_code == 400 and body.get("error") == "invalid_grant":
        raise KakaoLoginRejected
    if resp.status_code != 200:
        raise UpstreamUnavailable("kakao", f"token {resp.status_code}")
    id_token = body.get("id_token")
    if not isinstance(id_token, str) or not id_token:
        raise UpstreamUnavailable("kakao", "no id token")
    return id_token


async def _verify(id_token: str, client_id: str, nonce: str) -> str:
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as exc:
        raise KakaoLoginRejected from exc
    kid = header.get("kid")
    if header.get("alg") != "RS256" or not isinstance(kid, str):
        raise KakaoLoginRejected
    key = await kakao_keys.get(kid)
    if key is None:
        raise KakaoLoginRejected
    try:
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=ISSUER,
            leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "sub", "aud", "iss", "nonce"]},
        )
    except jwt.PyJWTError as exc:
        raise KakaoLoginRejected from exc
    sub = claims["sub"]
    if claims["nonce"] != nonce or not isinstance(sub, str) or not sub:
        raise KakaoLoginRejected
    return sub

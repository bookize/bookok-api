"""로그인 토큰 검증과 현재 회원 의존성(docs/09-shared-backend.md 2장).

토큰은 두 종류다. 서명을 검증하기 전에는 `iss`로 검증기만 고르고 다른 값은 믿지 않는다.
- Firebase ID 토큰: RS256, Google 공개 키(JWKS)로 검증. aud는 Firebase 프로젝트 ID
- Supabase 액세스 토큰(전환기, #53 전): HS256, 프로젝트 JWT 비밀키로 검증. aud는 authenticated

라우터에서는 `user: CurrentUser`로 쓴다. 토큰, 회원 id, 검증 실패 이유는 로그와 응답에 넣지 않는다.
"""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

import httpx
import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core import db
from app.core.config import settings
from app.core.errors import AccountDeleted, Source, Unauthorized, UpstreamUnavailable
from app.core.users import AccountDeletionTask, TokenIdentity, find_or_create_user

FIREBASE_JWKS_URL = (
    "https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com"
)
LEEWAY_SECONDS = 30  # 서버 간 시계 차이
_MAX_AGE = re.compile(r"max-age=(\d+)")

JwksFetch = Callable[[], Awaitable[tuple[dict[str, Any], float]]]


def jwks_fetcher(url: str, source: Source = "firebase") -> JwksFetch:
    """`url`의 공개 키(JWKS)와 캐시 유효 시간(초, Cache-Control max-age)을 받는 함수."""

    async def fetch() -> tuple[dict[str, Any], float]:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(url)
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable(source, "jwks") from exc
        try:
            data = resp.json()
        except ValueError as exc:
            raise UpstreamUnavailable(source, "jwks") from exc
        if not isinstance(data, dict):
            raise UpstreamUnavailable(source, "jwks")
        match = _MAX_AGE.search(resp.headers.get("cache-control", ""))
        return data, float(match.group(1)) if match else 3600.0

    return fetch


_fetch_firebase_jwks = jwks_fetcher(FIREBASE_JWKS_URL)


_RETRY_SECONDS = 60.0  # 다시 받기(성공·실패 모두) 최소 간격


class FirebaseKeys:
    """서명 공개 키 캐시(Firebase ID 토큰, App Check 토큰, 카카오 ID 토큰).

    만료됐거나 모르는 kid면 다시 받되, 시도(실패 포함)는 1분에 한 번만 한다.
    다시 받기에 실패하면 가진 키로 계속 검증하고, 키가 하나도 없을 때만 UpstreamUnavailable.
    """

    def __init__(
        self,
        fetch: JwksFetch = _fetch_firebase_jwks,
        clock: Callable[[], float] = time.monotonic,
        source: Source = "firebase",
    ):
        self._source: Source = source
        self._fetch = fetch
        self._clock = clock
        self._keys: dict[str, jwt.PyJWK] = {}
        self._expires_at = 0.0
        self._fetched_at = float("-inf")
        self._lock = asyncio.Lock()

    def _should_fetch(self, kid: str, now: float) -> bool:
        if now - self._fetched_at < _RETRY_SECONDS:
            return False
        return now >= self._expires_at or kid not in self._keys

    async def get(self, kid: str) -> jwt.PyJWK | None:
        if self._should_fetch(kid, self._clock()):
            async with self._lock:
                now = self._clock()
                if self._should_fetch(kid, now):
                    await self._refresh(now)
        if not self._keys:
            raise UpstreamUnavailable(self._source, "jwks")
        return self._keys.get(kid)

    async def _refresh(self, now: float) -> None:
        self._fetched_at = now  # 실패해도 기록해서 장애 중 요청마다 다시 받지 않는다
        try:
            data, max_age = await self._fetch()
            keys = {k.key_id: k for k in jwt.PyJWKSet.from_dict(data).keys if k.key_id is not None}
        except (UpstreamUnavailable, jwt.PyJWKSetError):
            return  # 가진 키(stale)로 계속 검증한다
        self._keys = keys
        self._expires_at = now + max_age


firebase_keys = FirebaseKeys()

_FIREBASE_PROVIDERS = {
    "google.com": "google",
    "apple.com": "apple",
    "password": "email",
    "oidc.kakao": "kakao",
}


async def verify_token(token: str) -> TokenIdentity:
    """서명·만료·aud·iss를 검증하고 회원 찾기에 쓸 값을 돌려준다. 실패하면 Unauthorized."""
    try:
        issuer = jwt.decode(token, options={"verify_signature": False}).get("iss")
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise Unauthorized from exc

    pid = settings.firebase_project_id
    if pid and issuer == f"https://securetoken.google.com/{pid}":
        return await _verify_firebase(token, header, pid)
    sb_url, sb_secret = settings.supabase_url, settings.supabase_jwt_secret
    if sb_url and sb_secret and issuer == f"{sb_url.rstrip('/')}/auth/v1":
        return _verify_supabase(token, sb_secret, issuer)
    raise Unauthorized


async def _verify_firebase(token: str, header: dict[str, Any], project_id: str) -> TokenIdentity:
    kid = header.get("kid")
    if header.get("alg") != "RS256" or not isinstance(kid, str):
        raise Unauthorized
    key = await firebase_keys.get(kid)
    if key is None:
        raise Unauthorized
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=project_id,
            issuer=f"https://securetoken.google.com/{project_id}",
            leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "sub", "aud", "iss", "auth_time"]},
        )
    except jwt.PyJWTError as exc:
        raise Unauthorized from exc
    uid = claims["sub"]
    auth_time = claims["auth_time"]
    if not isinstance(uid, str) or not 0 < len(uid) <= 128 or not isinstance(auth_time, int):
        raise Unauthorized
    if auth_time > time.time() + LEEWAY_SECONDS:
        raise Unauthorized
    firebase = claims.get("firebase")
    if not isinstance(firebase, dict):
        firebase = {}
    raw_provider = firebase.get("sign_in_provider") or "unknown"
    identities = firebase.get("identities")
    linked = identities.keys() if isinstance(identities, dict) else ()
    if raw_provider == "custom" and "oidc.kakao" in linked:
        # 커스텀 토큰은 웹 카카오 로그인(#119)만 발급한다
        raw_provider = "oidc.kakao"
    return TokenIdentity(
        kind="firebase",
        subject=uid,
        provider=_FIREBASE_PROVIDERS.get(raw_provider, raw_provider),
        auth_time=datetime.fromtimestamp(auth_time, UTC),
        linked_providers=frozenset(_FIREBASE_PROVIDERS.get(p, p) for p in linked),
    )


def _verify_supabase(token: str, secret: str, issuer: str) -> TokenIdentity:
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            audience="authenticated",
            issuer=issuer,
            leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "sub", "aud", "iss"]},
        )
    except jwt.PyJWTError as exc:
        raise Unauthorized from exc
    # anon·service_role 키는 회원 토큰이 아니다
    if claims.get("role") != "authenticated":
        raise Unauthorized
    sub = claims["sub"]
    try:
        if not isinstance(sub, str) or str(UUID(sub)) != sub:
            raise Unauthorized
    except ValueError as exc:
        raise Unauthorized from exc
    provider = (claims.get("app_metadata") or {}).get("provider") or "unknown"
    return TokenIdentity(kind="supabase", subject=sub, provider=str(provider))


@dataclass(frozen=True)
class AuthUser:
    id: UUID
    firebase_uid: str | None  # 전환기 Supabase 회원은 None
    is_admin: bool
    token: TokenIdentity  # 이번 요청의 토큰(탈퇴의 재인증·Apple 해지 판단에 쓴다)
    deleted_at: datetime | None = None  # 탈퇴 유예 중이면 요청 시각(복구 API만 받는다)


_bearer = HTTPBearer(auto_error=False, description="Firebase ID 토큰(전환기에는 Supabase 토큰)")


async def get_user_including_deleted(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> AuthUser:
    """토큰을 검증하고 회원을 찾는다(없으면 만든다). 탈퇴 유예 중인 회원도 돌려준다.

    복구 API만 쓴다. 다른 API는 `CurrentUser`(유예 중이면 403)를 쓴다.
    회원 조회·생성은 기능의 트랜잭션과 따로 짧은 트랜잭션에서 끝낸다(09 문서 2장).
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise Unauthorized
    identity = await verify_token(credentials.credentials)
    async with db.transaction() as session:
        # 삭제 작업이 회원 행을 지웠지만 외부 계정 삭제가 아직 남은 계정이다.
        # 회원을 새로 만들지 않는다
        if await session.get(AccountDeletionTask, (identity.kind, identity.subject)) is not None:
            raise AccountDeleted
        user = await find_or_create_user(session, identity)
        return AuthUser(
            id=user.id,
            firebase_uid=user.firebase_uid,
            is_admin=user.is_admin,
            token=identity,
            deleted_at=user.deleted_at,
        )


async def get_current_user(
    user: Annotated[AuthUser, Depends(get_user_including_deleted)],
) -> AuthUser:
    """로그인한 회원. 탈퇴 유예 중이면 AccountDeleted(403)."""
    if user.deleted_at is not None:
        raise AccountDeleted
    return user


CurrentUser = Annotated[AuthUser, Depends(get_current_user)]
CurrentUserIncludingDeleted = Annotated[AuthUser, Depends(get_user_including_deleted)]

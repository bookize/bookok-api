"""Firebase App Check: 요청이 어느 앱(키즈, 성인, 웹)에서 왔는지 서버가 검증한다.

docs/09-shared-backend.md 4장. 토큰은 `X-Firebase-AppCheck` 헤더로 오고 RS256이다.
- iss: https://firebaseappcheck.googleapis.com/<프로젝트 번호>
- aud: ["projects/<프로젝트 번호>", ...]
- sub: Firebase 앱 ID → 설정 `APP_CHECK_APP_IDS`로 앱 종류에 대응
(https://firebase.google.com/docs/app-check/custom-resource-backend)

모드(경로마다 설정): off(검사 안 함), log(검증해 결과 종류만 기록하고 통과), enforce(허용 앱만).
log 모드는 키(JWKS)를 받지 못해도 결과(unavailable)만 기록하고 통과시킨다. enforce에서는 503이다.
로그에는 결과 종류만 남기고 회원 id·토큰은 남기지 않는다.
"""

import logging
from typing import Literal

import jwt

from app.core.auth import LEEWAY_SECONDS, FirebaseKeys, jwks_fetcher
from app.core.config import settings
from app.core.errors import AppCheckRequired, AppNotAllowed, UpstreamUnavailable

APP_CHECK_JWKS_URL = "https://firebaseappcheck.googleapis.com/v1/jwks"

AppKind = Literal["kids", "adult", "web"]
Mode = Literal["off", "log", "enforce"]
# 결과 종류: 앱 종류, 등록되지 않은 앱(unknown), 헤더 없음(missing), 검증 실패(invalid),
# 키(JWKS)를 받지 못함(unavailable, log 모드만)
Outcome = Literal["kids", "adult", "web", "unknown", "missing", "invalid", "unavailable"]

app_check_keys = FirebaseKeys(fetch=jwks_fetcher(APP_CHECK_JWKS_URL))
logger = logging.getLogger("app.app_check")


class InvalidAppCheckToken(Exception):
    pass


async def verify_app_check(token: str) -> str:
    """서명·만료·iss·aud를 검증하고 Firebase 앱 ID(sub)를 돌려준다."""
    number = settings.firebase_project_number
    if not number:
        raise InvalidAppCheckToken
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise InvalidAppCheckToken from exc
    kid = header.get("kid")
    if header.get("alg") != "RS256" or header.get("typ") != "JWT" or not isinstance(kid, str):
        raise InvalidAppCheckToken
    key = await app_check_keys.get(kid)
    if key is None:
        raise InvalidAppCheckToken
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=f"projects/{number}",
            issuer=f"https://firebaseappcheck.googleapis.com/{number}",
            leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidAppCheckToken from exc
    app_id = claims["sub"]
    if not isinstance(app_id, str) or not app_id:
        raise InvalidAppCheckToken
    return app_id


async def classify(token: str | None) -> Outcome:
    if not token:
        return "missing"
    try:
        app_id = await verify_app_check(token)
    except InvalidAppCheckToken:
        return "invalid"
    return settings.app_check_app_ids.get(app_id, "unknown")


async def check_app(token: str | None, mode: Mode, allowed: frozenset[AppKind], scope: str) -> None:
    """모드에 따라 App Check를 확인한다. enforce에서 막히면 AppCheckRequired 또는 AppNotAllowed."""
    if mode == "off":
        return
    if mode == "log":
        try:
            outcome = await classify(token)
        except UpstreamUnavailable:
            outcome = "unavailable"
        logger.info("app check %s: %s", scope, outcome)
        return
    outcome = await classify(token)  # 키를 받지 못하면 UpstreamUnavailable(503)
    if outcome in ("missing", "invalid"):
        raise AppCheckRequired
    if outcome not in allowed:
        raise AppNotAllowed

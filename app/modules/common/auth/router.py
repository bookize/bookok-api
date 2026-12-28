"""로그인 API(/api/v1/auth). 새 경로라 구버전(/api/*) 별칭은 없다."""

from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse

from app.core.client_ip import client_ip, ip_bucket
from app.core.errors import (
    ErrorResponse,
    InvalidField,
    InvalidInputError,
    RateLimited,
    RateLimitedError,
)
from app.core.ratelimit import RateLimiter

from . import service
from .apple_callback import MAX_BODY_BYTES, app_redirect_url
from .schemas import KakaoLoginRequest, KakaoLoginResponse

# IP 하나가 1분에 시도할 수 있는 로그인 수(실패 포함). 한 번에 카카오·Google API를 여러 번 부른다
RATE_LIMIT_PER_MINUTE = 10
_limiter = RateLimiter(RATE_LIMIT_PER_MINUTE, 60.0)


async def rate_limit(request: Request) -> None:
    key = ip_bucket(client_ip(request))
    wait = _limiter.retry_after(key)
    if wait > 0:
        raise RateLimited(retry_after=wait)
    _limiter.record(key)


async def require_configured() -> None:
    service.require_configured()


v1_router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {
        "model": InvalidInputError,
        "description": "입력 검증 실패, 등록하지 않은 `redirectUri`(field `redirectUri`)",
    },
    401: {
        "model": ErrorResponse,
        "description": "카카오가 코드를 거절했거나 ID 토큰 검증 실패(kakao_login_failed). "
        "카카오 로그인을 처음부터 다시 한다",
    },
    403: {"model": ErrorResponse, "description": "정지된 회원(account_disabled)"},
    429: {"model": RateLimitedError, "description": "요청 제한 초과(`Retry-After` 헤더)"},
    503: {"model": ErrorResponse, "description": "아직 켜지 않음, 카카오·Firebase 장애"},
}


@v1_router.post(
    "/kakao",
    response_model=KakaoLoginResponse,
    responses=_RESPONSES,
    summary="웹 카카오 로그인",
    dependencies=[Depends(require_configured), Depends(rate_limit)],
)
async def kakao_login(req: KakaoLoginRequest, response: Response) -> KakaoLoginResponse:
    """카카오 인증 코드를 확인하고 Firebase 커스텀 토큰을 준다.

    웹은 `signInWithCustomToken`으로 로그인한 뒤 ID 토큰으로 다른 API를 부른다. 앱에서 카카오로
    가입한 회원은 같은 uid로 로그인된다. `state` 확인은 웹이 한다.
    """
    response.headers["Cache-Control"] = "no-store"  # 토큰을 캐시에 남기지 않는다
    return await service.kakao_login(req)


@v1_router.post(
    "/apple/callback",
    status_code=303,
    response_class=Response,
    responses={400: {"model": InvalidInputError, "description": "`state` 없음, 잘못된 본문"}},
    summary="키즈 Android Apple 로그인 콜백",
)
async def apple_callback(request: Request) -> Response:
    """Apple 로그인 화면이 폼으로 보낸 결과를 키즈 Android 앱으로 넘긴다.

    앱이 직접 부르지 않는다.
    """
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise InvalidField("body")
    return RedirectResponse(
        app_redirect_url(bytes(body)),
        status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )

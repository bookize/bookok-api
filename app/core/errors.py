import math
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.schema import CamelModel

Source = Literal[
    "data4library",
    "yes24",
    "embedding",
    "llm",
    "firebase",
    "supabase",
    "apple",
    "kids_store",
    "gcs",
    "kakao",
]

_LOC_SOURCES = {"body", "query", "path", "header", "cookie"}


class ErrorResponse(CamelModel):
    error: str


class InvalidInputError(ErrorResponse):
    field: str | None = None


class UpstreamUnavailable(Exception):
    """외부 API 실패. 대체할지 503으로 끝낼지는 각 기능의 service.py가 정한다."""

    def __init__(self, source: Source, detail: str = ""):
        super().__init__(f"{source}: {detail}" if detail else source)
        self.source = source


class Unauthorized(Exception):
    """로그인 토큰이 없거나 검증에 실패했다. 401 {"error": "unauthorized"}.

    실패 이유는 응답과 로그에 넣지 않는다.
    """


class AppCheckRequired(Exception):
    """App Check 토큰이 없거나 잘못됐다(enforce 모드만). 401 {"error": "app_check_required"}."""


class AppNotAllowed(Exception):
    """이 경로를 부를 수 없는 앱이다(enforce 모드만). 403 {"error": "app_not_allowed"}."""


class AccountDeleted(Exception):
    """탈퇴를 요청해 유예 중인 회원이다. 403 {"error": "account_deleted"}."""


class AccountDisabled(Exception):
    """정지된(Firebase `disabled`) 회원이다. 403 {"error": "account_disabled"}."""


class KakaoLoginFailed(Exception):
    """카카오가 인증 코드를 거절했거나 ID 토큰 검증에 실패했다. 401 {"error": "kakao_login_failed"}.

    카카오 로그인을 처음부터 다시 하면 된다. 실패 이유는 응답과 로그에 넣지 않는다.
    """


class AdminRequired(Exception):
    """관리자(`users.is_admin`)만 부를 수 있는 경로다. 403 {"error": "admin_required"}."""


class ReauthRequired(Exception):
    """최근에 다시 로그인해야 하는 요청(탈퇴)이다. 401 {"error": "reauth_required"}."""


class FirebaseLoginRequired(Exception):
    """Firebase 로그인으로만 할 수 있는 요청이다(전환기 Supabase 토큰). 403."""


class InvalidField(Exception):
    """스키마로 표현할 수 없는 입력 검증 실패. 400 {"error": "invalid_input", "field": ...}."""

    def __init__(self, field: str):
        super().__init__(field)
        self.field = field


RateLimitReason = Literal["minute", "daily", "global"]


class RateLimitedError(ErrorResponse):
    """429. `reason`이 있으면 웹이 안내 문구를 고른다.

    - minute: 1분 한도. 잠시 후 다시
    - daily: 사용자(IP·세션) 하루 한도. 내일 다시
    - global: 서비스 전체 하루 한도(비상 차단). 내일 다시
    """

    reason: RateLimitReason | None = None


class RateLimited(Exception):
    """요청 제한을 넘었다. 429 {"error": "rate_limited", "reason"?: ...}로 응답한다.

    retry_after(초)가 있으면 `Retry-After` 헤더로 알린다.
    """

    def __init__(self, reason: RateLimitReason | None = None, retry_after: float | None = None):
        super().__init__(reason or "rate_limited")
        self.reason = reason
        self.retry_after = retry_after


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def invalid_input(_: Request, exc: RequestValidationError) -> JSONResponse:
        loc = exc.errors()[0]["loc"] if exc.errors() else ()
        parts = loc[1:] if loc and loc[0] in _LOC_SOURCES else loc
        field = next((str(p) for p in reversed(parts) if isinstance(p, str)), None)
        return JSONResponse(status_code=400, content={"error": "invalid_input", "field": field})

    @app.exception_handler(UpstreamUnavailable)
    async def upstream(_: Request, exc: UpstreamUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"error": "upstream_unavailable"})

    @app.exception_handler(Unauthorized)
    async def unauthorized(_: Request, exc: Unauthorized) -> JSONResponse:
        return JSONResponse(
            status_code=401,
            content={"error": "unauthorized"},
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.exception_handler(AppCheckRequired)
    async def app_check_required(_: Request, exc: AppCheckRequired) -> JSONResponse:
        return JSONResponse(status_code=401, content={"error": "app_check_required"})

    @app.exception_handler(AppNotAllowed)
    async def app_not_allowed(_: Request, exc: AppNotAllowed) -> JSONResponse:
        return JSONResponse(status_code=403, content={"error": "app_not_allowed"})

    @app.exception_handler(AccountDeleted)
    async def account_deleted(_: Request, exc: AccountDeleted) -> JSONResponse:
        return JSONResponse(status_code=403, content={"error": "account_deleted"})

    @app.exception_handler(AccountDisabled)
    async def account_disabled(_: Request, exc: AccountDisabled) -> JSONResponse:
        return JSONResponse(status_code=403, content={"error": "account_disabled"})

    @app.exception_handler(KakaoLoginFailed)
    async def kakao_login_failed(_: Request, exc: KakaoLoginFailed) -> JSONResponse:
        return JSONResponse(status_code=401, content={"error": "kakao_login_failed"})

    @app.exception_handler(AdminRequired)
    async def admin_required(_: Request, exc: AdminRequired) -> JSONResponse:
        return JSONResponse(status_code=403, content={"error": "admin_required"})

    @app.exception_handler(ReauthRequired)
    async def reauth_required(_: Request, exc: ReauthRequired) -> JSONResponse:
        return JSONResponse(status_code=401, content={"error": "reauth_required"})

    @app.exception_handler(FirebaseLoginRequired)
    async def firebase_login_required(_: Request, exc: FirebaseLoginRequired) -> JSONResponse:
        return JSONResponse(status_code=403, content={"error": "firebase_login_required"})

    @app.exception_handler(InvalidField)
    async def invalid_field(_: Request, exc: InvalidField) -> JSONResponse:
        return JSONResponse(status_code=400, content={"error": "invalid_input", "field": exc.field})

    @app.exception_handler(RateLimited)
    async def rate_limited(_: Request, exc: RateLimited) -> JSONResponse:
        content: dict[str, str] = {"error": "rate_limited"}
        if exc.reason:
            content["reason"] = exc.reason
        headers = (
            {"Retry-After": str(max(1, math.ceil(exc.retry_after)))}
            if exc.retry_after is not None
            else None
        )
        return JSONResponse(status_code=429, content=content, headers=headers)

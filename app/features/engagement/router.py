from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from app.core.errors import ErrorResponse, InvalidInputError

from . import service
from .ratelimit import RateLimiter
from .schemas import ClickRequest, FeedbackRequest

router = APIRouter(prefix="/api")

# IP 하나가 1분에 보낼 수 있는 피드백·클릭 합계. 사람이 누르는 속도로는 닿지 않는 값으로 잡았다.
RATE_LIMIT_PER_MINUTE = 60
_limiter = RateLimiter(RATE_LIMIT_PER_MINUTE, 60.0)

_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    404: {"model": ErrorResponse, "description": "추천 또는 그 추천의 책이 없음"},
    429: {"model": ErrorResponse, "description": "요청 제한 초과"},
}


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code})


def _limited(request: Request) -> bool:
    ip = request.client.host if request.client else "unknown"
    return not _limiter.allow(ip)


@router.post(
    "/feedback",
    status_code=204,
    response_model=None,
    responses={**_RESPONSES, 409: {"model": ErrorResponse, "description": "이미 피드백을 보냄"}},
)
async def post_feedback(req: FeedbackRequest, request: Request) -> Response:
    if _limited(request):
        return _error(429, "rate_limited")
    try:
        await service.submit_feedback(req)
    except service.NotFound:
        return _error(404, "not_found")
    except service.AlreadySubmitted:
        return _error(409, "already_submitted")
    return Response(status_code=204)


@router.post("/clicks", status_code=204, response_model=None, responses=_RESPONSES)
async def post_click(req: ClickRequest, request: Request) -> Response:
    if _limited(request):
        return _error(429, "rate_limited")
    try:
        await service.record_click(req)
    except service.NotFound:
        return _error(404, "not_found")
    return Response(status_code=204)

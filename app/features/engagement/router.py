from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from app.core.auth import is_gateway_authenticated
from app.core.errors import ErrorResponse, InvalidInputError, RateLimited

from . import service
from .beacon import TextPlainJsonRoute
from .ratelimit import RateLimiter
from .schemas import ClickRequest, FeedbackRequest

# IP 하나가 1분에 보낼 수 있는 피드백·클릭 합계. 사람이 누르는 속도로는 닿지 않는 값으로 잡았다.
RATE_LIMIT_PER_MINUTE = 60
_limiter = RateLimiter(RATE_LIMIT_PER_MINUTE, 60.0)


async def rate_limit(request: Request) -> None:
    """IP 기준 요청 제한. 게이트웨이 공유 시크릿이 검증된 요청은 건너뛴다.

    게이트웨이 뒤에서는 모든 사용자가 게이트웨이 IP 하나로 보여 사용자 전체가 한 한도를 나눠 쓰게
    되기 때문이다. 사용자 기준 제한은 게이트웨이가 맡는다. 지금은 `/api/*`가 모두 시크릿을
    요구해 이 제한이 걸리는 요청이 없다(게이트웨이를 거치지 않는 경로가 생기면 다시 쓰인다).

    본문 검증보다 먼저 풀리는 의존성이라, 검증에 실패하는 요청도 한도에 포함된다.

    (JSON 문법 자체가 깨진 본문은 FastAPI가 의존성보다 먼저 거절해 여기까지 오지 않는다.)
    """
    if is_gateway_authenticated(request):
        return
    ip = request.client.host if request.client else "unknown"
    if not _limiter.allow(ip):
        raise RateLimited


router = APIRouter(prefix="/api", dependencies=[Depends(rate_limit)])

_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    404: {"model": ErrorResponse, "description": "추천 또는 그 추천의 책이 없음"},
    429: {"model": ErrorResponse, "description": "요청 제한 초과"},
}


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code})


@router.post(
    "/feedback",
    status_code=204,
    response_model=None,
    responses={**_RESPONSES, 409: {"model": ErrorResponse, "description": "이미 피드백을 보냄"}},
)
async def post_feedback(req: FeedbackRequest) -> Response:
    try:
        await service.submit_feedback(req)
    except service.NotFound:
        return _error(404, "not_found")
    except service.AlreadySubmitted:
        return _error(409, "already_submitted")
    return Response(status_code=204)


async def post_click(req: ClickRequest) -> Response:
    try:
        await service.record_click(req)
    except service.NotFound:
        return _error(404, "not_found")
    return Response(status_code=204)


# 프런트는 클릭을 navigator.sendBeacon으로 보낸다(text/plain). 피드백은 보통 fetch라 해당 없다.
router.add_api_route(
    "/clicks",
    post_click,
    methods=["POST"],
    status_code=204,
    response_model=None,
    responses=_RESPONSES,
    route_class_override=TextPlainJsonRoute,
)

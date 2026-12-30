from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from app.core.client_ip import client_ip, ip_bucket
from app.core.deprecation import DeprecatedRoute
from app.core.errors import ErrorResponse, InvalidInputError, RateLimited
from app.core.ratelimit import RateLimiter

from . import service
from .beacon import DeprecatedTextPlainJsonRoute, TextPlainJsonRoute
from .schemas import (
    ClickRequest,
    ClickTarget,
    FeedbackRequest,
    RecommendationClickBody,
    RecommendationFeedbackBody,
    RecommendationProfileBody,
    Vote,
)

# IP 하나가 1분에 보낼 수 있는 피드백·클릭 합계. 사람이 누르는 속도로는 닿지 않는 값으로 잡았다.
RATE_LIMIT_PER_MINUTE = 60
_limiter = RateLimiter(RATE_LIMIT_PER_MINUTE, 60.0)


async def rate_limit(request: Request) -> None:
    """본문 검증보다 먼저 풀리는 의존성이라, 검증에 실패하는 요청도 한도에 포함된다.

    (JSON 문법 자체가 깨진 본문은 FastAPI가 의존성보다 먼저 거절해 여기까지 오지 않는다.)
    """
    if not _limiter.allow(ip_bucket(client_ip(request))):
        raise RateLimited


v1_router = APIRouter(
    prefix="/api/v1/recommendations/{request_id}",
    dependencies=[Depends(rate_limit)],
)
legacy_router = APIRouter(
    prefix="/api",
    dependencies=[Depends(rate_limit)],
    route_class=DeprecatedRoute,
    include_in_schema=False,
)

_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    404: {"model": ErrorResponse, "description": "추천 또는 그 추천의 책이 없음"},
    429: {"model": ErrorResponse, "description": "요청 제한 초과"},
}
_FEEDBACK_RESPONSES: dict[int | str, dict[str, Any]] = {
    **_RESPONSES,
    409: {"model": ErrorResponse, "description": "이미 피드백을 보냄"},
}


_PROFILE_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    404: {"model": ErrorResponse, "description": "추천이 없음"},
    409: {"model": ErrorResponse, "description": "이 추천에 이미 프로필을 보냄"},
    429: {"model": ErrorResponse, "description": "요청 제한 초과"},
}
_PROFILE_DESCRIPTION = """\
추천 결과를 보여 주기 전에 받는 성별·연령대(필수)와 앱 출시 안내용 이메일(선택)을 저장한다.
추천(`requestId`)마다 한 번만 받는다. 추천 결과에는 영향을 주지 않는다.

- 성별·연령대는 추천 기록과 함께 익명 집계에 쓴다
- 이메일은 앱 출시 안내에만 쓰고, 안내를 보낸 뒤 지운다
- `ageGroup`이 `8`(초등)이면 그 추천의 고민 원문과 LLM 추천 이유를 바로 지우고,
  이메일은 저장하지 않는다

**실패해도 결과는 보여 준다.** 추천 응답은 저장이 실패해도 200으로 나가고, 그때는 이 요청이
404가 된다. 404·409·429·5xx·네트워크 오류 어느 경우든 웹은 결과를 가리지 않는다.
"""


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code})


async def _handle_feedback(request_id: UUID, isbn: str, vote: Vote) -> Response:
    try:
        await service.submit_feedback(request_id, isbn, vote)
    except service.NotFound:
        return _error(404, "not_found")
    except service.AlreadySubmitted:
        return _error(409, "already_submitted")
    return Response(status_code=204)


async def _handle_click(request_id: UUID, isbn: str, target: ClickTarget) -> Response:
    try:
        await service.record_click(request_id, isbn, target)
    except service.NotFound:
        return _error(404, "not_found")
    return Response(status_code=204)


@v1_router.post(
    "/feedback",
    status_code=204,
    response_model=None,
    responses=_FEEDBACK_RESPONSES,
    summary="추천 피드백",
)
async def post_v1_feedback(request_id: UUID, req: RecommendationFeedbackBody) -> Response:
    """추천받은 책 한 권에 대한 평가를 저장한다. 책마다 한 번이고 수정·취소는 없다.

    `already_read`는 추천 품질이 아니라 중복 추천을 보여 주는 값이라 긍정률과 따로 집계한다.
    본문은 `application/json`만 받는다. 피드백·클릭·프로필을 합쳐 IP 하나당 1분에 60회까지다.
    """
    return await _handle_feedback(request_id, req.isbn, req.vote)


async def post_v1_click(request_id: UUID, req: RecommendationClickBody) -> Response:
    """예스24 구매 링크를 누른 것을 기록한다. 같은 책을 여러 번 눌러도 매번 기록한다.

    웹은 `navigator.sendBeacon`으로 보내고 응답을 기다리지 않으며, 실패해도 이동을 막지 않는다.
    `sendBeacon`은 `text/plain`으로 보내므로 `text/plain` 본문도 JSON으로 읽는다. 호출 제한은
    피드백과 나눠 쓴다.
    """
    return await _handle_click(request_id, req.isbn, req.target)


# 프런트는 클릭을 navigator.sendBeacon으로 보낸다(text/plain). 피드백은 보통 fetch라 해당 없다.
v1_router.add_api_route(
    "/clicks",
    post_v1_click,
    methods=["POST"],
    status_code=204,
    response_model=None,
    responses=_RESPONSES,
    summary="추천 책 구매 링크 클릭 기록",
    route_class_override=TextPlainJsonRoute,
)


@legacy_router.post(
    "/feedback",
    status_code=204,
    response_model=None,
    responses=_FEEDBACK_RESPONSES,
)
async def post_feedback(req: FeedbackRequest) -> Response:
    return await _handle_feedback(req.request_id, req.isbn, req.vote)


async def post_click(req: ClickRequest) -> Response:
    return await _handle_click(req.request_id, req.isbn, req.target)


legacy_router.add_api_route(
    "/clicks",
    post_click,
    methods=["POST"],
    status_code=204,
    response_model=None,
    responses=_RESPONSES,
    route_class_override=DeprecatedTextPlainJsonRoute,
)


async def _handle_profile(request_id: UUID, req: RecommendationProfileBody) -> Response:
    try:
        await service.submit_profile(request_id, req.gender, req.age_group, req.email)
    except service.NotFound:
        return _error(404, "not_found")
    except service.AlreadySubmitted:
        return _error(409, "already_submitted")
    return Response(status_code=204)


@v1_router.post(
    "/profile",
    status_code=204,
    response_model=None,
    summary="결과 확인 전 프로필 저장",
    description=_PROFILE_DESCRIPTION,
    responses=_PROFILE_RESPONSES,
)
async def post_v1_profile(request_id: UUID, req: RecommendationProfileBody) -> Response:
    return await _handle_profile(request_id, req)


@legacy_router.post(
    "/recommendations/{request_id}/profile",
    status_code=204,
    response_model=None,
    responses=_PROFILE_RESPONSES,
)
async def post_profile(request_id: UUID, req: RecommendationProfileBody) -> Response:
    return await _handle_profile(request_id, req)

"""자녀 독서 목표 API. Cloud SQL 전환(`KIDS_CLOUDSQL_ENABLED`) 전에는 503."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.errors import ErrorResponse, InvalidInputError
from app.modules.kids import store

from . import service
from .schemas import (
    CreateGoalRequest,
    GoalItem,
    GoalListResponse,
    ListGoalsQuery,
    UpdateGoalRequest,
)

router = APIRouter(tags=["kids"], dependencies=[Depends(store.require_cloudsql)])

_COMMON: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중이거나 허용되지 않은 앱"},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소를 쓸 수 없음"},
}
_CHILD_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "자녀가 없거나 내 자녀가 아님(not_found)"},
}
_GOAL_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "목표가 없거나 내 목표가 아님(not_found)"},
}


def _not_found() -> JSONResponse:
    return JSONResponse(status_code=404, content={"error": "not_found"})


@router.get(
    "/children/{child_id}/reading-goals",
    response_model=GoalListResponse,
    responses={**_COMMON, **_CHILD_NOT_FOUND},
    summary="자녀 독서 목표 목록",
)
async def list_goals(
    child_id: int, query: Annotated[ListGoalsQuery, Query()], user: CurrentUser
) -> GoalListResponse | JSONResponse:
    """시작일 최신순. 각 목표의 `readCount`는 그 기간에 기록한 수(챌린지 포함)다."""
    try:
        items = await service.list_goals(user.id, child_id, query.active)
    except service.ChildNotFound:
        return _not_found()
    return GoalListResponse(items=items)


@router.post(
    "/children/{child_id}/reading-goals",
    status_code=201,
    response_model=GoalItem,
    responses={**_COMMON, **_CHILD_NOT_FOUND},
    summary="자녀 독서 목표 추가",
)
async def create_goal(
    child_id: int, req: CreateGoalRequest, user: CurrentUser
) -> GoalItem | JSONResponse:
    """기간은 주간 7일, 월간 31일 이내. 새 목표는 진행 중(`isActive: true`)이다."""
    try:
        return await service.create_goal(user.id, child_id, req)
    except service.ChildNotFound:
        return _not_found()


@router.patch(
    "/reading-goals/{goal_id}",
    response_model=GoalItem,
    responses={**_COMMON, **_GOAL_NOT_FOUND},
    summary="자녀 독서 목표 수정",
)
async def update_goal(
    goal_id: UUID, req: UpdateGoalRequest, user: CurrentUser
) -> GoalItem | JSONResponse:
    """보낸 필드만 고친다. 목표를 끝내려면 `isActive: false`."""
    try:
        return await service.update_goal(user.id, goal_id, req)
    except service.GoalNotFound:
        return _not_found()


@router.delete(
    "/reading-goals/{goal_id}",
    status_code=204,
    response_class=Response,
    responses={**_COMMON, **_GOAL_NOT_FOUND},
    summary="자녀 독서 목표 삭제",
)
async def delete_goal(goal_id: UUID, user: CurrentUser) -> Response:
    """목표만 지운다. 독서 기록은 그대로다."""
    try:
        await service.delete_goal(user.id, goal_id)
    except service.GoalNotFound:
        return _not_found()
    return Response(status_code=204)

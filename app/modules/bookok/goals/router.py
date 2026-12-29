"""성인 연간 독서 목표(/api/v1/reading-goals). 로그인이 필요하다.

성인 경로라 App Check는 요구하지 않는다. 한 해에 목표 하나다. `PUT`이 없으면 만들고 있으면
덮어쓴다(지난 연도도 고칠 수 있다). 목표를 정하는 일은 DB 한 행을 쓰는 것뿐이라 외부 호출이 없고,
회원 한 명이 가질 수 있는 행도 연도 수(201개)로 한정되어 호출 제한은 따로 두지 않는다.
회원 id와 목표 값은 로그에 남기지 않는다.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Response
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.deprecation import DeprecatedRoute
from app.core.errors import ErrorResponse, InvalidInputError

from . import service
from .errors import GoalNotFound
from .schemas import YEAR_MAX, YEAR_MIN, GoalItem, GoalListResponse, SetGoalRequest

v1_router = APIRouter(prefix="/api/v1/reading-goals", tags=["reading-goals"])
legacy_router = APIRouter(
    prefix="/api/reading-goals",
    tags=["reading-goals"],
    route_class=DeprecatedRoute,
    include_in_schema=False,
)

_YEAR_DESCRIPTION = f"목표 연도({YEAR_MIN}~{YEAR_MAX})"
YearPath = Annotated[int, Path(ge=YEAR_MIN, le=YEAR_MAX, description=_YEAR_DESCRIPTION)]

_AUTH: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "로그인 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중(account_deleted)"},
}
_INPUT: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패(field: year·targetCount)"},
}


@v1_router.get(
    "",
    response_model=GoalListResponse,
    responses={**_AUTH, **_INPUT},
    summary="내 연간 독서 목표",
)
@legacy_router.get(
    "",
    response_model=GoalListResponse,
    responses={**_AUTH, **_INPUT},
)
async def list_goals(
    user: CurrentUser,
    year: Annotated[
        int | None,
        Query(ge=YEAR_MIN, le=YEAR_MAX, description=f"한 해만 볼 때. {_YEAR_DESCRIPTION}"),
    ] = None,
) -> GoalListResponse:
    """연도 내림차순. 각 목표에 그 해 읽은 기록 건수(`readCount`)가 함께 온다.

    진행률은 앱이 `readCount / targetCount`로 계산한다(목표를 넘으면 1보다 크다).
    """
    return GoalListResponse(items=await service.list_goals(user.id, year))


@v1_router.put(
    "/{year}",
    response_model=GoalItem,
    responses={**_AUTH, **_INPUT},
    summary="연간 독서 목표 정하기",
)
@legacy_router.put(
    "/{year}",
    response_model=GoalItem,
    responses={**_AUTH, **_INPUT},
)
async def set_goal(year: YearPath, req: SetGoalRequest, user: CurrentUser) -> GoalItem:
    """그 해 목표가 없으면 만들고 있으면 덮어쓴다. 같은 요청을 다시 보내도 결과가 같다."""
    return await service.set_goal(user.id, year, req.target_count)


@v1_router.delete(
    "/{year}",
    status_code=204,
    response_class=Response,
    responses={
        **_AUTH,
        **_INPUT,
        404: {"model": ErrorResponse, "description": "그 해 목표가 없음(not_found)"},
    },
    summary="연간 독서 목표 지우기",
)
@legacy_router.delete(
    "/{year}",
    status_code=204,
    response_class=Response,
    responses={
        **_AUTH,
        **_INPUT,
        404: {"model": ErrorResponse, "description": "그 해 목표가 없음(not_found)"},
    },
)
async def delete_goal(year: YearPath, user: CurrentUser) -> Response:
    """목표만 지운다. 독서 기록은 그대로다. 목표가 없는 해면 404."""
    try:
        await service.delete_goal(user.id, year)
    except GoalNotFound:
        return JSONResponse(status_code=404, content={"error": "not_found"})
    return Response(status_code=204)

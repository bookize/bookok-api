"""키즈 자녀 API(/api/v1/kids/children, 구버전 /api/kids/children)."""

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.deprecation import DeprecatedRoute
from app.core.errors import ErrorResponse, InvalidInputError

from . import service
from .schemas import ChildResponse, UpdateChildRequest

router = APIRouter(tags=["kids"])
legacy_router = APIRouter(tags=["kids"], route_class=DeprecatedRoute, include_in_schema=False)

_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중이거나 허용되지 않은 앱"},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소를 쓸 수 없음"},
}


@router.get("/children", response_model=list[ChildResponse], responses=_RESPONSES)
@legacy_router.get("/children", response_model=list[ChildResponse], responses=_RESPONSES)
async def list_children(user: CurrentUser) -> list[ChildResponse]:
    return await service.list_children(user.id)


@router.patch(
    "/children/{child_id}",
    response_model=ChildResponse,
    responses={
        **_RESPONSES,
        400: {"model": InvalidInputError, "description": "입력 검증 실패"},
        404: {"model": ErrorResponse, "description": "자녀가 없거나 내 자녀가 아님"},
    },
)
@legacy_router.patch(
    "/children/{child_id}",
    response_model=ChildResponse,
    responses={
        **_RESPONSES,
        400: {"model": InvalidInputError, "description": "입력 검증 실패"},
        404: {"model": ErrorResponse, "description": "자녀가 없거나 내 자녀가 아님"},
    },
)
async def update_child(
    child_id: int, req: UpdateChildRequest, user: CurrentUser
) -> ChildResponse | JSONResponse:
    try:
        return await service.update_child(user.id, child_id, req)
    except service.NotFound:
        return JSONResponse(status_code=404, content={"error": "not_found"})

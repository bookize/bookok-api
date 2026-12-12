"""키즈 전용 API(/api/kids/*). 키즈 데이터는 이 라우터에서만 다룬다(docs/09-shared-backend.md 3장).

모든 경로에 App Check 확인이 걸린다(모드는 `APP_CHECK_MODE_KIDS`, 키즈 앱과 웹만 허용).
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse

from app.core.app_check import AppKind, check_app
from app.core.auth import CurrentUser
from app.core.config import settings
from app.core.errors import ErrorResponse, InvalidInputError

from . import service
from .schemas import ChildResponse, UpdateChildRequest

KIDS_APPS: frozenset[AppKind] = frozenset({"kids", "web"})


async def require_kids_app(
    app_check: Annotated[
        str | None,
        Header(alias="X-Firebase-AppCheck", description="Firebase App Check 토큰(키즈 앱·웹)"),
    ] = None,
) -> None:
    await check_app(app_check, settings.app_check_mode_kids, KIDS_APPS, "kids")


router = APIRouter(prefix="/api/kids", tags=["kids"], dependencies=[Depends(require_kids_app)])

_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중이거나 허용되지 않은 앱"},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소를 쓸 수 없음"},
}


@router.get("/children", response_model=list[ChildResponse], responses=_RESPONSES)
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
async def update_child(
    child_id: int, req: UpdateChildRequest, user: CurrentUser
) -> ChildResponse | JSONResponse:
    try:
        return await service.update_child(user.id, child_id, req)
    except service.NotFound:
        return JSONResponse(status_code=404, content={"error": "not_found"})

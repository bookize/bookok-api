"""키즈 자녀 API(/api/v1/kids/children, 구버전 /api/kids/children은 조회·수정만)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Response
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.deprecation import DeprecatedRoute
from app.core.errors import ErrorResponse, InvalidInputError
from app.modules.kids import store

from . import service
from .schemas import MAX_CHILDREN, ChildResponse, CreateChildRequest, UpdateChildRequest

router = APIRouter(tags=["kids"])
legacy_router = APIRouter(tags=["kids"], route_class=DeprecatedRoute, include_in_schema=False)

_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중이거나 허용되지 않은 앱"},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소를 쓸 수 없음"},
}
_INPUT: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
}
_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "자녀가 없거나 내 자녀가 아님(not_found)"},
}
_CLOUDSQL = [Depends(store.require_cloudsql)]
_MAX_INT8 = 2**63 - 1
ChildId = Annotated[int, Path(ge=1, le=_MAX_INT8, description="자녀 ID (양의 64비트 정수)")]


def _not_found() -> JSONResponse:
    return JSONResponse(status_code=404, content={"error": "not_found"})


@router.get(
    "/children", response_model=list[ChildResponse], responses=_RESPONSES, summary="내 자녀 목록"
)
@legacy_router.get("/children", response_model=list[ChildResponse], responses=_RESPONSES)
async def list_children(user: CurrentUser) -> list[ChildResponse]:
    """등록한 순서. `ageGroup`은 부모가 고른 값, 없으면 생년월일로 계산한 값이다."""
    return await service.list_children(user.id)


@router.post(
    "/children",
    status_code=201,
    response_model=ChildResponse,
    dependencies=_CLOUDSQL,
    responses={
        **_RESPONSES,
        **_INPUT,
        409: {
            "model": ErrorResponse,
            "description": f"자녀를 {MAX_CHILDREN}명까지 둘 수 있음(child_limit_reached)",
        },
    },
    summary="자녀 추가",
)
async def create_child(req: CreateChildRequest, user: CurrentUser) -> ChildResponse | JSONResponse:
    """법정대리인 동의 버전(`guardianConsentVersion`)을 함께 받아 동의 기록을 남긴다.

    `ageGroup`은 부모가 고른 값만 저장한다. 보내지 않으면 응답 때마다 생년월일로 계산한다.
    Cloud SQL 전환 전(`KIDS_CLOUDSQL_ENABLED`)에는 503.
    """
    try:
        return await service.create_child(user.id, req)
    except service.ChildLimitReached:
        return JSONResponse(status_code=409, content={"error": "child_limit_reached"})


@router.patch(
    "/children/{child_id}",
    response_model=ChildResponse,
    responses={**_RESPONSES, **_INPUT, **_NOT_FOUND},
    summary="자녀 정보 수정",
)
@legacy_router.patch(
    "/children/{child_id}",
    response_model=ChildResponse,
    responses={**_RESPONSES, **_INPUT, **_NOT_FOUND},
)
async def update_child(
    child_id: ChildId, req: UpdateChildRequest, user: CurrentUser
) -> ChildResponse | JSONResponse:
    """보낸 필드만 고친다. Cloud SQL 전환 전에는 이름·별명만 고칠 수 있다(그 밖은 503)."""
    try:
        return await service.update_child(user.id, child_id, req)
    except service.NotFound:
        return _not_found()


@router.delete(
    "/children/{child_id}",
    status_code=204,
    response_class=Response,
    dependencies=_CLOUDSQL,
    responses={**_RESPONSES, **_INPUT, **_NOT_FOUND},
    summary="자녀 삭제",
)
async def delete_child(child_id: ChildId, user: CurrentUser) -> Response:
    """자녀의 독서 기록·목표·문해력 진단·동의 기록도 함께 지워진다. 되돌릴 수 없다."""
    try:
        await service.delete_child(user.id, child_id)
    except service.NotFound:
        return _not_found()
    return Response(status_code=204)

"""앱 첫 화면 팝업 API(/api/v1/kids/popups/current). Cloud SQL 전환 전에는 503."""

from typing import Any

from fastapi import APIRouter, Depends

from app.core.auth import CurrentUser
from app.core.errors import ErrorResponse
from app.modules.kids import store

from . import service
from .schemas import CurrentPopupResponse

router = APIRouter(tags=["kids"], dependencies=[Depends(store.require_cloudsql)])

_COMMON: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중이거나 허용되지 않은 앱"},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소를 쓸 수 없음"},
}


@router.get(
    "/popups/current",
    response_model=CurrentPopupResponse,
    responses=_COMMON,
    summary="첫 화면 팝업",
)
async def current_popup(user: CurrentUser) -> CurrentPopupResponse:
    """사용 중이고 만료되지 않은 팝업 중 가장 최근 것 하나."""
    return await service.current(user.id)

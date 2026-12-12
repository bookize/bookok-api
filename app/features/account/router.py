"""계정 공통 API(/api/me). 세 클라이언트가 같은 API를 부른다(docs/09-shared-backend.md 3장)."""

from typing import Any

from fastapi import APIRouter

from app.core.auth import CurrentUser, CurrentUserIncludingDeleted
from app.core.errors import ErrorResponse, InvalidInputError

from . import service
from .schemas import (
    ConsentRequest,
    ConsentResponse,
    DeleteMeRequest,
    DeletionResponse,
    MeResponse,
    UpdateMeRequest,
)

router = APIRouter(prefix="/api/me", tags=["account"])

_AUTH: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "로그인 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중(account_deleted)"},
}
_INPUT: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
}


@router.get("", response_model=MeResponse, responses=_AUTH)
async def get_me(user: CurrentUser) -> MeResponse:
    return await service.get_me(user.id)


@router.patch("", response_model=MeResponse, responses={**_AUTH, **_INPUT})
async def update_me(req: UpdateMeRequest, user: CurrentUser) -> MeResponse:
    return await service.update_nickname(user.id, req.nickname)


@router.get("/consents", response_model=list[ConsentResponse], responses=_AUTH)
async def list_consents(user: CurrentUser) -> list[ConsentResponse]:
    return await service.list_consents(user.id)


@router.post(
    "/consents", status_code=201, response_model=ConsentResponse, responses={**_AUTH, **_INPUT}
)
async def add_consent(req: ConsentRequest, user: CurrentUser) -> ConsentResponse:
    return await service.add_consent(user.id, req)


@router.delete(
    "",
    response_model=DeletionResponse,
    responses={
        **_INPUT,
        401: {
            "model": ErrorResponse,
            "description": "로그인 토큰이 없거나 잘못됨(unauthorized), "
            "로그인한 지 5분이 지남(reauth_required)",
        },
        403: {
            "model": ErrorResponse,
            "description": "이미 탈퇴 유예 중(account_deleted), "
            "전환기 Supabase 토큰(firebase_login_required)",
        },
        503: {"model": ErrorResponse, "description": "Apple 토큰 해지 실패(탈퇴하지 않음)"},
    },
)
async def delete_me(user: CurrentUser, req: DeleteMeRequest | None = None) -> DeletionResponse:
    """탈퇴 요청. 7일 동안은 `POST /api/me/restore`로 되돌릴 수 있다."""
    return await service.request_deletion(user, req or DeleteMeRequest())


@router.post(
    "/restore",
    response_model=MeResponse,
    responses={401: {"model": ErrorResponse, "description": "로그인 토큰이 없거나 잘못됨"}},
)
async def restore_me(user: CurrentUserIncludingDeleted) -> MeResponse:
    """탈퇴 유예 중 복구. 탈퇴 유예 중에도 부를 수 있는 유일한 API다."""
    return await service.restore(user.id)

"""계정 공통 API(/api/v1/me). 세 클라이언트가 같은 API를 부른다(docs/09-shared-backend.md 3장)."""

from typing import Any

from fastapi import APIRouter

from app.core.auth import CurrentUser, CurrentUserIncludingDeleted
from app.core.deprecation import DeprecatedRoute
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

v1_router = APIRouter(prefix="/api/v1/me", tags=["account"])
legacy_router = APIRouter(
    prefix="/api/me", tags=["account"], route_class=DeprecatedRoute, include_in_schema=False
)

_AUTH: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "로그인 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중(account_deleted)"},
}
_INPUT: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
}


@v1_router.get("", response_model=MeResponse, responses=_AUTH, summary="내 정보")
@legacy_router.get("", response_model=MeResponse)
async def get_me(user: CurrentUser) -> MeResponse:
    """회원이 없으면 이 요청에서 만든다."""
    return await service.get_me(user.id)


@v1_router.patch(
    "", response_model=MeResponse, responses={**_AUTH, **_INPUT}, summary="닉네임 수정"
)
@legacy_router.patch("", response_model=MeResponse)
async def update_me(req: UpdateMeRequest, user: CurrentUser) -> MeResponse:
    """앞뒤 공백을 지운 뒤 1~20자."""
    return await service.update_nickname(user.id, req.nickname)


@v1_router.get(
    "/consents",
    response_model=list[ConsentResponse],
    responses=_AUTH,
    summary="약관 동의 이력",
)
@legacy_router.get("/consents", response_model=list[ConsentResponse])
async def list_consents(user: CurrentUser) -> list[ConsentResponse]:
    """오래된 것부터 전체 이력. 같은 약관에 다시 동의했으면 여러 건이다."""
    return await service.list_consents(user.id)


@v1_router.post(
    "/consents",
    status_code=201,
    response_model=ConsentResponse,
    responses={**_AUTH, **_INPUT},
    summary="약관 동의",
)
@legacy_router.post("/consents", status_code=201, response_model=ConsentResponse)
async def add_consent(req: ConsentRequest, user: CurrentUser) -> ConsentResponse:
    """동의할 때마다 이력을 한 건 쌓는다. 이미 동의한 약관이어도 새로 쌓인다."""
    return await service.add_consent(user.id, req)


@v1_router.delete(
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
    summary="탈퇴 요청",
)
@legacy_router.delete("", response_model=DeletionResponse)
async def delete_me(user: CurrentUser, req: DeleteMeRequest | None = None) -> DeletionResponse:
    """탈퇴 요청. 7일 동안은 `POST /api/v1/me/restore`로 되돌릴 수 있고, 그 뒤 데이터를 지운다.

    로그인한 지 5분이 지났으면 401 `reauth_required`이니 다시 로그인하고 부른다. Apple로 로그인한 적
    있는 회원은 본문에 `app`과 `appleAuthorizationCode`를 보내야 한다(없거나 잘못되면 400).
    """
    return await service.request_deletion(user, req or DeleteMeRequest())


@v1_router.post(
    "/restore",
    response_model=MeResponse,
    responses={401: {"model": ErrorResponse, "description": "로그인 토큰이 없거나 잘못됨"}},
    summary="탈퇴 취소",
)
@legacy_router.post("/restore", response_model=MeResponse)
async def restore_me(user: CurrentUserIncludingDeleted) -> MeResponse:
    """탈퇴 유예 중 복구. 탈퇴 유예 중에도 부를 수 있는 유일한 API다.

    탈퇴하지 않은 회원에게는 아무 일도 하지 않는다.
    """
    return await service.restore(user.id)

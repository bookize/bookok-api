"""키즈 AI 사서 채팅·고민 상담(/api/v1/kids/librarian/messages, .../children/{child_id}/consult).

`KIDS_CLOUDSQL_ENABLED` 전에는 503. 키즈 Edge `chat`의 사서 모드와 상담 모드(앱이 만든 프롬프트를
그대로 보내던 expert 모드)를 대신한다. 프롬프트는 서버가 만든다. 두 경로가 회원당 10분 30회를
나눠 쓴다(키즈 Edge의 로그인 한도). 대화는 저장하지 않고 로그에 남기지 않는다.
"""

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.errors import ErrorResponse, InvalidInputError, RateLimitedError
from app.core.ratelimit import user_rate_limit
from app.modules.kids import store

from . import service
from .schemas import KidsConsultRequest, KidsLibrarianReply, KidsLibrarianRequest

router = APIRouter(
    tags=["kids"],
    dependencies=[
        Depends(store.require_cloudsql),
        Depends(user_rate_limit("kids_librarian", 30, 10 * 60)),
    ],
)

_COMMON: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중이거나 허용되지 않은 앱"},
    429: {"model": RateLimitedError, "description": "요청 제한(두 경로 합쳐 회원당 10분 30회)"},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소나 AI를 쓸 수 없음"},
}


@router.post(
    "/librarian/messages",
    response_model=KidsLibrarianReply,
    responses=_COMMON,
    summary="키즈 AI 사서에게 말 걸기",
)
async def send_message(req: KidsLibrarianRequest, user: CurrentUser) -> KidsLibrarianReply:
    """질문으로 예스24 키즈 분류 도서를 찾아 그 안에서 추천한다(최대 3권, 지어낸 책 없음).

    대화는 저장하지 않으니 앱이 최근 대화를 `history`로 보낸다. 자녀 정보는 쓰지 않는다.
    """
    return await service.reply(req)


@router.post(
    "/children/{child_id}/consult",
    response_model=KidsLibrarianReply,
    responses={
        **_COMMON,
        404: {"model": ErrorResponse, "description": "자녀가 없거나 내 자녀가 아님(not_found)"},
    },
    summary="자녀 독서 고민 상담",
)
async def consult(
    child_id: int, req: KidsConsultRequest, user: CurrentUser
) -> KidsLibrarianReply | JSONResponse:
    """자녀의 나이·기록 수·최근 읽은 책(최대 5권)을 맥락으로 고민에 답한다.

    아이 이름은 AI에 보내지 않고 답에서만 채운다. 책 추천은 예스24 키즈 분류 도서 중에서만이다.
    """
    try:
        return await service.consult(user.id, child_id, req)
    except service.ChildNotFound:
        return JSONResponse(status_code=404, content={"error": "not_found"})

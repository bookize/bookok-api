"""AI 사서 채팅(/api/v1/librarian/messages). 로그인이 필요하다.

성인 경로라 App Check는 요구하지 않는다. 회원당 하루 30회(한국 시간 자정 초기화, PM 기준서
§4-4). 한도는 입력 검증보다 먼저 세므로 형식이 틀린 요청도 한 번으로 친다. 지금은 프로세스
메모리에서 세는 값이라 인스턴스가 하나일 때만 정확하다(여러 인스턴스는 #54). 서버는 대화를
저장하지 않고, 대화 내용을 로그에 남기지 않는다.
"""

from typing import Any

from fastapi import APIRouter, Depends

from app.core.auth import CurrentUser
from app.core.errors import ErrorResponse, InvalidInputError, RateLimitedError
from app.core.ratelimit import user_rate_limit

from . import service
from .schemas import LibrarianReply, SendMessageRequest

v1_router = APIRouter(prefix="/api/v1/librarian", tags=["librarian"])

_DAILY_LIMIT = Depends(user_rate_limit("librarian", 30, 86400))

_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패(field: message·history)"},
    401: {"model": ErrorResponse, "description": "로그인 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중(account_deleted)"},
    429: {"model": RateLimitedError, "description": "하루 30회 초과(reason: daily)"},
    503: {"model": ErrorResponse, "description": "AI를 쓸 수 없음(upstream_unavailable)"},
}


@v1_router.post(
    "/messages",
    response_model=LibrarianReply,
    dependencies=[_DAILY_LIMIT],
    responses=_RESPONSES,
    summary="AI 사서에게 말 걸기",
)
async def send_message(req: SendMessageRequest, user: CurrentUser) -> LibrarianReply:
    """내 독서 기록 요약(개수·평점·분야)을 맥락으로 답한다. 책을 찾아 달라는 말이면 독서 기록은 쓰지
    않고 대화만 보고, 예스24에서 찾은 성인 도서 중에서만 최대 3권을 `books`로 함께 준다(지어낸 책
    없음, 못 찾으면 빈 목록).
    대화는 저장하지 않으니 앱이 최근 대화를 `history`로 보낸다.

    회원당 하루 30회까지다(형식이 틀린 요청도 센다). 답을 만드는 AI 장애에는 대체 답 없이 503이고,
    책을 찾는 단계(검색어 생성·예스24)가 안 되면 책 없이 답한다."""
    return await service.reply(user.id, req)

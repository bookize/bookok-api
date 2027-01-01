"""AI 인사이트(/api/v1/reading-records/insight). 로그인이 필요하다. 회원당 10분 20회.

한도는 입력 검증보다 먼저 세므로 형식이 틀린 요청도 한 번으로 친다. 고민을 로그에 남기지 않는다.
"""

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.errors import ErrorResponse, InvalidInputError, RateLimitedError
from app.core.ratelimit import user_rate_limit

from . import service
from .schemas import InsightRequest, ReadingInsight

v1_router = APIRouter(prefix="/api/v1/reading-records", tags=["reading-records"])

_LIMIT = Depends(user_rate_limit("reading_insight", 20, 10 * 60))

_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패(field: concern)"},
    401: {"model": ErrorResponse, "description": "로그인 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중(account_deleted)"},
    409: {"model": ErrorResponse, "description": "분석할 독서 기록이 없음(no_records)"},
    429: {"model": RateLimitedError, "description": "요청 제한(회원당 10분 20회)"},
    503: {"model": ErrorResponse, "description": "AI를 쓸 수 없음(upstream_unavailable)"},
}


@v1_router.post(
    "/insight",
    response_model=ReadingInsight,
    dependencies=[_LIMIT],
    responses=_RESPONSES,
    summary="AI 독서 인사이트",
)
async def create_insight(
    user: CurrentUser, req: InsightRequest | None = None
) -> ReadingInsight | JSONResponse:
    """최근 기록 최대 30건의 분야 비중과 평균 평점, 선택으로 적은 고민을 외부 AI로 보내 독서 습관을
    요약하고 다음에 읽을 분야를 권한다. 책 제목과 후기는 보내지 않고, 결과는 저장하지 않는다."""
    try:
        return await service.create_insight(user.id, req.concern if req else None)
    except service.NoRecords:
        return JSONResponse(status_code=409, content={"error": "no_records"})

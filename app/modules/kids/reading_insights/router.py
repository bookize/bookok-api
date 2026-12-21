"""자녀 독서 성향 분석·4주 독서 플랜.

경로: /api/v1/kids/children/{child_id}/reading-analysis, /reading-plan.

`KIDS_CLOUDSQL_ENABLED` 전에는 503. 키즈 Edge `chat` expert 모드(분석·코치)와 `reading-plan`을
대신한다. 프롬프트는 서버가 만들고 결과는 저장하지 않는다. 회원당 10분 각 20회(키즈 Edge 한도).
"""

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.errors import ErrorResponse, InvalidInputError, RateLimitedError
from app.core.ratelimit import user_rate_limit
from app.modules.kids import store

from . import service
from .schemas import KidsPlanRequest, KidsReadingAnalysis, KidsReadingPlan

router = APIRouter(tags=["kids"], dependencies=[Depends(store.require_cloudsql)])

_WINDOW = 10 * 60
_ANALYSIS_LIMIT = Depends(user_rate_limit("kids_reading_analysis", 20, _WINDOW))
_PLAN_LIMIT = Depends(user_rate_limit("kids_reading_plan", 20, _WINDOW))

_COMMON: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중이거나 허용되지 않은 앱"},
    404: {"model": ErrorResponse, "description": "자녀가 없거나 내 자녀가 아님(not_found)"},
    429: {"model": RateLimitedError, "description": "요청 제한(회원당 10분 20회)"},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소, 예스24나 AI를 쓸 수 없음"},
}


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code})


@router.post(
    "/children/{child_id}/reading-analysis",
    response_model=KidsReadingAnalysis,
    dependencies=[_ANALYSIS_LIMIT],
    responses={
        **_COMMON,
        409: {"model": ErrorResponse, "description": "분석할 독서 기록이 없음(no_read_books)"},
    },
    summary="자녀 독서 성향 분석",
)
async def reading_analysis(child_id: int, user: CurrentUser) -> KidsReadingAnalysis | JSONResponse:
    """최근 읽은 책 5권(별점·난이도·책 소개·부모 관찰 기록)으로 분석 리포트, 참고 점수, 키워드,
    넓혀 볼 분야와 코칭 한 문장(AI 코치 한마디)을 만든다. 아이 이름은 AI에 보내지 않는다."""
    try:
        return await service.analyze(user.id, child_id)
    except service.ChildNotFound:
        return _error(404, "not_found")
    except service.NoReadBooks:
        return _error(409, "no_read_books")


@router.post(
    "/children/{child_id}/reading-plan",
    response_model=KidsReadingPlan,
    dependencies=[_PLAN_LIMIT],
    responses=_COMMON,
    summary="자녀 4주 독서 플랜",
)
async def reading_plan(
    child_id: int, req: KidsPlanRequest, user: CurrentUser
) -> KidsReadingPlan | JSONResponse:
    """최근 독서 기록 30건(월간 권수·평균 난이도·평균 별점은 서버가 계산)과 분석 키워드·부족한
    장르로 4주 계획을 만든다. 기록이 없어도 만든다. 책은 제목이 아니라 유형만 제안한다."""
    try:
        return await service.plan(user.id, child_id, req)
    except service.ChildNotFound:
        return _error(404, "not_found")

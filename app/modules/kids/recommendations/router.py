"""자녀 맞춤 추천 도서(/api/v1/kids/children/{child_id}/recommendations).

`KIDS_CLOUDSQL_ENABLED` 전에는 503. 키즈 Edge `recommendations`의 InterestPicks와 홈 맞춤
추천 검색을 대신한다. 회원당 10분 30회.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.errors import ErrorResponse, InvalidInputError, RateLimitedError
from app.core.ratelimit import user_rate_limit
from app.modules.kids import store

from . import service
from .schemas import KidsRecommendationResponse, RecommendationSort

router = APIRouter(tags=["kids"], dependencies=[Depends(store.require_cloudsql)])

_LIMIT = Depends(user_rate_limit("kids_recommendations", 30, 10 * 60))

_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중이거나 허용되지 않은 앱"},
    404: {"model": ErrorResponse, "description": "자녀가 없거나 내 자녀가 아님(not_found)"},
    429: {"model": RateLimitedError, "description": "요청 제한(회원당 10분 30회)"},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소나 예스24를 쓸 수 없음"},
}


@router.get(
    "/children/{child_id}/recommendations",
    response_model=KidsRecommendationResponse,
    dependencies=[_LIMIT],
    responses=_RESPONSES,
    summary="자녀 맞춤 추천 도서",
)
async def child_recommendations(
    child_id: int,
    user: CurrentUser,
    sort: Annotated[
        RecommendationSort,
        Query(description="연령 기준 추천의 정렬(`popular` 판매순, `latest` 신간순)"),
    ] = "popular",
) -> KidsRecommendationResponse | JSONResponse:
    """자녀의 관심사(최대 3개)가 있으면 관심사마다, 없으면 연령 구간으로 추천 도서를 묶어 준다.

    관심사 기준은 도서관 대출 데이터(정보나루)로 후보를 고르고 예스24 도서 정보로 보강한다(키즈
    분류·표지 있음·세트 아님). 첫 요청은 몇 초 걸릴 수 있다. 관심사 기준에는 `sort`를 쓰지 않는다.
    """
    try:
        return await service.recommend(user.id, child_id, sort)
    except service.ChildNotFound:
        return JSONResponse(status_code=404, content={"error": "not_found"})

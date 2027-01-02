"""독서 통계(/api/v1/reading-records/stats). 로그인이 필요하다. 성인 경로라 App Check는 없다.

통계는 DB의 내 기록만 읽는다. 예스24를 부르지 않으므로 외부 장애와 무관하다. 옛 앱의 "읽은 쪽수"는
쪽수를 저장하지 않는 설계라 응답에서 뺐다(#56 결정).
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import ValidationError

from app.core.auth import CurrentUser
from app.core.deprecation import DeprecatedRoute
from app.core.errors import ErrorResponse, InvalidField, InvalidInputError

from . import service
from .schemas import StatsResponse

v1_router = APIRouter(prefix="/api/v1/reading-records", tags=["stats"])
legacy_router = APIRouter(
    prefix="/api/stats", tags=["stats"], route_class=DeprecatedRoute, include_in_schema=False
)

_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {
        "model": InvalidInputError,
        "description": "기간이 올바르지 않음(field: period·year·month)",
    },
    401: {"model": ErrorResponse, "description": "로그인 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중(account_deleted)"},
}


@v1_router.get("/stats", response_model=StatsResponse, responses=_RESPONSES, summary="내 독서 통계")
@legacy_router.get("", response_model=StatsResponse, responses=_RESPONSES)
async def get_stats(
    user: CurrentUser,
    period: Annotated[
        Literal["all", "year", "month"],
        Query(description="`all` 전체(연도별), `year` 한 해(월별), `month` 한 달(일별)"),
    ] = "all",
    year: Annotated[int | None, Query(description="`year`·`month`일 때 필수(1900~2100)")] = None,
    month: Annotated[int | None, Query(description="`month`일 때 필수(1~12)")] = None,
) -> StatsResponse:
    """기간별 읽은 책 수와 앞 기간 대비 증감, 평균 평점, 카테고리별·평점별 분포, 기록이 있는
    연도 목록. 진행 중인 달이나 해도 지난달·작년 **전체**와 비교한다."""
    try:
        parsed = service.parse_period(period, year, month)
    except ValidationError as exc:
        loc = exc.errors()[0]["loc"] if exc.errors() else ()
        raise InvalidField(
            next((str(p) for p in reversed(loc) if isinstance(p, str)), "period")
        ) from None
    return await service.get_stats(user.id, parsed)

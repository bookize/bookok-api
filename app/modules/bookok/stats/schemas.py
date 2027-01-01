"""독서 통계 계약 (성인 앱 Hono의 `StatsResponse`·`statsPeriodSchema` 이전).

내부 타입(StatRecord, 기간)은 snake_case, API 스키마만 CamelModel.
"""

from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.schema import CamelModel

YearInt = Annotated[int, Field(ge=1900, le=2100)]
MonthInt = Annotated[int, Field(ge=1, le=12)]


class StatRecord(BaseModel):
    """통계가 읽는 독서 기록 한 건. 카테고리는 사용자 지정(override)이 있으면 그것이 들어온다."""

    read_date: date  # KST 달력 날짜
    rating: float  # 0.5~5.0, 0.5 단위
    category: str


class AllPeriod(BaseModel):
    period: Literal["all"] = "all"


class YearPeriod(BaseModel):
    period: Literal["year"] = "year"
    year: YearInt


class MonthPeriod(BaseModel):
    period: Literal["month"] = "month"
    year: YearInt
    month: MonthInt


StatsPeriod = Annotated[AllPeriod | YearPeriod | MonthPeriod, Field(discriminator="period")]


# ---- API 스키마 ----
def _omitted_not_null(schema: dict[str, Any]) -> None:
    """year·month는 null이 아니라 생략되므로 OpenAPI에도 `integer`(선택)로 적는다."""
    for name in ("year", "month"):
        schema["properties"][name] = {"type": "integer", "title": name.title()}


class PeriodInfo(CamelModel):
    """요청한 기간. 값이 없는 `year`·`month`는 null이 아니라 생략한다(옛 앱 응답과 같다)."""

    model_config = ConfigDict(json_schema_extra=_omitted_not_null)

    period: Literal["all", "year", "month"]
    year: int | None = Field(default=None, exclude_if=lambda v: v is None)
    month: int | None = Field(default=None, exclude_if=lambda v: v is None)


class Bucket(CamelModel):
    key: str = Field(description="year: `01`~`12`(월), month: `01`~일수(일), all: 연도 `2026`")
    count: int


class CategoryStat(CamelModel):
    category: str = Field(description="표준 카테고리 코드")
    count: int
    ratio: float = Field(description="전체 대비 비율(0~1)")


class RatingStat(CamelModel):
    rating: float = Field(description="0.5~5.0, 0.5 단위")
    count: int


class StatsResponse(CamelModel):
    period: PeriodInfo
    total_count: int
    avg_rating: float | None = Field(description="소수 1자리(반올림). 기록이 없으면 null")
    buckets: list[Bucket]
    by_category: list[CategoryStat] = Field(description="count 내림차순, 동률은 표준 카테고리 순서")
    rating_distribution: list[RatingStat] = Field(description="0.5~5.0 10칸 전부(0건 포함)")
    available_years: list[int] = Field(description="기록이 있는 연도(내림차순). 기간과 무관")
    previous_period_count: int | None = Field(
        description="바로 앞 기간 전체의 권수. `month`는 지난달, `year`는 작년, `all`은 null"
    )
    delta_count: int | None = Field(
        description="`totalCount` - `previousPeriodCount`. 줄었으면 음수, `all`은 null"
    )

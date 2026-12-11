"""독서 통계 계산 (Hono `routes/stats.ts`의 집계 규칙 이전). DB·인증과 무관한 순수 함수.

호출하는 쪽이 사용자 한 명의 기록 전체를 넘기면, 기간 필터와 집계를 여기서 한다.
평균은 0.5 단위 평점의 정수 연산으로 구해 반올림(0.05 이상 올림)이 부동소수 오차에 흔들리지 않는다.
"""

import calendar
from collections import Counter
from collections.abc import Iterable

from pydantic import TypeAdapter

from app.core.categories import CATEGORIES

from .schemas import (
    AllPeriod,
    Bucket,
    CategoryStat,
    MonthPeriod,
    PeriodInfo,
    RatingStat,
    StatRecord,
    StatsPeriod,
    StatsResponse,
    YearPeriod,
)

RATING_STEPS = [(i + 1) / 2 for i in range(10)]  # 0.5, 1.0, ..., 5.0
_CATEGORY_ORDER = {c.code: i for i, c in enumerate(CATEGORIES)}
_period_adapter: TypeAdapter[StatsPeriod] = TypeAdapter(StatsPeriod)


def parse_period(
    period: str | None, year: int | str | None, month: int | str | None
) -> StatsPeriod:
    """쿼리 값을 기간으로 바꾼다. 기본은 all. 잘못되면 pydantic ValidationError(ValueError)."""
    return _period_adapter.validate_python(
        {"period": period or "all", "year": year, "month": month}
    )


def in_period(record: StatRecord, period: StatsPeriod) -> bool:
    d = record.read_date
    if isinstance(period, AllPeriod):
        return True
    if isinstance(period, YearPeriod):
        return d.year == period.year
    return d.year == period.year and d.month == period.month


def _bucket_keys(period: StatsPeriod, years_with_records: Iterable[int]) -> list[int]:
    if isinstance(period, YearPeriod):
        return list(range(1, 13))
    if isinstance(period, MonthPeriod):
        return list(range(1, calendar.monthrange(period.year, period.month)[1] + 1))
    years = list(years_with_records)
    # 기록이 있는 첫 해부터 마지막 해까지, 빈 해도 0으로 채워 오름차순
    return list(range(min(years), max(years) + 1)) if years else []


def _bucket_of(record: StatRecord, period: StatsPeriod) -> int:
    d = record.read_date
    if isinstance(period, YearPeriod):
        return d.month
    if isinstance(period, MonthPeriod):
        return d.day
    return d.year


def _avg_rating(ratings: list[float]) -> float | None:
    """소수 1자리 반올림(0.05 이상 올림). 0.5 단위 평점의 2배는 정수라 정확히 계산한다."""
    if not ratings:
        return None
    doubled = sum(round(r * 2) for r in ratings)  # 평점 합계의 2배
    n = len(ratings)
    return ((10 * doubled + n) // (2 * n)) / 10


def _period_info(period: StatsPeriod) -> PeriodInfo:
    if isinstance(period, AllPeriod):
        return PeriodInfo(period="all")
    if isinstance(period, YearPeriod):
        return PeriodInfo(period="year", year=period.year)
    return PeriodInfo(period="month", year=period.year, month=period.month)


def compute_stats(records: Iterable[StatRecord], period: StatsPeriod) -> StatsResponse:
    all_records = list(records)
    selected = [r for r in all_records if in_period(r, period)]
    total = len(selected)

    bucket_counts = Counter(_bucket_of(r, period) for r in selected)
    width = 4 if isinstance(period, AllPeriod) else 2
    buckets = [
        Bucket(key=str(k).zfill(width), count=bucket_counts.get(k, 0))
        for k in _bucket_keys(period, bucket_counts)
    ]

    category_counts = Counter(r.category for r in selected)
    by_category = sorted(
        (
            CategoryStat(category=code, count=n, ratio=n / total)
            for code, n in category_counts.items()
        ),
        key=lambda c: (-c.count, _CATEGORY_ORDER.get(c.category, len(_CATEGORY_ORDER))),
    )

    rating_counts = Counter(round(r.rating * 2) / 2 for r in selected)
    return StatsResponse(
        period=_period_info(period),
        total_count=total,
        avg_rating=_avg_rating([r.rating for r in selected]),
        total_pages=sum(r.page_count or 0 for r in selected),
        buckets=buckets,
        by_category=by_category,
        rating_distribution=[
            RatingStat(rating=s, count=rating_counts.get(s, 0)) for s in RATING_STEPS
        ],
        available_years=sorted({r.read_date.year for r in all_records}, reverse=True),
    )

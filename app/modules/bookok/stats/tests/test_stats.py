"""compute_stats: Hono `stats.test.ts`의 시나리오와 경계값을 순수 함수로 재현한다."""

from datetime import date

import pytest
from pydantic import ValidationError

from app.modules.bookok.stats.schemas import (
    AllPeriod,
    MonthPeriod,
    PeriodInfo,
    StatRecord,
    YearPeriod,
)
from app.modules.bookok.stats.service import compute_stats, parse_period


def rec(read_date: str, rating: float, category: str = "NOVEL"):
    return StatRecord(read_date=date.fromisoformat(read_date), rating=rating, category=category)


# Hono 테스트의 기록 7건(다른 사용자 기록은 호출 쪽이 거르므로 넣지 않는다)
RECORDS = [
    rec("2026-01-15", 4),
    rec("2026-01-20", 3.5, "SCIENCE"),
    rec("2026-03-31", 5, "HISTORY"),  # 사용자 지정 카테고리가 이미 반영돼 들어온다
    rec("2026-02-28", 0.5),
    rec("2025-12-31", 3),
    rec("2024-07-01", 4),
    rec("2024-02-29", 4),
]


def counts(stats) -> dict[str, int]:
    return {b.key: b.count for b in stats.buckets if b.count}


def test_year_period() -> None:
    s = compute_stats(RECORDS, YearPeriod(year=2026))
    assert (s.period.period, s.period.year, s.period.month) == ("year", 2026, None)
    assert s.total_count == 4  # 2025-12-31은 경계 밖
    assert s.avg_rating == 3.3  # (4+3.5+5+0.5)/4 = 3.25 → 반올림
    assert [b.key for b in s.buckets] == [f"{m:02d}" for m in range(1, 13)]
    assert counts(s) == {"01": 2, "02": 1, "03": 1}
    # count 내림차순, 동률은 표준 카테고리 순서(SCIENCE가 HISTORY보다 앞)
    assert [(c.category, c.count, c.ratio) for c in s.by_category] == [
        ("NOVEL", 2, 0.5),
        ("SCIENCE", 1, 0.25),
        ("HISTORY", 1, 0.25),
    ]
    assert [r.rating for r in s.rating_distribution] == [0.5 * i for i in range(1, 11)]
    assert [(r.rating, r.count) for r in s.rating_distribution if r.count] == [
        (0.5, 1),
        (3.5, 1),
        (4, 1),
        (5, 1),
    ]
    assert s.available_years == [2026, 2025, 2024]  # 기간과 무관


def test_month_period_leap_february() -> None:
    feb = compute_stats(RECORDS, MonthPeriod(year=2024, month=2))
    assert len(feb.buckets) == 29
    assert feb.buckets[28].key == "29"
    assert counts(feb) == {"29": 1}
    assert feb.total_count == 1


@pytest.mark.parametrize(("year", "month", "days"), [(2026, 2, 28), (2026, 3, 31), (2026, 4, 30)])
def test_month_period_bucket_count(year: int, month: int, days: int) -> None:
    assert len(compute_stats(RECORDS, MonthPeriod(year=year, month=month)).buckets) == days


def test_month_period_records_and_echo() -> None:
    mar = compute_stats(RECORDS, MonthPeriod(year=2026, month=3))
    assert counts(mar) == {"31": 1}
    assert (mar.period.period, mar.period.year, mar.period.month) == ("month", 2026, 3)


def test_all_period_fills_empty_years_ascending() -> None:
    s = compute_stats(RECORDS, AllPeriod())
    assert s.period.period == "all"
    assert s.total_count == 7
    assert [(b.key, b.count) for b in s.buckets] == [("2024", 2), ("2025", 1), ("2026", 4)]
    assert s.avg_rating == 3.4  # 24/7 = 3.43
    assert abs(sum(c.ratio for c in s.by_category) - 1) < 1e-9


def test_all_period_gap_year_is_zero() -> None:
    s = compute_stats([rec("2022-05-01", 3), rec("2025-05-01", 3)], AllPeriod())
    assert [(b.key, b.count) for b in s.buckets] == [
        ("2022", 1),
        ("2023", 0),
        ("2024", 0),
        ("2025", 1),
    ]


@pytest.mark.parametrize(
    ("period", "total", "previous"),
    [
        (MonthPeriod(year=2026, month=1), 2, 1),  # 1월의 지난달은 작년 12월
        (MonthPeriod(year=2026, month=3), 1, 1),  # 평년 2월 28일까지가 지난달
        (MonthPeriod(year=2024, month=3), 0, 1),  # 윤년 2월 29일도 지난달이다
        (MonthPeriod(year=2024, month=7), 1, 0),
        (YearPeriod(year=2026), 4, 1),
        (YearPeriod(year=2025), 1, 2),
        (YearPeriod(year=1900), 0, 0),  # 작년이 입력 범위(1900~)를 벗어나도 센다
        (MonthPeriod(year=1900, month=1), 0, 0),
    ],
)
def test_change_from_the_previous_period(period, total: int, previous: int) -> None:
    s = compute_stats(RECORDS, period)
    assert (s.total_count, s.previous_period_count, s.delta_count) == (
        total,
        previous,
        total - previous,
    )


def test_all_period_has_nothing_to_compare_with() -> None:
    s = compute_stats(RECORDS, AllPeriod())
    assert (s.previous_period_count, s.delta_count) == (None, None)


def test_no_records() -> None:
    s = compute_stats([], AllPeriod())
    assert (s.total_count, s.avg_rating) == (0, None)
    assert s.buckets == []
    assert s.by_category == []
    assert len(s.rating_distribution) == 10
    assert all(r.count == 0 for r in s.rating_distribution)
    assert s.available_years == []
    assert len(compute_stats([], YearPeriod(year=2026)).buckets) == 12


def test_period_with_no_matching_records_keeps_available_years() -> None:
    s = compute_stats(RECORDS, YearPeriod(year=2030))
    assert s.total_count == 0
    assert s.avg_rating is None
    assert s.available_years == [2026, 2025, 2024]


@pytest.mark.parametrize(
    ("ratings", "expected"),
    [
        ([4, 3.5, 5, 0.5], 3.3),  # 3.25: 파이썬 round()는 짝수로 가서 3.2가 된다
        ([3, 3.5], 3.3),  # 3.25
        ([4, 4.5], 4.3),  # 4.25
        ([3, 3], 3.0),
        ([5], 5.0),
        ([0.5, 0.5, 1], 0.7),  # 0.666...
    ],
)
def test_avg_rating_rounds_half_up(ratings: list[float], expected: float) -> None:
    recs = [rec("2026-01-01", r) for r in ratings]
    assert compute_stats(recs, AllPeriod()).avg_rating == expected


def test_unknown_category_sorts_last() -> None:
    recs = [rec("2026-01-01", 3, "ZZZ"), rec("2026-01-02", 3, "ETC")]
    assert [c.category for c in compute_stats(recs, AllPeriod()).by_category] == ["ETC", "ZZZ"]


# ---- 기간 파싱 ----


def test_parse_period_defaults_to_all() -> None:
    assert parse_period(None, None, None) == AllPeriod()
    assert parse_period("all", 2026, 1) == AllPeriod()  # 불필요한 값은 무시


def test_parse_period_accepts_query_strings() -> None:
    assert parse_period("year", "2026", None) == YearPeriod(year=2026)
    assert parse_period("month", "2024", "2") == MonthPeriod(year=2024, month=2)


@pytest.mark.parametrize(
    ("period", "year", "month"),
    [
        ("year", None, None),
        ("month", 2026, None),
        ("month", 2026, 13),
        ("month", 2026, 0),
        ("year", 1899, None),
        ("year", 2101, None),
        ("week", None, None),
        ("year", "abc", None),
    ],
)
def test_parse_period_rejects_invalid(period, year, month) -> None:
    with pytest.raises(ValidationError):
        parse_period(period, year, month)


def test_period_echo_omits_missing_year_and_month() -> None:
    """값이 없는 year·month는 null이 아니라 생략한다(옛 앱 응답과 같다)."""

    def echo(period) -> dict:
        return compute_stats([], period).period.model_dump(by_alias=True)

    assert echo(AllPeriod()) == {"period": "all"}
    assert echo(YearPeriod(year=2026)) == {"period": "year", "year": 2026}
    assert echo(MonthPeriod(year=2026, month=3)) == {"period": "month", "year": 2026, "month": 3}


def test_stats_response_has_no_total_pages() -> None:
    """읽은 쪽수는 쪽수를 저장하지 않는 설계라 응답에 없다(#56 결정)."""
    assert "totalPages" not in compute_stats([], AllPeriod()).model_dump(by_alias=True)


def test_period_openapi_schema_says_year_and_month_are_optional_integers() -> None:
    schema = PeriodInfo.model_json_schema(by_alias=True)
    assert schema["required"] == ["period"]
    assert schema["properties"]["year"]["type"] == "integer"
    assert schema["properties"]["month"]["type"] == "integer"
